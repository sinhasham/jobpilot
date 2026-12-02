# JobPilot: a conversational job-search agent

> Tell it what you want in English, Hindi or Hinglish. It searches by meaning, explains every match, remembers you, and never recommends a job that doesn't exist.

## The problem

Job boards are built on keywords and filters, and that fails exactly the people who need them most: students and early-career job seekers.

- **They don't know the right keywords.** A fresher searching "backend" misses "Software Development Engineer I". Searching "Python" returns hundreds of unranked listings.
- **No explanation.** A list of 400 results never says *why* a job fits you, so you open every tab and decide alone.
- **No memory.** Every visit starts from zero, even if you told the site your role, city and skills yesterday.
- **LLM chatbots on top of this are risky.** A naive "ask ChatGPT for jobs" flow invents companies and links that don't exist.

## The solution

JobPilot is an LLM agent with tools over a real jobs index:

1. **Understands intent.** You write "mujhe cloud devops ki job chahiye jisme kubernetes ho"; the agent turns it into an English search with filters.
2. **Retrieves by meaning.** Embeddings + pgvector find relevant roles even when the words differ, then a skill-overlap re-rank pushes jobs that actually require your skills to the top.
3. **Explains each match.** Every recommendation carries a one-line reason tied to your request.
4. **Remembers you.** Preferences (role, location, level, skills) and chat history persist in Postgres across sessions. You can save jobs to a shortlist.
5. **Stays honest.** The agent must finish through a validated `respond` tool, and every recommended job id is checked against what the tools actually returned. Invented ids are dropped and counted.
6. **Is measured.** Retrieval is compared against a keyword baseline (precision@5, MRR, hit@5), and the agent is scored for tool routing, grounding and answer quality.

## Architecture

```
 Browser UI ──► FastAPI ──► Agent loop (OpenAI-compatible LLM, tool calling)
                               │
        ┌──────────────┬───────┴────────┬───────────────────┐
   search_jobs     get_job_details   save_job / list_saved   update_preferences
        │                                   │                       │
        └────────────── Postgres + pgvector ─────────────────────────┘
        jobs · companies · skills · job_skills · saved_jobs · messages · user_profile
```

| Piece | Choice | Why |
|---|---|---|
| Storage + vectors | Postgres + pgvector | One system for SQL filters and similarity search |
| Embeddings | `all-MiniLM-L6-v2` (384 dims, local) | Free, fast, no API needed |
| Ranking | cosine similarity + 0.05 per matched skill | Simple, explainable, measurable |
| Agent | tool calling + structured `respond` tool | Validated output, easy grounding check |
| LLM provider | any OpenAI-compatible API | Works with OpenAI, Gemini, Groq, etc. via env vars |

## Features

- Semantic job search with location / type / experience filters
- Multi-tool agent: search, job details, save, list saved, remember preferences
- Memory: last 10 messages + persistent preferences per user
- English / Hindi / Hinglish queries (the LLM translates to English before searching)
- Grounding check on every recommendation
- Chat UI with job cards, save button and shortlist
- Security hardening (sessions, rate limits, CSP, CSRF checks, masked errors) with 30+ security tests
- Evals + offline unit tests
- Dockerfile and docker-compose

## Run it

```bash
# 1. Database (pgvector). Schema is applied automatically on first start.
docker compose up -d db
#    Already started it earlier (Day 1)? Apply the new tables once:
#    docker compose exec -T db psql -U jobpilot -d jobpilot < schema.sql

# 2. Python env
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env          # then set LLM_API_KEY (and LLM_BASE_URL / LLM_MODEL if not OpenAI)

# 3. Load data (sample first)
python scripts/load_data.py data/sample_jobs.csv

# 4. Start
uvicorn app.main:app --reload
# open http://localhost:8000
```

### Using the Kaggle LinkedIn dataset

```bash
python scripts/load_data.py data/LinkedIn_RDB_three.csv \
  --title-col title --desc-col description \
  --location-col job_location --type-col work_type --exp-col level \
  --filter-col job_domain --filter-values "Information Technology,Engineering" \
  --limit 3000
```

> The UI is at `/`. API docs and the raw `/search` endpoint are disabled by default; for local debugging set `ENABLE_DOCS=1` and `ENABLE_DEBUG_ENDPOINTS=1` in `.env`.

### Everything in Docker

```bash
docker compose up --build      # app on http://localhost:8000, loads .env for the LLM key
```

## Evaluation

```bash
python evals/run_search_eval.py     # no LLM key needed
python evals/run_agent_eval.py      # needs LLM_API_KEY
python -m pytest -q                 # offline unit tests (no DB, no network)
```

**Search.** 20 queries. A result counts as relevant if its title contains one of the query's keywords (proxy labels, see `evals/search_cases.json`). Three methods: Postgres full-text keyword search, vector-only, and hybrid.

<!-- Paste evals/results/search_eval.md numbers here after running -->
| Method | Precision@5 | MRR | Hit@5 |
|---|---|---|---|
| Keyword (Postgres FTS) | _run eval_ | | |
| Vector only | _run eval_ | | |
| Hybrid (vector + skill bonus) | _run eval_ | | |

