"""Security tests: no database, network or LLM needed. Run with: python -m pytest -q"""
import os

os.environ["ALLOWED_HOSTS"] = "testserver,localhost"
os.environ["DAILY_CHAT_LIMIT"] = "1000"

import pytest
from fastapi.testclient import TestClient

from app import main, security, tools
from app.search import _like


@pytest.fixture(autouse=True)
def _reset_limits():
    security.limiter.reset()
    security.reset_budget()
    yield


@pytest.fixture
def fake_backend(monkeypatch):
    calls = {"agent": []}

    def fake_agent(uid, msg):
        calls["agent"].append(uid)
        return {"reply": "ok", "recommendations": [], "trace": [{"tool": "x"}], "ungrounded_ids": [1]}

    monkeypatch.setattr(main, "run_agent", fake_agent)
    monkeypatch.setattr(main, "load_history", lambda uid, limit=30: [])
    monkeypatch.setattr(main, "list_saved", lambda uid: [{"owner": uid}])
    monkeypatch.setattr(main, "save_job", lambda uid, jid: {"saved": True})
    return calls


def new_client():
    return TestClient(main.app)


# ---------- identity / IDOR ----------
def test_identity_is_server_side_and_per_session(fake_backend):
    a, b = new_client(), new_client()
    a.post("/chat", json={"message": "hi"})
    a.post("/chat", json={"message": "again"})
    b.post("/chat", json={"message": "hi"})
    ids = fake_backend["agent"]
    assert ids[0] == ids[1] and ids[0] != ids[2]


def test_client_cannot_supply_user_id(fake_backend):
    c = new_client()
    assert c.post("/chat", json={"user_id": "victim", "message": "hi"}).status_code == 422
    assert c.post("/saved", json={"user_id": "victim", "job_id": 1}).status_code == 422


def test_cannot_read_other_users_data_by_path(fake_backend):
    c = new_client()
    assert c.get("/saved/someone-else").status_code == 404
    assert c.get("/history/someone-else").status_code == 404


def test_saved_list_is_scoped_to_session(fake_backend):
    a, b = new_client(), new_client()
    assert a.get("/saved").json()["saved"][0]["owner"] != b.get("/saved").json()["saved"][0]["owner"]


def test_forged_cookie_just_creates_unrelated_identity(fake_backend):
    c = new_client()
    c.cookies.set("jp_session", "../../etc/passwd")
    r = c.get("/saved")
    assert r.status_code == 200
    assert "jp_session" in r.headers.get("set-cookie", "")  # replaced with a fresh random token


def test_session_cookie_flags():
    r = new_client().get("/")
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "samesite=lax" in sc


# ---------- response hygiene ----------
def test_api_does_not_leak_internal_trace(fake_backend):
    body = new_client().post("/chat", json={"message": "hi"}).json()
    assert set(body) == {"reply", "recommendations"}


def test_security_headers_and_csp():
    r = new_client().get("/")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"


def test_ui_has_no_inline_script_or_style():
    html = new_client().get("/").text
    assert "<script>" not in html and "onclick=" not in html and "<style" not in html


def test_docs_openapi_debug_and_job_endpoints_are_off():
    c = new_client()
    for path in ("/docs", "/redoc", "/openapi.json", "/search?q=python", "/jobs/1"):
        assert c.get(path).status_code == 404, path


def test_health_is_minimal():
    assert new_client().get("/health").json() == {"status": "ok"}


