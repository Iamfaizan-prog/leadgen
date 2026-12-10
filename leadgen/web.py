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


@app.post("/campaign/save")
def action_save_campaign(
    campaign_id: str = Form(...),
    niche: str = Form(...),
    region: str = Form(""),
    radius_km: float = Form(15.0),
    country: str = Form("US"),
    offer: str = Form(""),
    target_signals: str = Form(""),
    google_query: str = Form(""),
    exclude_domains: str = Form(""),
    exclude_name_keywords: str = Form(""),
    max_businesses: int = Form(150),
    max_ai_calls: int = Form(100),
    sender_name: str = Form(""),
    sender_business: str = Form(""),
    sender_email: str = Form(""),
    sender_postal: str = Form(""),
):
    with _db_pair() as (conn, _):
        existing = db.get_campaign(conn, campaign_id) or {"id": campaign_id, "niche": niche}
        updated = Campaign(
            **{
                **existing,
                "id": campaign_id.strip(),
                "niche": niche.strip(),
                "region": region.strip(),
                "radius_km": radius_km,
                "country": country,
                "offer": offer.strip(),
                "target_signals": [s.strip() for s in target_signals.split(",") if s.strip()],
                "google_query": google_query.strip(),
                "exclude_domains": [s.strip() for s in exclude_domains.split(",") if s.strip()],
                "exclude_name_keywords": [s.strip() for s in exclude_name_keywords.split(",") if s.strip()],
                "max_businesses": max(1, max_businesses),
                "max_ai_calls": max(0, max_ai_calls),
                "sender": Sender(
                    name=sender_name.strip(),
                    business=sender_business.strip(),
                    email=sender_email.strip(),
                    postal_address=sender_postal.strip(),
                ),
            }
        )
        db.save_campaign(conn, updated)
        config.save_campaign(updated)
        return RedirectResponse(f"/settings?campaign_id={quote(updated.id)}&msg=Campaign+saved", status_code=303)


@app.post("/campaign/rescore")
def action_rescore_campaign(campaign_id: str = Form(...)):
    with _db_pair() as (conn, _):
        campaign, _ = _active_campaign(conn, campaign_id)
        presets = config.load_presets()
        count = db.rescore_campaign_signals(conn, campaign, presets)
        return RedirectResponse(
            f"/leads?campaign_id={quote(campaign.id)}&msg=Re-scored+{count}+leads+from+stored+site+copy",
            status_code=303,
        )


@app.post("/campaign/delete")
def action_delete_campaign(campaign_id: str = Form(...)):
    with _db_pair() as (conn, _):
        db.delete_campaign(conn, campaign_id)
        yaml_path = config.CONFIG_DIR / f"campaign_{campaign_id}.yaml"
        if yaml_path.exists():
            yaml_path.unlink()
        return RedirectResponse("/?msg=Campaign+deleted", status_code=303)


@app.post("/run/{step}")
def action_run_step(
    step: str,
    campaign_id: str = Form(...),
    provider: str = Form("ddg"),
    offline: bool = Form(False),
    retry_failed: bool = Form(False),
):
    if step == "discover":
        _spawn_step(["discover", campaign_id, "--provider", provider])
    elif step == "crawl":
        cmd = ["crawl", campaign_id] + (["--retry-failed"] if retry_failed else [])
        _spawn_step(cmd)
    elif step == "enrich":
        cmd = ["enrich", campaign_id] + (["--offline"] if offline else [])
        _spawn_step(cmd)
    elif step == "all":
        cmd = ["run", campaign_id, "--provider", provider] + (["--offline"] if offline else [])
        _spawn_step(cmd)
    return RedirectResponse(f"/?campaign_id={quote(campaign_id)}&msg=Started+{step}+in+background", status_code=303)


@app.post("/leads/quick-add")
def action_quick_add(campaign_id: str = Form(...), urls_or_names: str = Form(...)):
    with _db_pair() as (conn, _):
        campaign, _ = _active_campaign(conn, campaign_id)
        items: list[LeadInput] = []
        for idx, line in enumerate(urls_or_names.splitlines(), start=1):
            raw = line.strip()
            if not raw:
                continue
            parts = [p.strip() for p in raw.split(",")]
            if len(parts) >= 2:
                name = parts[0]
                website, domain = discover.normalize_website(parts[1])
                phone = discover.normalize_phone(parts[2]) if len(parts) > 2 else ""
                email = parts[3].lower() if len(parts) > 3 else ""
            elif "." in raw and " " not in raw:
                website, domain = discover.normalize_website(raw)
                name = domain or raw
                phone = ""
                email = ""
            else:
                continue
            if not (website or phone or email):
                continue
            items.append(
                LeadInput(
                    name=name,
                    website=website,
                    domain=domain,
                    phone_e164=phone,
                    email=email,
                    source="manual",
                    source_id=f"manual:{idx}",
                )
            )
        stats = discover.ingest_leads(conn, campaign, items, limit=10_000)
        msg = f"Added {stats['imported']} leads ({stats['deduped']} merged)"
        return RedirectResponse(f"/?campaign_id={quote(campaign.id)}&msg={quote(msg)}", status_code=303)


