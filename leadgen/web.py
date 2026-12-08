from __future__ import annotations

import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from . import config, db, discover, enrich, outreach
from .models import Campaign, Country, LeadInput, Sender

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

app = FastAPI(title="leadgen")

PRESET_TAGS = ["Hot lead", "Has portal", "Call first", "Follow up", "Verify manually", "Bad fit"]


@contextmanager
def _db_pair():
    conn = db.connect()
    cache_conn = db.connect_cache()
    try:
        yield conn, cache_conn
    finally:
        conn.close()
        cache_conn.close()


def _campaigns_index(conn) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for path in config.campaign_files():
        try:
            c = config.load_campaign(path)
            if not db.get_campaign(conn, c.id):
                db.save_campaign(conn, c)
            else:
                c = Campaign(**db.get_campaign(conn, c.id))
            seen[c.id] = {"campaign": c, "label": f"{c.id} ({path.name})"}
        except Exception:
            continue
    for row in db.list_campaigns(conn):
        cid = row.get("id")
        if cid and cid not in seen:
            try:
                c = Campaign(**row)
                seen[cid] = {"campaign": c, "label": f"{cid} (db)"}
            except Exception:
                continue
    return list(seen.values())


def _active_campaign(conn, cid: str | None) -> tuple[Campaign, list[dict[str, Any]]]:
    items = _campaigns_index(conn)
    if not items:
        default = Campaign(id="default_01", niche="accounting", region="Chicago, Illinois, United States", country=Country.US)
        db.save_campaign(conn, default)
        items = [{"campaign": default, "label": default.id}]
    chosen = next((i["campaign"] for i in items if i["campaign"].id == cid), items[0]["campaign"])
    return chosen, items


def _spawn_step(args: list[str]) -> None:
    subprocess.Popen(
        [sys.executable, "-m", "leadgen", *args],
        cwd=str(config.BASE_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _parse_ids(raw: str) -> list[int]:
    return [int(x) for x in (raw or "").split(",") if x.strip().isdigit()]


@app.get("/", response_class=HTMLResponse)
def page_run(request: Request, campaign_id: str | None = None, msg: str = ""):
    with _db_pair() as (conn, cache_conn):
        campaign, all_campaigns = _active_campaign(conn, campaign_id)
        settings = config.load_settings()
        presets = config.load_presets()
        stats = db.campaign_stats(conn, campaign.id)
        runs = db.recent_runs(conn, campaign.id, limit=10)
        top_signals = db.campaign_signal_summary(conn, campaign.id)
        groq_ok, groq_msg = enrich.provider_available("groq", settings)
        return templates.TemplateResponse(
            request,
            "run.html",
            {
                "active_nav": "run",
                "campaign": campaign,
                "campaigns": all_campaigns,
                "presets": presets,
                "stats": stats,
                "runs": runs,
                "top_signals": top_signals,
                "is_running": any(r["status"] == "running" for r in runs),
                "ua_placeholder": config.user_agent_is_placeholder(settings.user_agent),
                "groq_ok": groq_ok,
                "groq_msg": groq_msg,
                "msg": msg,
            },
        )


@app.get("/settings", response_class=HTMLResponse)
def page_settings(request: Request, campaign_id: str | None = None, msg: str = ""):
    with _db_pair() as (conn, cache_conn):
        campaign, all_campaigns = _active_campaign(conn, campaign_id)
        settings = config.load_settings()
        presets = config.load_presets()
        stats = db.campaign_stats(conn, campaign.id)
        providers = {name: enrich.provider_available(name, settings) for name in settings.ai.provider_order}
        return templates.TemplateResponse(
            request,
            "settings.html",
            {
                "active_nav": "settings",
                "campaign": campaign,
                "campaigns": all_campaigns,
                "presets": presets,
                "stats": stats,
                "settings": settings,
                "providers": providers,
                "cache": db.cache_stats(cache_conn),
                "ua_placeholder": config.user_agent_is_placeholder(settings.user_agent),
                "msg": msg,
            },
        )


@app.get("/api/run-status")
def api_run_status(campaign_id: str):
    with _db_pair() as (conn, _):
        runs = db.recent_runs(conn, campaign_id, limit=5)
        stats = db.campaign_stats(conn, campaign_id)
        return JSONResponse({"running": any(r["status"] == "running" for r in runs), "stats": stats, "runs": runs})


@app.get("/api/lead/{lead_id}")
def api_lead_detail(lead_id: int):
    with _db_pair() as (conn, _):
        lead = db.get_lead(conn, lead_id)
        if not lead:
            return JSONResponse({"error": "Not found"}, status_code=404)
        return JSONResponse(
            {
                "lead": lead,
                "contacts": db.get_contacts(conn, lead_id),
                "signals": db.get_signals(conn, lead_id),
                "enrichment": db.get_enrichment(conn, lead_id),
                "draft": db.get_draft(conn, lead_id),
            }
        )


@app.post("/campaign/new")
def action_new_campaign(
    campaign_id: str = Form(...),
    niche: str = Form(...),
    region: str = Form(""),
    country: str = Form("US"),
    offer: str = Form(""),
):
    with _db_pair() as (conn, _):
        presets = config.load_presets()
        preset = presets.get(niche.strip())
        c = Campaign(
            id=campaign_id.strip().replace(" ", "_"),
            niche=niche.strip(),
            region=region.strip(),
            country=country,
            offer=offer.strip(),
            target_signals=list(preset.default_signals) if preset else [],
        )
        db.save_campaign(conn, c)
        config.save_campaign(c)
        return RedirectResponse(f"/?campaign_id={quote(c.id)}&msg=Created+campaign+{quote(c.id)}", status_code=303)

