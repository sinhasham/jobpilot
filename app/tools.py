"""Tools the agent can call, their JSON schemas, and the validated final-answer model.

Every tool receives `user_id` from the server (never from the model or the client), and all
inputs coming from the model are treated as untrusted: type-checked, length-capped, bounded.
"""
import logging

from pydantic import BaseModel, Field

from .db import get_conn
from .memory import merge_prefs
from .search import search_jobs

log = logging.getLogger("jobpilot.tools")

MAX_INT = 2_147_483_647
MAX_SAVED_PER_USER = 100


# ---- Structured final answer (the model must finish by calling `respond`) ----
class Recommendation(BaseModel):
    job_id: int
    reason: str = Field(min_length=1, max_length=400, description="One line tying this job to the request")


class RespondArgs(BaseModel):
    reply: str = Field(min_length=1, max_length=3000)
    recommendations: list[Recommendation] = Field(default_factory=list, max_length=5)


# ---- Tool schemas (OpenAI-compatible function calling) ----
def _fn(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            },
        },
    }


TOOLS = [
    _fn(
        "search_jobs",
        "Semantic search over the jobs index. Query must be in English. Returns ranked jobs.",
        {
            "query": {"type": "string", "description": "What the user wants, in English, e.g. 'python backend developer'"},
            "location": {"type": "string", "description": "City or state text, e.g. 'Texas'. Omit if not specified."},
            "job_type": {"type": "string", "description": "e.g. Full-time, Contract, Part-time, Internship"},
            "experience_level": {"type": "string", "description": "One of: Entry level, Associate, Mid-Senior level, Director, Executive, Internship"},
            "limit": {"type": "integer", "description": "1-10, default 5"},
        },
        ["query"],
    ),
    _fn(
        "get_job_details",
        "Get the full description of one job by id.",
        {"job_id": {"type": "integer"}},
        ["job_id"],
    ),
    _fn(
        "save_job",
        "Save a job to the user's shortlist.",
        {"job_id": {"type": "integer"}},
        ["job_id"],
    ),
    _fn("list_saved_jobs", "List the user's saved jobs.", {}),
    _fn(
        "update_preferences",
        "Remember stable preferences the user states (role, location, level, skills). Only include fields the user actually gave.",
        {
            "target_role": {"type": "string"},
            "preferred_location": {"type": "string"},
            "job_type": {"type": "string"},
            "experience_level": {"type": "string"},
            "skills": {"type": "array", "items": {"type": "string"}},
        },
    ),
    _fn(
        "respond",
        "FINAL STEP. Send the answer to the user with at most 5 recommended jobs, each with a one-line reason. "
        "Only use job ids returned by tools in this conversation.",
        {
            "reply": {"type": "string", "description": "Message to the user, in the user's language/style"},
            "recommendations": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "job_id": {"type": "integer"},
                        "reason": {"type": "string"},
                    },
                    "required": ["job_id", "reason"],
                },
            },
        },
        ["reply"],
    ),
]


# ---- Input hygiene ----
def _job_id(v) -> int:
    n = int(v)
    if not 1 <= n <= MAX_INT:
        raise ValueError("job_id out of range")
    return n


def _s(v, n: int) -> str | None:
    """Coerce to a trimmed, length-capped string (or None if empty)."""
    if v is None:
        return None
    v = str(v).strip()[:n]
    return v or None


def _clean_prefs(args: dict) -> dict:
    out = {}
    for k in ("target_role", "preferred_location", "job_type", "experience_level"):
        v = _s(args.get(k), 80)
        if v:
            out[k] = v
    skills = args.get("skills")
    if isinstance(skills, list):
        out["skills"] = [s.strip()[:40] for s in skills if isinstance(s, str) and s.strip()][:20]
    return out


# ---- Implementations ----
def _brief(r: dict) -> dict:
    return {
        "id": r["id"],
        "title": r["title"],
        "company": r.get("company"),
        "location": r.get("location"),
        "job_type": r.get("job_type"),
        "experience_level": r.get("experience_level"),
        "url": r.get("url"),
        "skills": r.get("skills", []),
        "snippet": (r.get("snippet") or "")[:200],
        "score": r.get("score"),
    }


def fetch_job_brief(job_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            """SELECT j.id, j.title, c.name, j.location, j.job_type, j.experience_level,
                      j.source_url, LEFT(j.description, 200)
               FROM jobs j LEFT JOIN companies c ON c.id = j.company_id WHERE j.id = %s""",
            (job_id,),
        ).fetchone()
    if not row:
        return None
    keys = ["id", "title", "company", "location", "job_type", "experience_level", "url", "snippet"]
    return dict(zip(keys, row))


def save_job(user_id: str, job_id: int) -> dict:
    if not 1 <= job_id <= MAX_INT or fetch_job_brief(job_id) is None:
        return {"error": "job not found", "status": 404}
    with get_conn() as conn:
        n = conn.execute("SELECT count(*) FROM saved_jobs WHERE user_id = %s", (user_id,)).fetchone()[0]
        if n >= MAX_SAVED_PER_USER:
            return {"error": "saved jobs limit reached", "status": 409}
        conn.execute(
            "INSERT INTO saved_jobs (user_id, job_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (user_id, job_id),
        )
    return {"saved": True, "job_id": job_id}


def list_saved(user_id: str) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT j.id, j.title, c.name, j.location, j.job_type, j.experience_level, j.source_url
               FROM saved_jobs s JOIN jobs j ON j.id = s.job_id
               LEFT JOIN companies c ON c.id = j.company_id
               WHERE s.user_id = %s ORDER BY s.id DESC""",
            (user_id,),
        ).fetchall()
    keys = ["id", "title", "company", "location", "job_type", "experience_level", "url"]
    return [dict(zip(keys, r)) for r in rows]


def execute_tool(user_id: str, name: str, args: dict) -> dict:
    """Run one tool. Errors are returned (not raised) so the model can recover, but never leak internals."""
    try:
        if not isinstance(args, dict):
            return {"error": "invalid arguments"}

        if name == "search_jobs":
            query = _s(args.get("query"), 200)
            if not query or len(query) < 2:
                return {"error": "query is required"}
            limit = max(1, min(int(args.get("limit") or 5), 10))
            rows = search_jobs(
                query,
                _s(args.get("location"), 60),
                _s(args.get("job_type"), 30),
                _s(args.get("experience_level"), 30),
                limit,
            )
            return {"count": len(rows), "results": [_brief(r) for r in rows]}

        if name == "get_job_details":
            job_id = _job_id(args.get("job_id"))  # validate BEFORE touching the DB
            with get_conn() as conn:
                row = conn.execute(
                    """SELECT j.id, j.title, c.name, j.location, j.job_type,
                              j.experience_level, j.source_url, LEFT(j.description, 1500)
                       FROM jobs j LEFT JOIN companies c ON c.id = j.company_id
                       WHERE j.id = %s""",
                    (job_id,),
                ).fetchone()
            if not row:
                return {"error": "job not found"}
            keys = ["id", "title", "company", "location", "job_type",
                    "experience_level", "url", "description"]
            return dict(zip(keys, row))

        if name == "save_job":
            return save_job(user_id, _job_id(args.get("job_id")))

        if name == "list_saved_jobs":
            return {"saved": list_saved(user_id)}

        if name == "update_preferences":
            return {"preferences": merge_prefs(user_id, _clean_prefs(args))}

        return {"error": "unknown tool"}
    except (ValueError, TypeError):
        return {"error": "invalid arguments"}
    except Exception:  # noqa: BLE001 - log details server-side only
        log.exception("tool %s failed", name)
        return {"error": "internal tool error"}
