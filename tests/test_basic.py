"""Offline tests: no database, no network, no real LLM. Run with: python -m pytest -q"""
import json
from types import SimpleNamespace

from evals.metrics import average, score_case


# ---------- metrics ----------
def test_score_case_basic():
    titles = ["Senior Python Developer", "Nurse", "Backend Engineer", "Cook", "Python Intern"]
    s = score_case(titles, ["python", "backend"], k=5)
    assert s["p_at_k"] == 3 / 5
    assert s["mrr"] == 1.0
    assert s["hit"] == 1.0


def test_score_case_no_hits_and_short_results():
    s = score_case(["Nurse"], ["python"], k=5)
    assert s == {"p_at_k": 0.0, "mrr": 0.0, "hit": 0.0}


def test_mrr_uses_first_relevant_rank():
    s = score_case(["Nurse", "Cook", "Python Dev"], ["python"], k=5)
    assert abs(s["mrr"] - 1 / 3) < 1e-9


def test_average():
    a = average([{"p_at_k": 1.0, "mrr": 1.0, "hit": 1.0}, {"p_at_k": 0.0, "mrr": 0.0, "hit": 0.0}])
    assert a["p_at_k"] == 0.5


# ---------- agent loop with a fake LLM ----------
def _tool_call(id_, name, args):
    return SimpleNamespace(id=id_, function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def _reply(tool_calls=None, content=None):
    msg = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class FakeLLM:
    def __init__(self, script):
        self.script = list(script)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.calls = 0

    def _create(self, **kwargs):
        self.calls += 1
        return self.script.pop(0)


def _patch(monkeypatch, llm, search_results=None, db_jobs=None):
    from app import agent

    saved = []
    monkeypatch.setattr(agent, "client", lambda: llm)
    monkeypatch.setattr(agent, "get_prefs", lambda uid: {})
    monkeypatch.setattr(agent, "load_history", lambda uid: [])
    monkeypatch.setattr(agent, "save_message", lambda uid, role, content: saved.append((role, content)))
    monkeypatch.setattr(agent, "fetch_job_brief", lambda jid: (db_jobs or {}).get(jid))

    def fake_execute(uid, name, args):
        if name == "search_jobs":
            return {"count": len(search_results), "results": search_results}
        return {"ok": True}

    monkeypatch.setattr(agent, "execute_tool", fake_execute)
    return saved


JOB = {"id": 7, "title": "Python Backend Developer", "company": None, "location": "Austin, TX",
       "job_type": "Full-time", "experience_level": "Entry level", "skills": ["python"], "snippet": "x"}


def test_agent_search_then_respond(monkeypatch):
    from app import agent

    llm = FakeLLM([
        _reply([_tool_call("1", "search_jobs", {"query": "python backend"})]),
        _reply([_tool_call("2", "respond", {
            "reply": "Here you go", "recommendations": [{"job_id": 7, "reason": "Python + backend"}]})]),
    ])
    saved = _patch(monkeypatch, llm, search_results=[JOB])
    out = agent.run_agent("u1", "python backend jobs")
    assert out["reply"] == "Here you go"
    assert [c["id"] for c in out["recommendations"]] == [7]
    assert out["recommendations"][0]["reason"] == "Python + backend"
    assert out["ungrounded_ids"] == []
    assert out["recommended_count"] == 1
    assert [t["tool"] for t in out["trace"]] == ["search_jobs", "respond"]
    # stored assistant message carries job ids so follow-ups can reference them
    assert "#7 Python Backend Developer" in saved[1][1]


def test_agent_drops_hallucinated_job_ids(monkeypatch):
    from app import agent

    llm = FakeLLM([
        _reply([_tool_call("1", "respond", {
            "reply": "Try this", "recommendations": [{"job_id": 999, "reason": "made up"}]})]),
    ])
    _patch(monkeypatch, llm, search_results=[], db_jobs={})
    out = agent.run_agent("u1", "anything")
    assert out["recommendations"] == []
    assert out["ungrounded_ids"] == [999]
    assert out["recommended_count"] == 1


def test_agent_recovers_from_invalid_respond_payload(monkeypatch):
    from app import agent

    llm = FakeLLM([
        _reply([_tool_call("1", "respond", {"recommendations": []})]),          # missing reply
        _reply([_tool_call("2", "respond", {"reply": "Which role do you want?"})]),
    ])
    _patch(monkeypatch, llm, search_results=[])
    out = agent.run_agent("u1", "job chahiye")
    assert out["reply"] == "Which role do you want?"
    assert llm.calls == 2
    assert not any(t["tool"] == "search_jobs" for t in out["trace"])


def test_agent_plain_text_fallback(monkeypatch):
    from app import agent

    llm = FakeLLM([_reply(content="Hello there")])
    _patch(monkeypatch, llm, search_results=[])
    assert agent.run_agent("u1", "hi")["reply"] == "Hello there"


def test_agent_gives_up_after_max_steps(monkeypatch):
    from app import agent

    llm = FakeLLM([_reply([_tool_call(str(i), "list_saved_jobs", {})]) for i in range(agent.MAX_STEPS)])
    _patch(monkeypatch, llm, search_results=[])
    out = agent.run_agent("u1", "loop forever")
    assert "rephrase" in out["reply"].lower()


def test_tool_call_extra_content_is_echoed_back():
    """Gemini 3 'thought signatures' arrive as extra_content on tool calls and must be sent back."""
    from app.agent import _assistant_msg

    sig = {"google": {"thought_signature": "abc123"}}
    with_sig = SimpleNamespace(
        id="1", function=SimpleNamespace(name="search_jobs", arguments="{}"),
        model_extra={"extra_content": sig},
    )
    without = SimpleNamespace(id="2", function=SimpleNamespace(name="respond", arguments="{}"))
    msg = _assistant_msg(SimpleNamespace(content=None, tool_calls=[with_sig, without]))
    assert msg["tool_calls"][0]["extra_content"] == sig
    assert "extra_content" not in msg["tool_calls"][1]


# ---------- tool schemas ----------
def test_tool_schemas_are_wellformed():
    from app.tools import TOOLS

    names = [t["function"]["name"] for t in TOOLS]
    assert names == ["search_jobs", "get_job_details", "save_job", "list_saved_jobs",
                     "update_preferences", "respond"]
    for t in TOOLS:
        params = t["function"]["parameters"]
        assert params["type"] == "object"
        assert set(params["required"]) <= set(params["properties"])
