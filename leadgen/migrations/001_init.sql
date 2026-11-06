CREATE TABLE IF NOT EXISTS campaigns (
    id TEXT PRIMARY KEY,
    config_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL,
    step TEXT NOT NULL,
    status TEXT NOT NULL,
    stats_json TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    website TEXT NOT NULL DEFAULT '',
    domain TEXT NOT NULL DEFAULT '',
    phone_e164 TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT 'new',
    excluded_reason TEXT NOT NULL DEFAULT '',
    crawl_status TEXT NOT NULL DEFAULT 'pending',
    crawl_reason TEXT NOT NULL DEFAULT '',
    base_score INTEGER NOT NULL DEFAULT 0,
    total_score INTEGER NOT NULL DEFAULT 0,
    score_breakdown_json TEXT NOT NULL DEFAULT '{}',
    ai_status TEXT NOT NULL DEFAULT 'pending',
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    own_domain INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(lead_id, kind, value)
);

CREATE TABLE IF NOT EXISTS site_signals (
    lead_id INTEGER PRIMARY KEY REFERENCES leads(id) ON DELETE CASCADE,
    signals_json TEXT NOT NULL DEFAULT '{}',
    distilled_text TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS enrichments (
    lead_id INTEGER PRIMARY KEY REFERENCES leads(id) ON DELETE CASCADE,
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    fit_verdict TEXT NOT NULL DEFAULT 'unknown',
    summary TEXT NOT NULL DEFAULT '',
    pain_angles_json TEXT NOT NULL DEFAULT '[]',
    email_hook TEXT NOT NULL DEFAULT '',
    call_opener TEXT NOT NULL DEFAULT '',
    raw_json TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS drafts (
    lead_id INTEGER PRIMARY KEY REFERENCES leads(id) ON DELETE CASCADE,
    draft_text TEXT NOT NULL DEFAULT '',
    final_text TEXT NOT NULL DEFAULT '',
    approved_hash TEXT NOT NULL DEFAULT '',
    approved_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'drafted',
    edited INTEGER NOT NULL DEFAULT 0,
    exported_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS api_quota (
    quota_key TEXT PRIMARY KEY,
    count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_leads_rank ON leads(campaign_id, stage, total_score DESC, id);
CREATE INDEX IF NOT EXISTS idx_leads_domain ON leads(campaign_id, domain);
CREATE INDEX IF NOT EXISTS idx_leads_phone ON leads(campaign_id, phone_e164);
CREATE INDEX IF NOT EXISTS idx_leads_crawl ON leads(campaign_id, crawl_status);
CREATE INDEX IF NOT EXISTS idx_leads_ai ON leads(campaign_id, ai_status);
CREATE INDEX IF NOT EXISTS idx_contacts_lead ON contacts(lead_id, kind);
CREATE INDEX IF NOT EXISTS idx_runs_campaign ON pipeline_runs(campaign_id, id DESC);
