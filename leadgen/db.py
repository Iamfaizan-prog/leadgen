from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from . import config

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    target = str(path or config.LEADS_DB_PATH)
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    apply_migrations(conn)
    return conn


def apply_migrations(conn: sqlite3.Connection) -> None:
    current = int(conn.execute("PRAGMA user_version").fetchone()[0])
    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    for sql_file in files:
        version = int(sql_file.name.split("_", 1)[0])
        if version > current:
            conn.executescript(sql_file.read_text(encoding="utf-8"))
            conn.execute(f"PRAGMA user_version = {version}")
            conn.commit()
            current = version


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# ------------------------------------------------------------------ cache.db
def connect_cache(path: Path | str | None = None) -> sqlite3.Connection:
    target = str(path or config.CACHE_DB_PATH)
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS http_cache (
            key TEXT PRIMARY KEY,
            payload BLOB NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_cache (
            key TEXT PRIMARY KEY,
            payload TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        """
    )
    conn.commit()
    return conn


def http_cache_get(cache_conn: sqlite3.Connection, key: str, ttl_days: float) -> dict[str, Any] | None:
    if ttl_days <= 0:
        return None
    row = cache_conn.execute("SELECT payload, created_at FROM http_cache WHERE key=?", (key,)).fetchone()
    if not row:
        return None
    if (time.time() - float(row["created_at"])) >= ttl_days * 86400.0:
        return None
    try:
        raw = zlib.decompress(row["payload"]).decode("utf-8")
        return json.loads(raw)
    except Exception:
        return None


def http_cache_set(cache_conn: sqlite3.Connection, key: str, data: dict[str, Any]) -> None:
    compressed = zlib.compress(json.dumps(data, ensure_ascii=False).encode("utf-8"), level=6)
    cache_conn.execute(
        """INSERT INTO http_cache(key, payload, created_at) VALUES (?,?,?)
           ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, created_at=excluded.created_at""",
        (key, compressed, time.time()),
    )
    cache_conn.commit()


def ai_cache_get(cache_conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    row = cache_conn.execute("SELECT payload FROM ai_cache WHERE key=?", (key,)).fetchone()
    return _loads(row["payload"], None) if row else None


def ai_cache_set(cache_conn: sqlite3.Connection, key: str, data: dict[str, Any]) -> None:
    cache_conn.execute(
        """INSERT INTO ai_cache(key, payload, created_at) VALUES (?,?,?)
           ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, created_at=excluded.created_at""",
        (key, _dumps(data), time.time()),
    )
    cache_conn.commit()


def cache_stats(cache_conn: sqlite3.Connection) -> dict[str, int]:
    http_n = int(cache_conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0])
    ai_n = int(cache_conn.execute("SELECT COUNT(*) FROM ai_cache").fetchone()[0])
    return {"http": http_n, "ai": ai_n}


def cache_clear(cache_conn: sqlite3.Connection, kind: str = "all") -> int:
    total = 0
    if kind in {"all", "http"}:
        total += int(cache_conn.execute("DELETE FROM http_cache").rowcount)
    if kind in {"all", "ai"}:
        total += int(cache_conn.execute("DELETE FROM ai_cache").rowcount)
    cache_conn.commit()
    return total


# ------------------------------------------------------------------ campaigns & runs
def save_campaign(conn: sqlite3.Connection, campaign: Any) -> str:
    data = campaign.model_dump(mode="json") if hasattr(campaign, "model_dump") else dict(campaign)
    cid = data["id"]
    stamp = now_iso()
    conn.execute(
        """INSERT INTO campaigns(id, config_json, created_at, updated_at) VALUES (?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET config_json=excluded.config_json, updated_at=excluded.updated_at""",
        (cid, _dumps(data), stamp, stamp),
    )
    conn.commit()
    return cid


def get_campaign(conn: sqlite3.Connection, campaign_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT config_json FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
    return _loads(row["config_json"], None) if row else None


def list_campaigns(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT config_json FROM campaigns ORDER BY updated_at DESC").fetchall()
    return [_loads(r["config_json"], {}) for r in rows]


def start_run(conn: sqlite3.Connection, campaign_id: str, step: str) -> int:
    cur = conn.execute(
        "INSERT INTO pipeline_runs(campaign_id, step, status, started_at) VALUES (?,?,?,?)",
        (campaign_id, step, "running", now_iso()),
    )
    conn.commit()
    return int(cur.lastrowid)


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    status: str = "completed",
    stats: dict[str, Any] | None = None,
    error: str = "",
) -> None:
    conn.execute(
        "UPDATE pipeline_runs SET status=?, stats_json=?, error=?, finished_at=? WHERE id=?",
        (status, _dumps(stats or {}), error, now_iso(), run_id),
    )
    conn.commit()


def recent_runs(conn: sqlite3.Connection, campaign_id: str, limit: int = 12) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM pipeline_runs WHERE campaign_id=? ORDER BY id DESC LIMIT ?",
        (campaign_id, limit),
    ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["stats"] = _loads(item.pop("stats_json", "{}"), {})
        out.append(item)
    return out


# ------------------------------------------------------------------ quota
def quota_get(conn: sqlite3.Connection, key: str) -> int:
    row = conn.execute("SELECT count FROM api_quota WHERE quota_key=?", (key,)).fetchone()
    return int(row["count"]) if row else 0


def quota_bump(conn: sqlite3.Connection, key: str, amount: int = 1) -> int:
    stamp = now_iso()
    conn.execute(
        """INSERT INTO api_quota(quota_key, count, updated_at) VALUES (?,?,?)
           ON CONFLICT(quota_key) DO UPDATE SET count=api_quota.count + excluded.count, updated_at=excluded.updated_at""",
        (key, amount, stamp),
    )
    conn.commit()
    return quota_get(conn, key)


# ------------------------------------------------------------------ leads & contacts
def get_lead(conn: sqlite3.Connection, lead_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    data["score_breakdown"] = _loads(data.pop("score_breakdown_json", "{}"), {})
    data["tags"] = _loads(data.pop("tags_json", "[]"), [])
    data["flagged"] = bool(data.get("flagged"))
    return data


def delete_campaign(conn: sqlite3.Connection, campaign_id: str) -> None:
    conn.execute("DELETE FROM campaigns WHERE id=?", (campaign_id,))
    conn.commit()


def toggle_flag(conn: sqlite3.Connection, lead_id: int) -> bool:
    row = conn.execute("SELECT flagged FROM leads WHERE id=?", (lead_id,)).fetchone()
    if not row:
        return False
    new_val = 0 if row["flagged"] else 1
    conn.execute("UPDATE leads SET flagged=?, updated_at=? WHERE id=?", (new_val, now_iso(), lead_id))
    conn.commit()
    return bool(new_val)


def save_lead_notes(conn: sqlite3.Connection, lead_id: int, notes: str, tags: list[str]) -> None:
    clean_tags = [t.strip() for t in tags if t.strip()]
    conn.execute(
        "UPDATE leads SET notes=?, tags_json=?, updated_at=? WHERE id=?",
        (notes.strip(), _dumps(clean_tags), now_iso(), lead_id),
    )
    conn.commit()


def bulk_update_stage(conn: sqlite3.Connection, lead_ids: Iterable[int], stage: str) -> int:
    ids = [int(i) for i in lead_ids]
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    cur = conn.execute(
        f"UPDATE leads SET stage=?, updated_at=? WHERE id IN ({placeholders})",
        [stage, now_iso(), *ids],
    )
    conn.commit()
    return int(cur.rowcount)


def bulk_set_flag(conn: sqlite3.Connection, lead_ids: Iterable[int], flagged: bool) -> int:
    ids = [int(i) for i in lead_ids]
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    cur = conn.execute(
        f"UPDATE leads SET flagged=?, updated_at=? WHERE id IN ({placeholders})",
        [1 if flagged else 0, now_iso(), *ids],
    )
    conn.commit()
    return int(cur.rowcount)


def bulk_delete_leads(conn: sqlite3.Connection, lead_ids: Iterable[int]) -> int:
    ids = [int(i) for i in lead_ids]
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    cur = conn.execute(f"DELETE FROM leads WHERE id IN ({placeholders})", ids)
    conn.commit()
    return int(cur.rowcount)


def find_existing_lead(
    conn: sqlite3.Connection,
    campaign_id: str,
    *,
    domain: str = "",
    phone_e164: str = "",
    name: str = "",
) -> dict[str, Any] | None:
    if domain:
        row = conn.execute(
            "SELECT * FROM leads WHERE campaign_id=? AND domain=? LIMIT 1", (campaign_id, domain)
        ).fetchone()
        if row:
            return dict(row)
    if phone_e164:
        row = conn.execute(
            "SELECT * FROM leads WHERE campaign_id=? AND phone_e164=? LIMIT 1", (campaign_id, phone_e164)
        ).fetchone()
        if row:
            return dict(row)
    if name:
        row = conn.execute(
            "SELECT * FROM leads WHERE campaign_id=? AND lower(name)=lower(?) LIMIT 1", (campaign_id, name)
        ).fetchone()
        if row:
            return dict(row)
    return None


def upsert_contacts(
    conn: sqlite3.Connection,
    lead_id: int,
    contacts: Iterable[Any],
    *,
    replace: bool = False,
    commit: bool = True,
) -> None:
    if replace:
        conn.execute("DELETE FROM contacts WHERE lead_id=?", (lead_id,))
    stamp = now_iso()
    rows = []
    for item in contacts:
        d = item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item)
        val = str(d.get("value", "")).strip()
        if not val:
            continue
        rows.append(
            (lead_id, d["kind"], val, str(d.get("source_url", "")), 1 if d.get("own_domain") else 0, stamp)
        )
    if rows:
        conn.executemany(
            """INSERT OR IGNORE INTO contacts(lead_id, kind, value, source_url, own_domain, created_at)
               VALUES (?,?,?,?,?,?)""",
            rows,
        )
    if commit:
        conn.commit()


def get_contacts(conn: sqlite3.Connection, lead_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM contacts WHERE lead_id=? ORDER BY own_domain DESC, kind, value", (lead_id,)
    ).fetchall()
    return [dict(r) for r in rows]


def contact_summary(conn: sqlite3.Connection, lead_id: int) -> dict[str, Any]:
    rows = get_contacts(conn, lead_id)
    emails = [r["value"] for r in rows if r["kind"] == "email"]
    phones = [r["value"] for r in rows if r["kind"] == "phone"]
    forms = [r["value"] for r in rows if r["kind"] == "form"]
    socials = [r["value"] for r in rows if r["kind"] == "social"]
    generic = {
        "info", "contact", "hello", "hi", "admin", "office", "enquiries", "enquiry",
        "sales", "support", "mail", "team", "reception", "bookings", "noreply",
    }
    named_email = any(e.split("@", 1)[0].lower() not in generic for e in emails if "@" in e)
    own_domain_email = any(bool(r["own_domain"]) for r in rows if r["kind"] == "email")
    return {
        "emails": emails,
        "phones": phones,
        "forms": forms,
        "socials": socials,
        "has_email": bool(emails),
        "has_phone": bool(phones),
        "has_form": bool(forms),
        "has_social": bool(socials),
        "gate": bool(emails or phones or forms),
        "named_email": named_email,
        "own_domain_email": own_domain_email,
    }


def list_leads_to_crawl(conn: sqlite3.Connection, campaign_id: str, *, retry_failed: bool = False) -> list[dict[str, Any]]:
    if retry_failed:
        sql = "SELECT * FROM leads WHERE campaign_id=? AND stage NOT IN ('approved','exported','contacted','replied','won','lost') ORDER BY id"
    else:
        sql = "SELECT * FROM leads WHERE campaign_id=? AND crawl_status='pending' ORDER BY id"
    return [dict(r) for r in conn.execute(sql, (campaign_id,)).fetchall()]


def save_crawl_result(
    conn: sqlite3.Connection,
    lead_id: int,
    *,
    crawl_status: str,
    crawl_reason: str,
    stage: str,
    excluded_reason: str,
    base_score: int,
    total_score: int,
    breakdown: dict[str, int],
    signals: dict[str, Any],
    distilled_text: str,
    contacts: Iterable[Any],
    commit: bool = False,
) -> None:
    stamp = now_iso()
    conn.execute(
        """UPDATE leads
           SET crawl_status=?, crawl_reason=?, stage=?, excluded_reason=?,
               base_score=?, total_score=?, score_breakdown_json=?, updated_at=?
           WHERE id=?""",
        (
            crawl_status,
            crawl_reason,
            stage,
            excluded_reason,
            int(base_score),
            int(total_score),
            _dumps(breakdown),
            stamp,
            lead_id,
        ),
    )
    upsert_contacts(conn, lead_id, contacts, replace=False, commit=False)
    conn.execute(
        """INSERT INTO site_signals(lead_id, signals_json, distilled_text, updated_at) VALUES (?,?,?,?)
           ON CONFLICT(lead_id) DO UPDATE SET
             signals_json=excluded.signals_json,
             distilled_text=excluded.distilled_text,
             updated_at=excluded.updated_at""",
        (lead_id, _dumps(signals), distilled_text, stamp),
    )
    if commit:
        conn.commit()


def get_signals(conn: sqlite3.Connection, lead_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT signals_json, distilled_text FROM site_signals WHERE lead_id=?", (lead_id,)).fetchone()
    if not row:
        return {"signals": {}, "distilled_text": ""}
    return {"signals": _loads(row["signals_json"], {}), "distilled_text": row["distilled_text"]}


def list_leads_for_enrichment(
    conn: sqlite3.Connection,
    campaign_id: str,
    *,
    limit: int = 100,
    include_already_enriched: bool = False,
    require_site_text: bool = True,
) -> list[dict[str, Any]]:
    ai_clause = "" if include_already_enriched else "AND l.ai_status IN ('pending', 'failed', 'needs_manual')"
    site_clause = (
        "AND l.crawl_status='ok' AND COALESCE(ss.distilled_text, '') != ''"
        if require_site_text
        else ""
    )
    rows = conn.execute(
        f"""SELECT l.*, ss.signals_json, ss.distilled_text
            FROM leads l
            LEFT JOIN site_signals ss ON ss.lead_id = l.id
            WHERE l.campaign_id=?
              AND l.excluded_reason=''
              AND l.stage != 'excluded'
              {ai_clause}
              {site_clause}
            ORDER BY l.base_score DESC, l.id ASC
            LIMIT ?""",
        (campaign_id, limit),
    ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["signals"] = _loads(item.pop("signals_json", "{}"), {})
        item["score_breakdown"] = _loads(item.pop("score_breakdown_json", "{}"), {})
        out.append(item)
    return out


def save_enrichment(
    conn: sqlite3.Connection,
    lead_id: int,
    *,
    provider: str,
    model: str,
    fit_verdict: str,
    summary: str,
    pain_angles: list[str],
    email_hook: str,
    call_opener: str,
    raw_json: str,
    ai_status: str,
    total_score: int,
    breakdown: dict[str, int],
    draft_text: str,
    error: str = "",
    commit: bool = True,
) -> None:
    stamp = now_iso()
    conn.execute(
        """INSERT INTO enrichments(
             lead_id, provider, model, fit_verdict, summary, pain_angles_json,
             email_hook, call_opener, raw_json, error, updated_at
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(lead_id) DO UPDATE SET
             provider=excluded.provider, model=excluded.model, fit_verdict=excluded.fit_verdict,
             summary=excluded.summary, pain_angles_json=excluded.pain_angles_json,
             email_hook=excluded.email_hook, call_opener=excluded.call_opener,
             raw_json=excluded.raw_json, error=excluded.error, updated_at=excluded.updated_at""",
        (
            lead_id, provider, model, fit_verdict, summary, _dumps(pain_angles),
            email_hook, call_opener, raw_json, error, stamp,
        ),
    )
    conn.execute(
        """UPDATE leads
           SET ai_status=?, total_score=?, score_breakdown_json=?,
               stage=CASE WHEN stage IN ('new','crawled') AND ?='ok' THEN 'enriched' ELSE stage END,
               updated_at=?
           WHERE id=?""",
        (ai_status, int(total_score), _dumps(breakdown), ai_status, stamp, lead_id),
    )
    if draft_text.strip():
        save_draft(conn, lead_id, draft_text, edited=False, commit=False)
    if commit:
        conn.commit()


def get_enrichment(conn: sqlite3.Connection, lead_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM enrichments WHERE lead_id=?", (lead_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    data["pain_angles"] = _loads(data.pop("pain_angles_json", "[]"), [])
    return data


def save_draft(
    conn: sqlite3.Connection,
    lead_id: int,
    draft_text: str,
    *,
    edited: bool = True,
    commit: bool = True,
) -> None:
    stamp = now_iso()
    guard = "drafts.approved_at=''" if edited else "drafts.approved_at='' AND drafts.edited=0"
    conn.execute(
        f"""INSERT INTO drafts(lead_id, draft_text, edited, updated_at) VALUES (?,?,?,?)
            ON CONFLICT(lead_id) DO UPDATE SET
              draft_text=excluded.draft_text,
              edited=excluded.edited,
              updated_at=excluded.updated_at
            WHERE {guard}""",
        (lead_id, draft_text, 1 if edited else 0, stamp),
    )
    if commit:
        conn.commit()


def approve_draft(conn: sqlite3.Connection, lead_id: int, draft_text: str, final_text: str) -> str:
    digest = hashlib.sha256(final_text.encode("utf-8")).hexdigest()
    stamp = now_iso()
    conn.execute(
        """INSERT INTO drafts(lead_id, draft_text, final_text, approved_hash, approved_at, status, edited, updated_at)
           VALUES (?,?,?,?,?,'approved',1,?)
           ON CONFLICT(lead_id) DO UPDATE SET
             draft_text=excluded.draft_text,
             final_text=excluded.final_text,
             approved_hash=excluded.approved_hash,
             approved_at=excluded.approved_at,
             status='approved',
             edited=1,
             updated_at=excluded.updated_at""",
        (lead_id, draft_text, final_text, digest, stamp, stamp),
    )
    conn.execute("UPDATE leads SET stage='approved', updated_at=? WHERE id=?", (stamp, lead_id))
    conn.commit()
    return digest


def get_draft(conn: sqlite3.Connection, lead_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM drafts WHERE lead_id=?", (lead_id,)).fetchone()
    return dict(row) if row else None


def update_lead_stage(conn: sqlite3.Connection, lead_id: int, stage: str) -> None:
    stamp = now_iso()
    conn.execute(
        """UPDATE leads
           SET stage=?,
               contacted_at=CASE WHEN ?='contacted' AND contacted_at='' THEN ? ELSE contacted_at END,
               updated_at=?
           WHERE id=?""",
        (stage, stage, stamp, stamp, lead_id),
    )
    if stage in {"exported", "contacted", "replied", "won", "lost"}:
        conn.execute(
            """UPDATE drafts SET status=?,
                 exported_at=CASE WHEN ?='exported' AND exported_at='' THEN ? ELSE exported_at END,
                 updated_at=?
               WHERE lead_id=?""",
            (stage, stage, stamp, stamp, lead_id),
        )
    conn.commit()


def save_outcome_note(conn: sqlite3.Connection, lead_id: int, outcome_note: str) -> None:
    conn.execute(
        "UPDATE leads SET outcome_note=?, updated_at=? WHERE id=?",
        (outcome_note.strip(), now_iso(), lead_id),
    )
    conn.commit()


def mark_exported(conn: sqlite3.Connection, lead_ids: Iterable[int]) -> None:
    ids = [int(i) for i in lead_ids]
    if not ids:
        return
    stamp = now_iso()
    placeholders = ",".join("?" for _ in ids)
    conn.execute(
        f"UPDATE leads SET stage=CASE WHEN stage='approved' THEN 'exported' ELSE stage END, updated_at=? WHERE id IN ({placeholders})",
        [stamp, *ids],
    )
    conn.execute(
        f"UPDATE drafts SET exported_at=?, status=CASE WHEN status='approved' THEN 'exported' ELSE status END, updated_at=? WHERE lead_id IN ({placeholders})",
        [stamp, stamp, *ids],
    )
    conn.commit()


def _lead_filter_sql(
    campaign_id: str,
    *,
    stage: str = "active",
    channel: str = "all",
    crawl_status: str = "all",
    min_score: int = 0,
    flagged_only: bool = False,
    followup_due: bool = False,
    search: str = "",
    ids: list[int] | None = None,
) -> tuple[str, list[Any]]:
    clauses = ["l.campaign_id=?"]
    params: list[Any] = [campaign_id]
    if ids:
        placeholders = ",".join("?" for _ in ids)
        clauses.append(f"l.id IN ({placeholders})")
        params.extend(ids)
    if stage == "active":
        clauses.append("l.stage != 'excluded'")
    elif stage and stage != "all":
        clauses.append("l.stage = ?")
        params.append(stage)
    if crawl_status and crawl_status != "all":
        clauses.append("l.crawl_status = ?")
        params.append(crawl_status)
    if flagged_only:
        clauses.append("l.flagged = 1")
    if followup_due:
        clauses.append("l.stage = 'contacted' AND l.contacted_at != '' AND (julianday('now') - julianday(l.contacted_at)) >= 3")
    if channel == "email":
        clauses.append("EXISTS (SELECT 1 FROM contacts c WHERE c.lead_id=l.id AND c.kind='email')")
    elif channel == "phone":
        clauses.append("EXISTS (SELECT 1 FROM contacts c WHERE c.lead_id=l.id AND c.kind='phone')")
    elif channel == "form":
        clauses.append("EXISTS (SELECT 1 FROM contacts c WHERE c.lead_id=l.id AND c.kind='form')")
    if min_score > 0:
        clauses.append("l.total_score >= ?")
        params.append(int(min_score))
    if search.strip():
        like = f"%{search.strip().lower()}%"
        clauses.append(
            "(lower(l.name) LIKE ? OR lower(l.domain) LIKE ? OR lower(l.address) LIKE ? OR lower(l.notes) LIKE ? OR lower(l.tags_json) LIKE ?)"
        )
        params.extend([like, like, like, like, like])
    return " AND ".join(clauses), params


def query_leads(
    conn: sqlite3.Connection,
    campaign_id: str,
    *,
    stage: str = "active",
    channel: str = "all",
    crawl_status: str = "all",
    min_score: int = 0,
    flagged_only: bool = False,
    followup_due: bool = False,
    search: str = "",
    ids: list[int] | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    where, params = _lead_filter_sql(
        campaign_id,
        stage=stage,
        channel=channel,
        crawl_status=crawl_status,
        min_score=min_score,
        flagged_only=flagged_only,
        followup_due=followup_due,
        search=search,
        ids=ids,
    )
    total = int(conn.execute(f"SELECT COUNT(*) FROM leads l WHERE {where}", params).fetchone()[0])
    sql = f"""
        SELECT l.*,
               ss.signals_json, ss.distilled_text,
               e.provider AS ai_provider, e.model AS ai_model, e.fit_verdict,
               e.summary, e.pain_angles_json, e.email_hook, e.call_opener,
               d.final_text, d.draft_text, d.approved_at,
               (SELECT GROUP_CONCAT(c.value, '; ') FROM contacts c WHERE c.lead_id=l.id AND c.kind='email') AS emails_csv,
               (SELECT GROUP_CONCAT(c.value, '; ') FROM contacts c WHERE c.lead_id=l.id AND c.kind='phone') AS phones_csv,
               (SELECT GROUP_CONCAT(c.value, '; ') FROM contacts c WHERE c.lead_id=l.id AND c.kind='form') AS forms_csv,
               (SELECT GROUP_CONCAT(c.value, '; ') FROM contacts c WHERE c.lead_id=l.id AND c.kind='social') AS socials_csv
        FROM leads l
        LEFT JOIN site_signals ss ON ss.lead_id = l.id
        LEFT JOIN enrichments e ON e.lead_id = l.id
        LEFT JOIN drafts d ON d.lead_id = l.id
        WHERE {where}
        ORDER BY l.flagged DESC, l.total_score DESC, l.base_score DESC, l.id ASC
        LIMIT ? OFFSET ?
    """
    rows = conn.execute(sql, [*params, limit, offset]).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["score_breakdown"] = _loads(item.pop("score_breakdown_json", "{}"), {})
        item["tags"] = _loads(item.pop("tags_json", "[]"), [])
        item["flagged"] = bool(item.get("flagged"))
        item["signals"] = _loads(item.pop("signals_json", "{}"), {})
        item["pain_angles"] = _loads(item.pop("pain_angles_json", "[]"), [])
        out.append(item)
    return out, total


def campaign_stats(conn: sqlite3.Connection, campaign_id: str) -> dict[str, int]:
    row = conn.execute(
        """SELECT
             COUNT(*) AS total,
             SUM(CASE WHEN crawl_status='pending' THEN 1 ELSE 0 END) AS crawl_pending,
             SUM(CASE WHEN crawl_status='ok' THEN 1 ELSE 0 END) AS crawl_ok,
             SUM(CASE WHEN stage='excluded' THEN 1 ELSE 0 END) AS excluded,
             SUM(CASE WHEN stage!='excluded' AND crawl_status!='pending' THEN 1 ELSE 0 END) AS active,
             SUM(CASE WHEN ai_status='ok' THEN 1 ELSE 0 END) AS enriched,
             SUM(CASE WHEN flagged=1 THEN 1 ELSE 0 END) AS flagged,
             SUM(CASE WHEN stage='approved' THEN 1 ELSE 0 END) AS approved,
             SUM(CASE WHEN stage='exported' THEN 1 ELSE 0 END) AS exported,
             SUM(CASE WHEN stage='contacted' THEN 1 ELSE 0 END) AS contacted,
             SUM(CASE WHEN stage='replied' THEN 1 ELSE 0 END) AS replied,
             SUM(CASE WHEN stage='contacted' AND contacted_at != '' AND (julianday('now') - julianday(contacted_at)) >= 3 THEN 1 ELSE 0 END) AS followup_due
           FROM leads WHERE campaign_id=?""",
        (campaign_id,),
    ).fetchone()
    return {k: int(row[k] or 0) for k in row.keys()}


def campaign_signal_summary(conn: sqlite3.Connection, campaign_id: str) -> list[tuple[str, int]]:
    """Top detected tech stack, portals, hiring, and keyword hits across active crawled leads."""
    from collections import Counter

    rows = conn.execute(
        """SELECT ss.signals_json
           FROM site_signals ss
           JOIN leads l ON l.id = ss.lead_id
           WHERE l.campaign_id=? AND l.crawl_status='ok' AND l.stage != 'excluded'""",
        (campaign_id,),
    ).fetchall()
    counts: Counter[str] = Counter()
    for r in rows:
        sig = _loads(r["signals_json"], {})
        for item in sig.get("cms") or []:
            counts[item] += 1
        for item in sig.get("tools") or []:
            counts[item] += 1
        for item in sig.get("keyword_hits") or []:
            counts[f"hit:{item}"] += 1
        if sig.get("has_client_portal"):
            counts["Client Portal"] += 1
        if sig.get("has_careers_page"):
            counts["Careers / Hiring"] += 1
        if (sig.get("pdf_count") or 0) > 0:
            counts["Downloadable PDFs"] += 1
    return counts.most_common(10)


def rescore_campaign_signals(conn: sqlite3.Connection, campaign: Any, presets: dict[str, Any]) -> int:
    """Re-match target_signals against stored site copy and recompute scores with zero network calls."""
    from . import config, score

    target_kws = [k.lower() for k in config.effective_target_signals(campaign, presets)]
    rows = conn.execute(
        """SELECT l.*, ss.signals_json, ss.distilled_text, e.fit_verdict, e.pain_angles_json
           FROM leads l
           JOIN site_signals ss ON ss.lead_id = l.id
           LEFT JOIN enrichments e ON e.lead_id = l.id
           WHERE l.campaign_id=? AND l.crawl_status='ok' AND l.stage != 'excluded'""",
        (campaign.id,),
    ).fetchall()
    updated = 0
    stamp = now_iso()
    with transaction(conn):
        for r in rows:
            lead = dict(r)
            sig = _loads(lead.get("signals_json"), {})
            distilled = (lead.get("distilled_text") or "").lower()
            sig["keyword_hits"] = [kw for kw in target_kws if kw in distilled]
            cs = contact_summary(conn, lead["id"])
            base_score, breakdown = score.compute_base_score(lead, cs, sig)
            total_score = base_score
            if lead.get("fit_verdict"):
                angles = _loads(lead.get("pain_angles_json"), [])
                total_score, breakdown = score.compute_total_score(
                    base_score, breakdown, lead["fit_verdict"], len(angles)
                )
            conn.execute(
                "UPDATE site_signals SET signals_json=?, updated_at=? WHERE lead_id=?",
                (_dumps(sig), stamp, lead["id"]),
            )
            conn.execute(
                "UPDATE leads SET base_score=?, total_score=?, score_breakdown_json=?, updated_at=? WHERE id=?",
                (base_score, total_score, _dumps(breakdown), stamp, lead["id"]),
            )
            updated += 1
    return updated


def next_review_lead_id(conn: sqlite3.Connection, campaign_id: str, after_id: int | None = None) -> int | None:
    if after_id is None:
        row = conn.execute(
            """SELECT id FROM leads
               WHERE campaign_id=? AND stage IN ('crawled','enriched') AND excluded_reason=''
               ORDER BY total_score DESC, id ASC LIMIT 1""",
            (campaign_id,),
        ).fetchone()
        if row:
            return int(row["id"])
    row = conn.execute(
        """SELECT id FROM leads
           WHERE campaign_id=? AND excluded_reason='' AND id != COALESCE(?, -1)
             AND stage IN ('crawled','enriched','approved')
           ORDER BY CASE WHEN stage IN ('crawled','enriched') THEN 0 ELSE 1 END,
                    total_score DESC, id ASC
           LIMIT 1""",
        (campaign_id, after_id),
    ).fetchone()
    return int(row["id"]) if row else None