@app.post("/import-csv")
async def action_import_csv(campaign_id: str = Form(...), file: UploadFile = File(...)):
    with _db_pair() as (conn, _):
        campaign, _ = _active_campaign(conn, campaign_id)
        raw = await file.read()
        rows = discover.parse_csv_bytes(raw)
        items = discover.discover_csv(rows, source_name=file.filename or "upload.csv")
        stats = discover.ingest_leads(conn, campaign, items, limit=100_000)
        msg = f"Imported {stats['imported']} new ({stats['deduped']} merged)"
        return RedirectResponse(f"/?campaign_id={quote(campaign.id)}&msg={quote(msg)}", status_code=303)


@app.post("/cache/clear")
def action_clear_cache(campaign_id: str = Form(...), kind: str = Form("all")):
    with _db_pair() as (_, cache_conn):
        removed = db.cache_clear(cache_conn, kind)
        return RedirectResponse(f"/settings?campaign_id={quote(campaign_id)}&msg=Cleared+{removed}+cache+rows", status_code=303)


@app.get("/leads", response_class=HTMLResponse)
def page_leads(
    request: Request,
    campaign_id: str | None = None,
    stage: str = "active",
    channel: str = "all",
    crawl_status: str = "all",
    min_score: int = 0,
    flagged_only: bool = False,
    followup_due: bool = False,
    search: str = "",
    page: int = 1,
    msg: str = "",
):
    with _db_pair() as (conn, _):
        campaign, all_campaigns = _active_campaign(conn, campaign_id)
        per_page = 50
        page = max(1, page)
        rows, total = db.query_leads(
            conn,
            campaign.id,
            stage=stage,
            channel=channel,
            crawl_status=crawl_status,
            min_score=min_score,
            flagged_only=flagged_only,
            followup_due=followup_due,
            search=search,
            limit=per_page,
            offset=(page - 1) * per_page,
        )
        total_pages = max(1, (total + per_page - 1) // per_page)
        stats = db.campaign_stats(conn, campaign.id)
        return templates.TemplateResponse(
            request,
            "leads.html",
            {
                "active_nav": "leads",
                "campaign": campaign,
                "campaigns": all_campaigns,
                "stats": stats,
                "rows": rows,
                "total": total,
                "page": page,
                "total_pages": total_pages,
                "stage": stage,
                "channel": channel,
                "crawl_status": crawl_status,
                "min_score": min_score,
                "flagged_only": flagged_only,
                "followup_due": followup_due,
                "search": search,
                "msg": msg,
            },
        )


@app.post("/leads/bulk")
def action_leads_bulk(
    campaign_id: str = Form(...),
    action: str = Form(...),
    ids: str = Form(""),
    return_to: str = Form("/leads"),
):
    parsed_ids = _parse_ids(ids)
    with _db_pair() as (conn, _):
        if action == "flag":
            n = db.bulk_set_flag(conn, parsed_ids, True)
            msg = f"Flagged {n} leads"
        elif action == "unflag":
            n = db.bulk_set_flag(conn, parsed_ids, False)
            msg = f"Unflagged {n} leads"
        elif action.startswith("stage:"):
            target_stage = action.split(":", 1)[1]
            for lid in parsed_ids:
                db.update_lead_stage(conn, lid, target_stage)
            msg = f"Moved {len(parsed_ids)} leads to {target_stage}"
        elif action == "delete":
            n = db.bulk_delete_leads(conn, parsed_ids)
            msg = f"Deleted {n} leads"
        elif action == "chatbot":
            return RedirectResponse(f"/chatbot?campaign_id={quote(campaign_id)}&ids={quote(ids)}", status_code=303)
        else:
            msg = "Unknown action"
    sep = "&" if "?" in return_to else "?"
    return RedirectResponse(f"{return_to}{sep}msg={quote(msg)}", status_code=303)


@app.post("/leads/{lead_id}/flag")
def action_toggle_flag(lead_id: int, campaign_id: str = Form(...), next_url: str = Form("/leads")):
    with _db_pair() as (conn, _):
        is_flagged = db.toggle_flag(conn, lead_id)
    sep = "&" if "?" in next_url else "?"
    msg = "Flagged lead" if is_flagged else "Removed flag"
    return RedirectResponse(f"{next_url}{sep}msg={quote(msg)}", status_code=303)


@app.get("/export")
def action_export(
    campaign_id: str,
    format: str = "csv",
    channel: str = "all",
    stage: str = "active",
    crawl_status: str = "all",
    min_score: int = 0,
    flagged_only: bool = False,
    followup_due: bool = False,
    search: str = "",
    ids: str = "",
):
    with _db_pair() as (conn, _):
        campaign, _ = _active_campaign(conn, campaign_id)
        parsed_ids = _parse_ids(ids) or None
        rows, _ = db.query_leads(
            conn,
            campaign.id,
            stage=stage if not parsed_ids else "all",
            channel=channel,
            crawl_status=crawl_status,
            min_score=min_score,
            flagged_only=flagged_only,
            followup_due=followup_due,
            search=search,
            ids=parsed_ids,
            limit=100_000,
            offset=0,
        )
        if stage == "approved":
            db.mark_exported(conn, [r["id"] for r in rows])

        if format == "json":
            return Response(
                content=outreach.export_leads_json(rows, campaign),
                media_type="application/json",
                headers={"Content-Disposition": f'attachment; filename="{campaign.id}_all_leads.json"'},
            )
        if format == "md":
            return Response(
                content=outreach.export_leads_markdown(rows, campaign),
                media_type="text/markdown",
                headers={"Content-Disposition": f'attachment; filename="{campaign.id}_ai_dossier.md"'},
            )
        return Response(
            content=outreach.export_leads_csv(rows, channel=channel),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{campaign.id}_{channel}.csv"'},
        )


@app.get("/print", response_class=HTMLResponse)
def page_print(
    request: Request,
    campaign_id: str,
    stage: str = "active",
    channel: str = "all",
    crawl_status: str = "all",
    min_score: int = 0,
    flagged_only: bool = False,
    followup_due: bool = False,
    search: str = "",
    ids: str = "",
):
    with _db_pair() as (conn, _):
        campaign, _ = _active_campaign(conn, campaign_id)
        parsed_ids = _parse_ids(ids) or None
        rows, _ = db.query_leads(
            conn,
            campaign.id,
            stage=stage if not parsed_ids else "all",
            channel=channel,
            crawl_status=crawl_status,
            min_score=min_score,
            flagged_only=flagged_only,
            followup_due=followup_due,
            search=search,
            ids=parsed_ids,
            limit=500,
            offset=0,
        )
        return templates.TemplateResponse(
            request,
            "print.html",
            {"campaign": campaign, "rows": rows, "generated_at": datetime.now().strftime("%b %d, %Y")},
        )


@app.get("/chatbot", response_class=HTMLResponse)
def page_chatbot(
    request: Request,
    campaign_id: str | None = None,
    batch_size: int = 10,
    limit: int = 50,
    include_no_site: bool = False,
    ids: str = "",
    msg: str = "",
):
    with _db_pair() as (conn, _):
        campaign, all_campaigns = _active_campaign(conn, campaign_id)
        presets = config.load_presets()
        stats = db.campaign_stats(conn, campaign.id)
        parsed_ids = _parse_ids(ids) or None
        bundles = enrich.build_prompt_bundles(
            conn,
            campaign,
            presets,
            limit=limit,
            batch_size=batch_size,
            require_site_text=not include_no_site,
            lead_ids=parsed_ids,
        )
        return templates.TemplateResponse(
            request,
            "chatbot.html",
            {
                "active_nav": "chatbot",
                "campaign": campaign,
                "campaigns": all_campaigns,
                "stats": stats,
                "bundles": bundles,
                "batch_size": batch_size,
                "limit": limit,
                "include_no_site": include_no_site,
                "selected_ids": ids,
                "msg": msg,
            },
        )


@app.post("/chatbot/import")
def action_chatbot_import(campaign_id: str = Form(...), raw_json: str = Form(...)):
    with _db_pair() as (conn, _):
        campaign, _ = _active_campaign(conn, campaign_id)
        try:
            res = enrich.apply_manual_chatbot_import(conn, campaign, raw_json)
            msg = f"Imported {res['applied']} enrichments"
            if res["errors"]:
                msg += f" ({len(res['errors'])} warnings)"
        except Exception as exc:
            msg = f"Import error: {exc}"
        return RedirectResponse(f"/chatbot?campaign_id={quote(campaign.id)}&msg={quote(msg)}", status_code=303)


@app.get("/review", response_class=HTMLResponse)
def page_review(request: Request, campaign_id: str | None = None, lead_id: int | None = None, msg: str = ""):
    with _db_pair() as (conn, _):
        campaign, all_campaigns = _active_campaign(conn, campaign_id)
        stats = db.campaign_stats(conn, campaign.id)
        target_id = lead_id or db.next_review_lead_id(conn, campaign.id)
        lead = db.get_lead(conn, target_id) if target_id else None
        if not lead:
            return templates.TemplateResponse(
                request,
                "review.html",
                {"active_nav": "review", "campaign": campaign, "campaigns": all_campaigns, "stats": stats, "lead": None, "msg": msg},
            )
        contacts = db.get_contacts(conn, lead["id"])
        sig_row = db.get_signals(conn, lead["id"])
        enrichment = db.get_enrichment(conn, lead["id"])
        draft = db.get_draft(conn, lead["id"])
        draft_text = (draft or {}).get("draft_text") or outreach.fallback_draft(lead, campaign, sig_row["signals"])
        claims = outreach.extract_claims(draft_text)
        next_id = db.next_review_lead_id(conn, campaign.id, after_id=lead["id"])
        primary_email = next((c["value"] for c in contacts if c["kind"] == "email"), "")
        return templates.TemplateResponse(
            request,
            "review.html",
            {
                "active_nav": "review",
                "campaign": campaign,
                "campaigns": all_campaigns,
                "stats": stats,
                "lead": lead,
                "contacts": contacts,
                "primary_email": primary_email,
                "signals": sig_row["signals"],
                "distilled_text": sig_row["distilled_text"],
                "enrichment": enrichment,
                "draft": draft,
                "draft_text": draft_text,
                "claims": claims,
                "preset_tags": PRESET_TAGS,
                "next_id": next_id,
                "msg": msg,
            },
        )


@app.post("/review/{lead_id}/notes")
async def action_save_notes(lead_id: int, request: Request):
    form = await request.form()
    campaign_id = str(form.get("campaign_id", ""))
    notes = str(form.get("notes", ""))
    tags = [str(t) for t in form.getlist("tags")]
    outcome_note = str(form.get("outcome_note", ""))
    with _db_pair() as (conn, _):
        db.save_lead_notes(conn, lead_id, notes, tags)
        if outcome_note:
            db.save_outcome_note(conn, lead_id, outcome_note)
    return RedirectResponse(f"/review?campaign_id={quote(campaign_id)}&lead_id={lead_id}&msg=Saved+notes", status_code=303)


@app.post("/review/{lead_id}/approve")
async def action_approve(lead_id: int, request: Request):
    form = await request.form()
    campaign_id = str(form.get("campaign_id", ""))
    draft_text = str(form.get("draft_text", ""))
    verified = [str(v) for v in form.getlist("verified_claims")]
    with _db_pair() as (conn, _):
        campaign, _ = _active_campaign(conn, campaign_id)
        settings = config.load_settings()
        try:
            prep = outreach.prepare_for_approval(campaign, draft_text, settings, verified)
            db.approve_draft(conn, lead_id, draft_text, prep["final_text"])
            next_id = db.next_review_lead_id(conn, campaign.id, after_id=lead_id)
            target = next_id or lead_id
            return RedirectResponse(f"/review?campaign_id={quote(campaign.id)}&lead_id={target}&msg=Approved+lead+{lead_id}", status_code=303)
        except Exception as exc:
            return RedirectResponse(f"/review?campaign_id={quote(campaign.id)}&lead_id={lead_id}&msg={quote(str(exc))}", status_code=303)


@app.post("/review/{lead_id}/stage")
def action_stage(lead_id: int, campaign_id: str = Form(...), stage: str = Form(...)):
    with _db_pair() as (conn, _):
        db.update_lead_stage(conn, lead_id, stage)
        next_id = db.next_review_lead_id(conn, campaign_id, after_id=lead_id)
    target = next_id or lead_id
    return RedirectResponse(f"/review?campaign_id={quote(campaign_id)}&lead_id={target}&msg=Marked+{stage}", status_code=303)
