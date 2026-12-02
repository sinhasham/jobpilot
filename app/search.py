"""Hybrid job search: semantic similarity + filters + skill-match re-rank."""
import re

from .db import get_conn
from .embeddings import embed_one

CANDIDATES = 50          # pull this many by vector similarity, then re-rank
SKILL_BONUS = 0.05       # added per skill that appears in the query


def _norm(s: str) -> str:
    """'Entry-level' / 'entry level' / 'Full time' -> comparable form."""
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _like(s: str) -> str:
    """Escape LIKE wildcards so user input can't inject '%' / '_' patterns."""
    return re.sub(r"([\\%_])", r"\\\1", s)


def search_jobs(
    query: str,
    location: str | None = None,
    job_type: str | None = None,
    experience_level: str | None = None,
    limit: int = 5,
    skill_bonus: float | None = None,
) -> list[dict]:
    bonus = SKILL_BONUS if skill_bonus is None else skill_bonus
    qvec = embed_one(query)
    q_tokens = set(re.findall(r"[a-z0-9\+\#\.]+", query.lower()))

    where, params = [], [qvec]
    if location:
        where.append("lower(j.location) LIKE %s")
        params.append(f"%{_like(location.lower())}%")
    if job_type:
        where.append("regexp_replace(lower(j.job_type), '[^a-z0-9]', '', 'g') LIKE %s")
        params.append(f"%{_norm(job_type)}%")
    if experience_level:
        where.append(
            "regexp_replace(lower(j.experience_level), '[^a-z0-9]', '', 'g') LIKE %s"
        )
        params.append(f"%{_norm(experience_level)}%")
    # `where` holds ONLY the fixed literal fragments appended above; every user-supplied value
    # travels in `params` (bound parameters), never in the SQL text. See tests/test_security.py.
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    params.append(qvec)
    params.append(CANDIDATES)

    sql = f"""
        SELECT j.id, j.title, c.name AS company, j.location, j.job_type,
               j.experience_level, j.source_url,
               LEFT(j.description, 300) AS snippet,
               1 - (j.embedding <=> %s) AS similarity,
               COALESCE(array_agg(s.name) FILTER (WHERE s.name IS NOT NULL), '{{}}') AS skills
        FROM jobs j
        LEFT JOIN companies c ON c.id = j.company_id
        LEFT JOIN job_skills js ON js.job_id = j.id
        LEFT JOIN skills s ON s.id = js.skill_id
        {where_sql}
        GROUP BY j.id, c.name
        ORDER BY j.embedding <=> %s
        LIMIT %s
    """  # nosec B608 - only fixed fragments are interpolated; values are bound parameters
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()

    results = []
    for (jid, title, company, loc, jtype, exp, url, snippet, sim, skills) in rows:
        matched = [s for s in skills if s.lower() in q_tokens]
        score = float(sim) + bonus * len(matched)
        results.append(
            {
                "id": jid,
                "title": title,
                "company": company,
                "location": loc,
                "job_type": jtype,
                "experience_level": exp,
                "url": url,
                "snippet": snippet,
                "skills": skills,
                "matched_skills": matched,
                "similarity": round(float(sim), 4),
                "score": round(score, 4),
            }
        )
    results.sort(key=lambda r: r["score"], reverse=True)
    return results[:limit]
