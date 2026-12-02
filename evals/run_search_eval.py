"""Compare keyword search vs vector-only vs hybrid ranking on proxy-labelled queries.

Usage: python evals/run_search_eval.py
Writes:  evals/results/search_eval.md  (paste the table into the README)
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import get_conn                 # noqa: E402
from app.search import SKILL_BONUS, search_jobs  # noqa: E402
from evals.metrics import average, score_case    # noqa: E402

K = 5
STOP = {"a", "an", "and", "the", "for", "with", "in", "of", "to", "on"}


def keyword_search(query: str, limit: int = K) -> list[str]:
    """Baseline: Postgres full-text search, any query word may match (OR), ranked by ts_rank."""
    words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if w not in STOP]
    if not words:
        return []
    tsq = " | ".join(words)
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT j.title FROM jobs j
               WHERE to_tsvector('english', j.title || ' ' || j.description) @@ to_tsquery('english', %s)
               ORDER BY ts_rank(to_tsvector('english', j.title || ' ' || j.description),
                                to_tsquery('english', %s)) DESC
               LIMIT %s""",
            (tsq, tsq, limit),
        ).fetchall()
    return [r[0] for r in rows]


def semantic(case: dict, bonus: float) -> list[str]:
    res = search_jobs(
        case["query"],
        case.get("location"),
        case.get("job_type"),
        case.get("experience_level"),
        K,
        skill_bonus=bonus,
    )
    return [r["title"] for r in res]


def main():
    cases = json.loads((ROOT / "evals" / "search_cases.json").read_text())
    configs = {
        "Keyword (Postgres FTS)": lambda c: keyword_search(c["query"]),
        "Vector only": lambda c: semantic(c, 0.0),
        f"Hybrid (vector + skill bonus {SKILL_BONUS})": lambda c: semantic(c, SKILL_BONUS),
    }
    # keyword baseline ignores filters, so score it on unfiltered cases only for fairness
    per_config: dict[str, list[dict]] = {name: [] for name in configs}
    detail = []
    for c in cases:
        row = {"query": c["query"]}
        for name, fn in configs.items():
            if name.startswith("Keyword") and c.get("experience_level"):
                continue
            titles = fn(c)
            s = score_case(titles, c["title_any"], K)
            per_config[name].append(s)
            row[name] = s["p_at_k"]
        detail.append(row)

    lines = [f"## Search eval ({len(cases)} queries, k={K})", "",
             "| Method | Precision@5 | MRR | Hit@5 |", "|---|---|---|---|"]
    for name, rows in per_config.items():
        a = average(rows)
        lines.append(f"| {name} | {a['p_at_k']:.2f} | {a['mrr']:.2f} | {a['hit']:.2f} |")
    lines += ["", "Relevance = result title contains one of the query's keywords (proxy labels).",
              "Keyword baseline excludes the filtered query (it cannot apply metadata filters).", "",
              "### Per-query Precision@5", "", "| Query | " + " | ".join(configs) + " |",
              "|---|" + "---|" * len(configs)]
    for r in detail:
        cells = [f"{r[n]:.1f}" if n in r else "-" for n in configs]
        lines.append(f"| {r['query']} | " + " | ".join(cells) + " |")

    out = "\n".join(lines)
    print(out)
    (ROOT / "evals" / "results").mkdir(exist_ok=True)
    (ROOT / "evals" / "results" / "search_eval.md").write_text(out + "\n")


if __name__ == "__main__":
    main()