**Agent.** 10 prompts including Hinglish and deliberately vague ones. Metrics: correct tool routing (search vs ask a question), ungrounded recommendation rate, and LLM-as-judge scores (1-5) for relevance, explanation quality and language match.

<!-- Paste evals/results/agent_eval.md numbers here after running -->

## Security

Threat model: a public demo whose attackers want to read other users' data, burn the LLM API budget, or hijack the browser UI.

| Threat | Mitigation |
|---|---|
| Reading other users' history / saved jobs (IDOR) | Identity is a server-issued random session cookie (HttpOnly, SameSite=Lax, Secure over HTTPS). The client never sends a user id; every query is scoped to the session. `/history/{id}` style routes don't exist. |
| Cross-site requests (CSRF) | Origin / `Sec-Fetch-Site` checks on every POST, SameSite cookie, strict request validation (`extra="forbid"`). |
| Bill-draining / DoS | Per-session and per-IP rate limits, daily cap on LLM-backed requests, 8 KB body limit, input length caps, DB pool + statement timeouts. |
| SQL injection | Parameterised queries only; `LIKE` wildcards escaped; a test asserts payloads never appear in the SQL text. |
| XSS | Strict CSP (`script-src 'self'`, no inline JS/CSS), all dynamic text via `textContent`, only `http(s)` links, `rel=noopener noreferrer`. |
| Prompt injection through job text | Tool results are labelled untrusted in the system prompt; the agent can only call a fixed tool set; `user_id` is injected by the server (the model cannot choose it); recommended ids are verified against real tool results. |
| Information leakage | Generic error messages (details only in server logs); no tool traces in API responses; `/health` returns only `{"status":"ok"}`; Swagger/OpenAPI and the raw `/search` endpoint are **off by default**. |
| Network exposure | Host header allow-list; DB and app ports bound to `127.0.0.1` in compose; container runs as non-root with all capabilities dropped. |
| Unbounded data growth / privacy | Max 200 messages and 100 saved jobs per user; `scripts/purge_old_data.py` deletes data older than N days. |
| Vulnerable dependencies | `pip-audit` clean and `bandit` clean at time of writing. |

Run the checks yourself: `python -m pytest -q` (44 tests incl. IDOR, CSRF, rate limit, header, error-masking, injection tests), `bandit -r app scripts evals`, `pip-audit -r requirements.txt`.

**Before deploying publicly (required):**
1. Put it behind HTTPS (Render / Railway / Fly / Caddy / nginx do this for you) and set `COOKIE_SECURE=1`, `TRUST_PROXY=1` (only if the proxy sets `X-Forwarded-For`), and `ALLOWED_HOSTS=your-domain.com`.
2. Use a strong `POSTGRES_PASSWORD` and a managed Postgres that is not publicly reachable.
3. Keep `ENABLE_DOCS=0` and `ENABLE_DEBUG_ENDPOINTS=0`. Set a billing limit on your LLM API key.
4. Never commit `.env`. It is in `.gitignore`.

**What this does not guarantee:** no system is "unhackable". This has not had a professional penetration test. The in-memory rate limiter is per process (use Redis if you run several instances), prompt injection can be reduced but not eliminated, and sessions are anonymous (clearing cookies loses your data). Treat it as a hardened demo, not a bank.

## Design decisions and limitations

- **Proxy labels.** Search relevance is judged by title keywords, which is cheap and repeatable but imperfect. Hand-labelling the top results per query would be more rigorous.
- **Skill extraction is a fixed keyword list** (`scripts/load_data.py`). It misses skills not on the list; an LLM or NER pass is the obvious upgrade.
- **Embedding model is English-only.** Hinglish works because the agent translates the query to English first, not because the embeddings understand it.
- **Dataset is US-centric** (LinkedIn postings), so demo queries use US locations. The schema is dataset-agnostic; load an India dataset to demo Indian cities.
- **Anonymous sessions, no accounts.** Identity is a random server-issued cookie; there are no logins, so data doesn't follow you across devices. Fine for a demo; add real auth for production.
- **Judge bias.** The LLM judge uses the same model family as the agent, so treat its scores as directional.

## Roadmap

- Resume upload to infer skills automatically
- Cross-encoder reranker on the top 50 candidates
- Larger hand-labelled eval set and A/B of ranking weights
- Auth, rate limiting, and saved-job alerts

## Why I built this

I'm a final-year student and student placement coordinator. Finding the right openings is the hard part for most students: they know their skills but not the job titles that match them. JobPilot is my attempt at a search experience that starts from what you can do and explains why a role fits.

## Project layout

```
app/        FastAPI app, agent loop, tools, memory, search, chat UI (app/static)
scripts/    load_data.py (CSV -> Postgres + embeddings)
evals/      search + agent evals, test cases, metrics
tests/      offline unit tests (fake LLM)
schema.sql  tables + indexes
```
