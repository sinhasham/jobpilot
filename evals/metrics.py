"""Retrieval metrics. A result is 'relevant' if its title contains any of the case's keywords.

These are proxy labels (cheap to produce on any dataset). For a more rigorous eval,
hand-label the top results for each query and replace `relevant()`.
"""


def relevant(title: str, keywords: list[str]) -> bool:
    t = f" {title.lower()} "
    return any(k.lower() in t for k in keywords)


def score_case(titles: list[str], keywords: list[str], k: int = 5) -> dict:
    flags = [relevant(t, keywords) for t in titles[:k]]
    return {
        "p_at_k": sum(flags) / k,  # divide by k even if fewer results came back
        "mrr": next((1 / (i + 1) for i, f in enumerate(flags) if f), 0.0),
        "hit": 1.0 if any(flags) else 0.0,
    }


def average(rows: list[dict]) -> dict:
    if not rows:
        return {"p_at_k": 0.0, "mrr": 0.0, "hit": 0.0}
    return {k: sum(r[k] for r in rows) / len(rows) for k in rows[0]}
