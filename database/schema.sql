-- AI Portfolio Database Schema
-- Phase 1: Three core tables for the ref code tracking system

-- CREATE TYPE application_outcome AS ENUM ('pending', 'got_call', 'rejected', 'no_response');

-- Table 1: applications — stores every job application you submit
CREATE TABLE IF NOT EXISTS applications (
    id              SERIAL PRIMARY KEY,
    company_name    TEXT NOT NULL,
    person_name     TEXT,
    position        TEXT NOT NULL,
    date_applied    DATE NOT NULL,
    outcome         application_outcome DEFAULT 'pending',
    ref_code        TEXT UNIQUE,
    notes           TEXT,
    outreach_channel   TEXT,
    contact_person     TEXT,
    role_category      TEXT,
    followed_up        BOOLEAN DEFAULT FALSE,
    follow_up_date     DATE,
    follow_up_response TEXT,
    outcome_date       DATE,
    rejection_reason   TEXT,
    assessment_status  TEXT DEFAULT 'not_run',
    created_at      TIMESTAMPTZ DEFAULT NOW()
);

-- Table 2: visits — logs every time a ref link is opened
CREATE TABLE IF NOT EXISTS visits (
    id              SERIAL PRIMARY KEY,
    ref_code        TEXT NOT NULL,
    timestamp       TIMESTAMPTZ DEFAULT NOW(),
    visit_count     INTEGER DEFAULT 1,
    pages_visited   TEXT,
    country         TEXT,
    visit_token     TEXT UNIQUE,
    is_return_visit BOOLEAN DEFAULT FALSE,
    visit_source    TEXT,
    time_on_site    INTEGER,
    utm_source      TEXT,
    utm_medium      TEXT
);

-- Table 3: ref_codes — maps opaque codes to applications
CREATE TABLE IF NOT EXISTS ref_codes (
    id              SERIAL PRIMARY KEY,
    ref_code        TEXT UNIQUE NOT NULL,
    application_id  INTEGER REFERENCES applications(id) ON DELETE CASCADE,
    created_date    TIMESTAMPTZ DEFAULT NOW(),
    is_active       BOOLEAN DEFAULT TRUE
);

-- Index for fast ref_code lookups on visits table
CREATE INDEX IF NOT EXISTS idx_visits_ref_code ON visits(ref_code);

-- Index for fast ref_code lookups on ref_codes table
CREATE INDEX IF NOT EXISTS idx_ref_codes_ref_code ON ref_codes(ref_code);

-- Index for application outcome filtering
CREATE INDEX IF NOT EXISTS idx_applications_outcome ON applications(outcome);

CREATE TABLE IF NOT EXISTS application_context (
    id             SERIAL PRIMARY KEY,
    application_id INTEGER REFERENCES applications(id) ON DELETE CASCADE,
    jd_text        TEXT NOT NULL,
    resume_text    TEXT NOT NULL,
    created_at     TIMESTAMPTZ DEFAULT NOW(),
    is_active      BOOLEAN DEFAULT TRUE
);

CREATE UNIQUE INDEX IF NOT EXISTS one_active_context_per_application
ON application_context (application_id)
WHERE is_active = TRUE;

CREATE TABLE IF NOT EXISTS fit_assessments (
    id               SERIAL PRIMARY KEY,
    application_id   INTEGER REFERENCES applications(id) ON DELETE CASCADE,
    context_id       INTEGER REFERENCES application_context(id),
    fit_score        TEXT,
    fit_confidence   TEXT,
    confidence_score FLOAT,
    signal_conflict  BOOLEAN DEFAULT FALSE,
    matching_skills  JSONB,
    missing_skills   JSONB,
    jd_weights       JSONB,
    rejected_terms   JSONB,
    failure_reason   TEXT,
    vocab_version    TEXT,
    created_at       TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_application_context_application_id
ON application_context(application_id);

CREATE INDEX IF NOT EXISTS idx_fit_assessments_application_latest
ON fit_assessments(application_id, created_at DESC, id DESC);

-- v1.4 (replacement fit assessment pipeline)
ALTER TABLE fit_assessments
ADD COLUMN IF NOT EXISTS raw_assessment JSONB;

ALTER TABLE application_context
ADD COLUMN IF NOT EXISTS industry TEXT;

-- v1.5 (visitor analytics): one row per page view, for every visitor
CREATE TABLE IF NOT EXISTS page_views (
    view_id        UUID PRIMARY KEY,
    visitor_id     TEXT NOT NULL,
    session_id     TEXT NOT NULL,
    ref_code       TEXT,
    path           TEXT NOT NULL,
    referrer_host  TEXT,
    utm_source     TEXT,
    utm_medium     TEXT,
    utm_campaign   TEXT,
    device         TEXT,
    country        TEXT,
    active_seconds INTEGER NOT NULL DEFAULT 0,
    max_scroll     INTEGER NOT NULL DEFAULT 0,
    is_internal    BOOLEAN NOT NULL DEFAULT FALSE,
    started_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_page_views_visitor ON page_views(visitor_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_page_views_session ON page_views(session_id);
CREATE INDEX IF NOT EXISTS idx_page_views_started ON page_views(started_at);

-- What was seen or clicked during a page view
CREATE TABLE IF NOT EXISTS page_events (
    id         SERIAL PRIMARY KEY,
    view_id    UUID NOT NULL REFERENCES page_views(view_id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    label      TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (view_id, name, label)
);

-- Login attempts, to slow down password guessing and to spot suspicious ones. Kept for 90 days.
-- The caller is a keyed hash, not an IP address.
CREATE TABLE IF NOT EXISTS login_attempts (
    id           SERIAL PRIMARY KEY,
    caller       TEXT NOT NULL,
    outcome      TEXT NOT NULL,  -- failed, blocked or success
    country      TEXT,
    user_agent   TEXT,
    attempted_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_login_attempts_caller ON login_attempts(caller, attempted_at);

-- The owner's own visits are kept but hidden from every report
ALTER TABLE visits
ADD COLUMN IF NOT EXISTS is_internal BOOLEAN NOT NULL DEFAULT FALSE;

-- v1.6 (job description on the application form): the newest row is the owner's current resume
CREATE TABLE IF NOT EXISTS resumes (
    id          SERIAL PRIMARY KEY,
    file_name   TEXT,
    resume_text TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- A job description can be saved before there's a resume
ALTER TABLE application_context
ALTER COLUMN resume_text DROP NOT NULL;