# ---------- CSRF / origin / host ----------
def test_cross_origin_post_blocked(fake_backend):
    c = new_client()
    assert c.post("/chat", json={"message": "hi"}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/chat", json={"message": "hi"}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post("/chat", json={"message": "hi"}, headers={"Origin": "null"}).status_code == 403


def test_same_origin_post_allowed(fake_backend):
    r = new_client().post("/chat", json={"message": "hi"}, headers={"Origin": "http://testserver"})
    assert r.status_code == 200


def test_unknown_host_rejected():
    assert new_client().get("/", headers={"Host": "evil.example"}).status_code == 400


# ---------- abuse limits ----------
def test_chat_rate_limit(fake_backend):
    c = new_client()
    codes = [c.post("/chat", json={"message": "hi"}).status_code for _ in range(11)]
    assert codes[:10] == [200] * 10 and codes[10] == 429
    r = c.post("/chat", json={"message": "hi"})
    assert "retry-after" in r.headers


def test_daily_budget_cap(fake_backend, monkeypatch):
    monkeypatch.setattr(security, "DAILY_CHAT_LIMIT", 2)
    c = new_client()
    codes = []
    for _ in range(3):
        security.limiter.reset()
        codes.append(c.post("/chat", json={"message": "hi"}).status_code)
    assert codes == [200, 200, 429]


def test_oversized_body_rejected(fake_backend):
    r = new_client().post("/chat", content=b"x" * 9000, headers={"content-type": "application/json"})
    assert r.status_code == 413


@pytest.mark.parametrize("bad", [{"message": ""}, {"message": "x" * 1001}, {"message": 5}, {}])
def test_chat_input_validation(fake_backend, bad):
    assert new_client().post("/chat", json=bad).status_code == 422


@pytest.mark.parametrize("job_id", [0, -1, 2**40, "abc", None])
def test_save_validates_job_id(fake_backend, job_id):
    assert new_client().post("/saved", json={"job_id": job_id}).status_code == 422


# ---------- error masking ----------
def test_agent_errors_do_not_leak(monkeypatch):
    def boom(uid, msg):
        raise Exception("password=hunter2 host=db.internal")

    monkeypatch.setattr(main, "run_agent", boom)
    r = TestClient(main.app, raise_server_exceptions=False).post("/chat", json={"message": "hi"})
    assert r.status_code == 502 and "hunter2" not in r.text and "db.internal" not in r.text


def test_misconfig_errors_do_not_leak(monkeypatch):
    def boom(uid, msg):
        raise RuntimeError("LLM_API_KEY is not set")

    monkeypatch.setattr(main, "run_agent", boom)
    r = new_client().post("/chat", json={"message": "hi"})
    assert r.status_code == 503 and "LLM_API_KEY" not in r.text


def test_tool_errors_are_masked(monkeypatch):
    def boom(*a, **k):
        raise Exception("connection to 10.0.0.5 failed, password=hunter2")

    monkeypatch.setattr(tools, "search_jobs", boom)
    out = tools.execute_tool("u", "search_jobs", {"query": "python"})
    assert out == {"error": "internal tool error"}


# ---------- tool-input hardening (model output is untrusted) ----------
def test_tool_rejects_bad_arguments():
    assert tools.execute_tool("u", "get_job_details", {"job_id": "1; DROP TABLE jobs"}) == {"error": "invalid arguments"}
    assert tools.execute_tool("u", "save_job", {"job_id": 2**40}) == {"error": "invalid arguments"}
    assert tools.execute_tool("u", "search_jobs", {"query": ""})["error"]
    assert tools.execute_tool("u", "nope", {}) == {"error": "unknown tool"}
    assert tools.execute_tool("u", "search_jobs", "not a dict") == {"error": "invalid arguments"}


def test_preferences_are_sanitised_and_capped(monkeypatch):
    seen = {}
    monkeypatch.setattr(tools, "merge_prefs", lambda uid, upd: seen.update(upd) or upd)
    tools.execute_tool("u", "update_preferences", {
        "target_role": "x" * 500,
        "skills": ["python"] * 50 + [123, None],
        "admin": True,                      # unknown keys are ignored
        "preferred_location": "  Pune ",
    })
    assert len(seen["target_role"]) == 80
    assert len(seen["skills"]) == 20
    assert seen["preferred_location"] == "Pune"
    assert "admin" not in seen


def test_search_args_are_capped(monkeypatch):
    captured = {}

    def fake_search(query, location, job_type, level, limit, *a, **k):
        captured.update(query=query, location=location, limit=limit)
        return []

    monkeypatch.setattr(tools, "search_jobs", fake_search)
    tools.execute_tool("u", "search_jobs", {"query": "q" * 1000, "location": "l" * 1000, "limit": 9999})
    assert len(captured["query"]) == 200 and len(captured["location"]) == 60 and captured["limit"] == 10


def test_sql_injection_payloads_stay_out_of_sql_text(monkeypatch):
    """Payloads must only ever appear in bound parameters, never in the SQL string."""
    import numpy as np

    from app import search

    captured = {}

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params):
            captured["sql"], captured["params"] = sql, params
            return SimpleNamespace(fetchall=lambda: [])

    from types import SimpleNamespace

    monkeypatch.setattr(search, "get_conn", lambda: FakeConn())
    monkeypatch.setattr(search, "embed_one", lambda q: np.zeros(384))
    payload = "x'; DROP TABLE jobs; --"
    search.search_jobs("python", location=payload, job_type=payload, experience_level=payload)
    assert "DROP TABLE" not in captured["sql"] and "nosec" not in captured["sql"]
    assert "#" not in captured["sql"].replace("'[^a-z0-9]'", "")  # no stray comment text in SQL
    assert any(isinstance(p, str) and "drop" in p.lower() for p in captured["params"])
    assert captured["sql"].count("%s") == len(captured["params"])  # every value is a placeholder


def test_like_wildcards_are_escaped():
    assert _like("100%_off\\") == "100\\%\\_off\\\\"
