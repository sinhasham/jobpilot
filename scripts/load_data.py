"""Load a jobs CSV into Postgres, extract skills, store embeddings.

Usage:
  python scripts/load_data.py data/sample_jobs.csv
  python scripts/load_data.py data/kaggle.csv --title-col "job_title" \
      --company-col "company" --location-col "job_location" \
      --desc-col "job_description" --limit 3000

Only title + description are required; other columns are optional.
"""
import argparse
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.db import get_conn          # noqa: E402
from app.embeddings import embed     # noqa: E402

# Simple keyword skill extractor (good enough for Day 1; improve later)
SKILLS = [
    "python", "java", "javascript", "typescript", "go", "rust", "c++", "sql",
    "postgresql", "mysql", "mongodb", "redis", "docker", "kubernetes",
    "terraform", "aws", "azure", "gcp", "fastapi", "django", "flask",
    "react", "node", "llm", "rag", "nlp", "pytorch", "tensorflow",
    "embeddings", "ci/cd", "git", "linux", "spark", "kafka", "airflow",
]


def extract_skills(text: str) -> list[str]:
    low = text.lower()
    found = []
    for s in SKILLS:
        if re.search(rf"(?<![a-z0-9]){re.escape(s)}(?![a-z0-9])", low):
            found.append(s)
    return found


def clean(v) -> str | None:
    return None if pd.isna(v) else str(v).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--title-col", default="title")
    ap.add_argument("--desc-col", default="description")
    ap.add_argument("--company-col", default="company")
    ap.add_argument("--location-col", default="location")
    ap.add_argument("--type-col", default="job_type")
    ap.add_argument("--exp-col", default="experience_level")
    ap.add_argument("--url-col", default="url")
    ap.add_argument("--filter-col", default=None,
                    help="only keep rows where this column is in --filter-values")
    ap.add_argument("--filter-values", default=None,
                    help="comma separated, e.g. 'Information Technology,Engineering'")
    ap.add_argument("--limit", type=int, default=5000)
    ap.add_argument("--batch", type=int, default=64)
    args = ap.parse_args()

    df = pd.read_csv(args.csv)
    if args.filter_col and args.filter_values:
        keep = [v.strip().lower() for v in args.filter_values.split(",")]
        df = df[df[args.filter_col].astype(str).str.lower().isin(keep)]
    df = df.dropna(subset=[args.title_col, args.desc_col]).head(args.limit)
    print(f"Loading {len(df)} jobs...")

    def col(row, name):
        return clean(row[name]) if name in df.columns else None

    with get_conn() as conn:
        for start in range(0, len(df), args.batch):
            chunk = df.iloc[start:start + args.batch]
            texts = [
                f"{r[args.title_col]}. {str(r[args.desc_col])[:1500]}"
                for _, r in chunk.iterrows()
            ]
            vecs = embed(texts)

            for (_, r), vec in zip(chunk.iterrows(), vecs):
                company = col(r, args.company_col)
                company_id = None
                if company:
                    company_id = conn.execute(
                        """INSERT INTO companies (name) VALUES (%s)
                           ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name
                           RETURNING id""",
                        (company,),
                    ).fetchone()[0]

                desc = str(r[args.desc_col])
                job_id = conn.execute(
                    """INSERT INTO jobs (title, company_id, location, job_type,
                                         experience_level, description, source_url, embedding)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                    (
                        str(r[args.title_col]).strip(), company_id,
                        col(r, args.location_col), col(r, args.type_col),
                        col(r, args.exp_col), desc, col(r, args.url_col), vec,
                    ),
                ).fetchone()[0]

                for sk in extract_skills(f"{r[args.title_col]} {desc}"):
                    sid = conn.execute(
                        """INSERT INTO skills (name) VALUES (%s)
                           ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name
                           RETURNING id""",
                        (sk,),
                    ).fetchone()[0]
                    conn.execute(
                        "INSERT INTO job_skills VALUES (%s,%s) ON CONFLICT DO NOTHING",
                        (job_id, sid),
                    )
            conn.commit()
            print(f"  {min(start + args.batch, len(df))}/{len(df)}")
    print("Done.")


if __name__ == "__main__":
    main()
