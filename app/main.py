"""JobPilot API. Run: uvicorn app.main:app --reload

Security model: identity comes from a server-issued random session cookie (never from the client),
every data endpoint is scoped to that identity, and all endpoints are rate limited.
"""
import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .agent import SHOWN_MARKER, run_agent
from .memory import load_history
from .security import (
    ALLOWED_HOSTS,
    MAX_BODY_BYTES,
    add_security_headers,
    enforce,
    get_session,
    origin_allowed,
    spend_daily_budget,
)
from .tools import list_saved, save_job

log = logging.getLogger("jobpilot")
STATIC = Path(__file__).parent / "static"

ENABLE_DOCS = os.getenv("ENABLE_DOCS") == "1"
ENABLE_DEBUG = os.getenv("ENABLE_DEBUG_ENDPOINTS") == "1"

def _warmup() -> None:
    """Load the embedding model in the background so the first chat isn't slow (10-20 s)."""
    try:
        from .embeddings import embed_one

        embed_one("warmup")
        log.info("embedding model ready")
    except Exception:  # noqa: BLE001 - warm-up is best effort
        log.warning("embedding warm-up skipped", exc_info=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if os.getenv("WARMUP_EMBEDDINGS", "1") == "1":
        threading.Thread(target=_warmup, daemon=True).start()
    yield


app = FastAPI(
    lifespan=lifespan,
    title="JobPilot",
    version="1.1.0",
    docs_url="/docs" if ENABLE_DOCS else None,
    redoc_url=None,
    openapi_url="/openapi.json" if ENABLE_DOCS else None,
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > MAX_BODY_BYTES:
        return JSONResponse({"detail": "Request too large"}, status_code=413)
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        if request.headers.get("sec-fetch-site") == "cross-site" or not origin_allowed(request):
            return JSONResponse({"detail": "Cross-origin request blocked"}, status_code=403)
    response = await call_next(request)
    add_security_headers(request, response)
    return response


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("unhandled error on %s", request.url.path)
    return JSONResponse({"detail": "Internal server error"}, status_code=500)


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=1000)


class SaveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: int = Field(ge=1, le=2_147_483_647)


@app.get("/", include_in_schema=False)
def ui(request: Request):
    resp = FileResponse(STATIC / "index.html")
    get_session(request, resp)  # issues the session cookie on first visit
    return resp


@app.get("/health")
def health():
    return {"status": "ok"}  # deliberately minimal: no DB counts, versions or config


@app.post("/chat")
def chat(body: ChatIn, request: Request, response: Response):
    uid = get_session(request, response)
    enforce(request, uid, "chat", per_user=10, per_ip=30)
    spend_daily_budget()
    try:
        out = run_agent(uid, body.message)
    except RuntimeError:  # e.g. missing LLM_API_KEY: log it, don't tell the client
        log.exception("agent misconfigured")
        raise HTTPException(503, "Service temporarily unavailable.")
    except Exception as e:  # provider/network/DB errors
        log.exception("agent failed")
        detail = "The assistant could not answer. Try again in a moment."
        if ENABLE_DEBUG:  # local development only: show the real cause in the browser
            detail += f" [debug: {type(e).__name__}: {str(e)[:300]}]"
        raise HTTPException(502, detail)
    return {"reply": out["reply"], "recommendations": out["recommendations"]}


@app.get("/history")
def history(request: Request, response: Response):
    uid = get_session(request, response)
    enforce(request, uid, "read", per_user=60, per_ip=120)
    msgs = load_history(uid, limit=30)
    for m in msgs:
        m["content"] = m["content"].split(SHOWN_MARKER)[0]
    return {"messages": msgs}


@app.post("/saved")
def save(body: SaveIn, request: Request, response: Response):
    uid = get_session(request, response)
    enforce(request, uid, "save", per_user=30, per_ip=60)
    result = save_job(uid, body.job_id)
    if "error" in result:
        raise HTTPException(result.get("status", 400), result["error"])
    return {"saved": True, "job_id": body.job_id}


@app.get("/saved")
def saved(request: Request, response: Response):
    uid = get_session(request, response)
    enforce(request, uid, "read", per_user=60, per_ip=120)
    return {"saved": list_saved(uid)}


if ENABLE_DEBUG:  # off by default: raw search burns CPU (embedding) and exposes the index
    from .search import search_jobs

    @app.get("/search")
    def search(
        request: Request,
        response: Response,
        q: str = Query(..., min_length=2, max_length=200),
        location: str | None = Query(None, max_length=60),
        job_type: str | None = Query(None, max_length=30),
        experience_level: str | None = Query(None, max_length=30),
        limit: int = Query(5, ge=1, le=20),
    ):
        uid = get_session(request, response)
        enforce(request, uid, "search", per_user=20, per_ip=40)
        return {"query": q, "results": search_jobs(q, location, job_type, experience_level, limit)}
