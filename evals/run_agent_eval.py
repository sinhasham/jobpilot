"""Evaluate the agent end to end: tool use, grounding (no invented jobs), and LLM-as-judge scores.

Usage: python evals/run_agent_eval.py
Writes: evals/results/agent_eval.md
"""
import json
import re
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agent import run_agent               # noqa: E402
from app.db import get_conn                   # noqa: E402
from app.llm import client, model_name        # noqa: E402

JUDGE_PROMPT = """You are grading a job-search assistant. Score each criterion from 1 (bad) to 5 (excellent).
- relevance: do the recommended jobs match what the user asked for?
- explanations: is each one-line reason specific and tied to the request (not generic)?
- language_match: does the reply use the user's language/style (English, Hindi or Hinglish)?
If no jobs were recommended, score relevance and explanations 1.
Return ONLY a JSON object: {"relevance": n, "explanations": n, "language_match": n, "comment": "one short sentence"}"""


def judge(prompt: str, out: dict) -> dict:
    payload = {
        "user_request": prompt,
        "assistant_reply": out["reply"],
        "recommended_jobs": [
            {"title": j["title"], "company": j.get("company"), "location": j.get("location"),
             "reason": j["reason"]}
            for j in out["recommendations"]
        ],
    }
    resp = client().chat.completions.create(
        model=model_name(),
        temperature=0,
        messages=[
            {"role": "system", "content": JUDGE_PROMPT},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
    )
    text = resp.choices[0].message.content or ""
    m = re.search(r"\{.*\}", text, re.S)
    try:
        return json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        return {}


def main():
    cases = json.loads((ROOT / "evals" / "agent_cases.json").read_text())
    rows, total_recs, total_ungrounded, correct_routing = [], 0, 0, 0
    scores = {"relevance": [], "explanations": [], "language_match": []}
    latencies = []

    for c in cases:
        uid = f"eval-{uuid.uuid4().hex[:8]}"
        out = run_agent(uid, c["prompt"])
        searched = any(t["tool"] == "search_jobs" for t in out["trace"])
        routed_ok = searched == c["expect_search"]
        correct_routing += routed_ok
        total_recs += out["recommended_count"]
        total_ungrounded += len(out["ungrounded_ids"])
        latencies.append(out["latency_s"])

        verdict = {}
        if c["expect_search"]:
            verdict = judge(c["prompt"], out)
            for k in scores:
                if isinstance(verdict.get(k), (int, float)):
                    scores[k].append(verdict[k])
        rows.append((c["prompt"], searched, routed_ok, len(out["recommendations"]),
                     len(out["ungrounded_ids"]), verdict, out["latency_s"]))

    def avg(xs):
        return f"{sum(xs) / len(xs):.2f}" if xs else "-"

    lines = [
        f"## Agent eval ({len(cases)} prompts, model: {model_name()})", "",
        "| Metric | Value |", "|---|---|",
        f"| Correct tool routing (search vs clarify) | {correct_routing}/{len(cases)} |",
        f"| Ungrounded recommendations | {total_ungrounded}/{total_recs} |",
        f"| Judge: relevance (1-5) | {avg(scores['relevance'])} |",
        f"| Judge: explanation quality (1-5) | {avg(scores['explanations'])} |",
        f"| Judge: language match (1-5) | {avg(scores['language_match'])} |",
        f"| Avg latency (s) | {avg(latencies)} |", "",
        "### Per prompt", "",
        "| Prompt | Searched | Routing ok | Recs | Ungrounded | Judge comment |", "|---|---|---|---|---|---|",
    ]
    for prompt, searched, ok, n, ung, v, _ in rows:
        lines.append(f"| {prompt} | {searched} | {'yes' if ok else 'NO'} | {n} | {ung} | {v.get('comment', '')} |")

    out_text = "\n".join(lines)
    print(out_text)
    (ROOT / "evals" / "results").mkdir(exist_ok=True)
    (ROOT / "evals" / "results" / "agent_eval.md").write_text(out_text + "\n")

    with get_conn() as conn:  # remove eval users' memory
        conn.execute("DELETE FROM messages WHERE user_id LIKE 'eval-%'")
        conn.execute("DELETE FROM user_profile WHERE user_id LIKE 'eval-%'")
        conn.execute("DELETE FROM saved_jobs WHERE user_id LIKE 'eval-%'")


if __name__ == "__main__":
    main()
