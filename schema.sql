CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS companies (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    location    TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
    id                SERIAL PRIMARY KEY,
    title             TEXT NOT NULL,
    company_id        INT REFERENCES companies(id) ON DELETE SET NULL,
    location          TEXT,
    job_type          TEXT,            -- internship / full-time / part-time
    experience_level  TEXT,            -- fresher / junior / mid / senior
    description       TEXT NOT NULL,
    source_url        TEXT,
    posted_at         DATE,
    embedding         vector(384)      -- all-MiniLM-L6-v2 output size
);

CREATE TABLE IF NOT EXISTS skills (
    id    SERIAL PRIMARY KEY,
    name  TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS job_skills (
    job_id    INT REFERENCES jobs(id) ON DELETE CASCADE,
    skill_id  INT REFERENCES skills(id) ON DELETE CASCADE,
    PRIMARY KEY (job_id, skill_id)
);

-- Day 3-4: agent ke tools yahan save karenge
CREATE TABLE IF NOT EXISTS saved_jobs (
    id          SERIAL PRIMARY KEY,
    user_id     TEXT NOT NULL,
    job_id      INT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, job_id)
);

-- Agent memory: short-term chat history + long-term preferences
CREATE TABLE IF NOT EXISTS messages (
    id          BIGSERIAL PRIMARY KEY,
    user_id     TEXT NOT NULL,
    role        TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_user_idx ON messages (user_id, id);

CREATE TABLE IF NOT EXISTS user_profile (
    user_id      TEXT PRIMARY KEY,
    preferences  JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Vector index (cosine) + filter indexes
CREATE INDEX IF NOT EXISTS jobs_embedding_idx
    ON jobs USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS jobs_location_idx   ON jobs (lower(location));
CREATE INDEX IF NOT EXISTS jobs_job_type_idx   ON jobs (job_type);
CREATE INDEX IF NOT EXISTS job_skills_skill_idx ON job_skills (skill_id);
