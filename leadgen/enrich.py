from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from typing import Any

import httpx
from pydantic import ValidationError

from . import config, db, outreach, score
from .models import Campaign, EnrichmentItem, FitVerdict, Preset, Settings, SiteSignals

log = logging.getLogger(__name__)

OPENAI_COMPAT_ENDPOINTS = {
    "groq": ("https://api.groq.com/openai/v1/chat/completions", "GROQ_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1/chat/completions", "OPENROUTER_API_KEY"),
    "deepseek": ("https://api.deepseek.com/chat/completions", "DEEPSEEK_API_KEY"),
}


class AIProviderError(RuntimeError):
    def __init__(self, kind: str, message: str, *, retry_after: float = 0.0) -> None:
        super().__init__(message)
        self.kind = kind  # auth_error | rate_limited | provider_down | unavailable
        self.retry_after = retry_after


def provider_available(name: str, settings: Settings) -> tuple[bool, str]:
    if name in OPENAI_COMPAT_ENDPOINTS:
        _, env_name = OPENAI_COMPAT_ENDPOINTS[name]
        return (True, "ok") if config.api_key(env_name) else (False, f"{env_name} not set")
    if name == "gemini":
        return (True, "ok") if config.api_key("GEMINI_API_KEY") else (False, "GEMINI_API_KEY not set")
    if name == "ollama":
        try:
            r = httpx.get(settings.ai.ollama_url.rstrip("/") + "/api/tags", timeout=2.0)
            if r.status_code < 400:
                return True, "ok"
        except Exception:
            pass
        return False, "Ollama not reachable"
    return False, f"Unknown provider '{name}'"


def build_single_lead_prompt(
    lead: dict[str, Any],
    campaign: Campaign,
    presets: dict[str, Preset],
    contact_summary: dict[str, Any],
) -> str:
    signals = SiteSignals(**(lead.get("signals") or {}))
    targets = config.effective_target_signals(campaign, presets)
    payload = {
        "lead_id": lead["id"],
        "business_name": lead["name"],
        "domain": lead.get("domain", ""),
        "address": lead.get("address", ""),
        "contacts_present": {
            "email": bool(contact_summary.get("has_email")),
            "phone": bool(contact_summary.get("has_phone")),
            "form": bool(contact_summary.get("has_form")),
        },
        "site_signals": {
            "cms": signals.cms,
            "tools": signals.tools,
            "has_client_portal": signals.has_client_portal,
            "has_careers_page": signals.has_careers_page,
            "pdf_count": signals.pdf_count,
            "keyword_hits": signals.keyword_hits,
        },
        "site_text": lead.get("distilled_text", "")[:1800],
    }
    return (
        "You are a concise B2B research analyst. Base your answer ONLY on the evidence below; never invent facts or metrics.\n\n"
        f"OFFER BEING PITCHED: {campaign.offer or campaign.niche}\n"
        f"TARGET SIGNALS: {', '.join(targets) or 'General fit'}\n\n"
        f"LEAD EVIDENCE:\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n\n"
        "Return ONLY one JSON object (no markdown commentary) with these exact keys:\n"
        '{"lead_id": ' + str(lead["id"]) + ', "fit_verdict": "strong|moderate|weak", '
        '"summary": "1-2 sentences on what this business does", '
        '"pain_angles": ["specific concrete observation 1", "observation 2"], '
        '"email_hook": "1 personalized opening sentence grounded in the site evidence", '
        '"call_opener": "15-second cold-call opening line", '
        '"outreach_draft": "Short 3-4 sentence plain-text email body without any signature or fabricated numbers"}'
    )


# ------------------------------------------------------------------ Chatbot Bridge (Copy-Out / Paste-Back)
def build_prompt_bundles(
    conn: Any,
    campaign: Campaign,
    presets: dict[str, Preset],
    *,
    limit: int = 30,
    batch_size: int = 10,
    max_chars: int = 11000,
    require_site_text: bool = True,
    lead_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    """Create copy-pasteable batch prompts sized to fit any web chatbot comfortably."""
    if lead_ids:
        leads, _ = db.query_leads(conn, campaign.id, stage="all", ids=lead_ids, limit=len(lead_ids))
    else:
        leads = db.list_leads_for_enrichment(
            conn, campaign.id, limit=limit, include_already_enriched=False, require_site_text=require_site_text
        )
    if not leads:
        return []
    targets = config.effective_target_signals(campaign, presets)

    header = (
        "Analyze each business below strictly from its extracted evidence (never invent numbers, clients, or claims).\n"
        f"OFFER: {campaign.offer or campaign.niche}\n"
        f"TARGET SIGNALS: {', '.join(targets) or 'General B2B fit'}\n\n"
        "Return ONLY a single JSON array inside a ```json code block. Include one object per lead_id:\n"
        "[\n"
        '  {\n'
        '    "lead_id": 123,\n'
        '    "fit_verdict": "strong | moderate | weak",\n'
        '    "summary": "What they actually do in 1-2 sentences",\n'
        '    "pain_angles": ["specific observation from evidence"],\n'
        '    "email_hook": "1 specific opening sentence referencing their site",\n'
        '    "call_opener": "15-second cold-call opener",\n'
        '    "outreach_draft": "Short 3-4 sentence plain-text email body (no footer/signature)"\n'
        '  }\n'
        "]\n\n"
        "LEADS:\n"
    )

    bundles: list[dict[str, Any]] = []
    current_blocks: list[str] = []
    current_ids: list[int] = []
    current_len = len(header)

    for lead in leads:
        sig = SiteSignals(**(lead.get("signals") or {}))
        cs = db.contact_summary(conn, lead["id"])
        channels = [k for k in ("email", "phone", "form") if cs.get(f"has_{k}")]
        snippet = (lead.get("distilled_text") or "").replace("\n", " ").strip()[:800]
        block = (
            f"---\n"
            f"lead_id: {lead['id']} | name: {lead['name']} | domain: {lead.get('domain') or 'none'} | "
            f"base_score: {lead['base_score']} | channels: {','.join(channels)}\n"
            f"cms: {','.join(sig.cms) or 'unknown'} | tools: {','.join(sig.tools) or 'none'} | "
            f"portal={sig.has_client_portal} careers={sig.has_careers_page} pdfs={sig.pdf_count} "
            f"hits={','.join(sig.keyword_hits) or 'none'}\n"
            f"site_text: {snippet or '[no site copy extracted]'}\n"
        )
        if current_blocks and (len(current_blocks) >= batch_size or current_len + len(block) > max_chars):
            bundles.append({
                "index": len(bundles) + 1,
                "lead_ids": list(current_ids),
                "count": len(current_ids),
                "text": header + "\n".join(current_blocks),
            })
            current_blocks = []
            current_ids = []
            current_len = len(header)

        current_blocks.append(block)
        current_ids.append(int(lead["id"]))
        current_len += len(block)

    if current_blocks:
        bundles.append({
            "index": len(bundles) + 1,
            "lead_ids": list(current_ids),
            "count": len(current_ids),
            "text": header + "\n".join(current_blocks),
        })
    return bundles


def _extract_json_candidates(raw: str) -> Any:
    text = (raw or "").strip()
    if not text:
        raise ValueError("Empty response")

    fenced = re.findall(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    candidates = [f.strip() for f in fenced if f.strip()] if fenced else [text]

    for cand in candidates:
        cleaned = re.sub(r",\s*([}\]])", r"\1", cand)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass
        # Try slicing outermost [ ... ] or { ... }
        for open_ch, close_ch in (("[", "]"), ("{", "}")):
            s = cleaned.find(open_ch)
            e = cleaned.rfind(close_ch)
            if s != -1 and e > s:
                sliced = re.sub(r",\s*([}\]])", r"\1", cleaned[s : e + 1])
                try:
                    return json.loads(sliced)
                except json.JSONDecodeError:
                    continue
    raise ValueError("Could not locate valid JSON object or array in text")


def parse_chatbot_output(raw_text: str) -> tuple[list[EnrichmentItem], list[str]]:
    """Tolerantly parse pasted chatbot JSON (array or object) into validated items."""
    parsed = _extract_json_candidates(raw_text)
    if isinstance(parsed, dict):
        if isinstance(parsed.get("leads"), list):
            items_raw = parsed["leads"]
        elif isinstance(parsed.get("results"), list):
            items_raw = parsed["results"]
        else:
            items_raw = [parsed]
    elif isinstance(parsed, list):
        items_raw = parsed
    else:
        raise ValueError("Parsed JSON must be an object or array")

    valid: list[EnrichmentItem] = []
    errors: list[str] = []
    for idx, raw in enumerate(items_raw, start=1):
        if not isinstance(raw, dict):
            errors.append(f"Item #{idx}: not a JSON object")
            continue
        norm = dict(raw)
        if "lead_id" not in norm and "id" in norm:
            norm["lead_id"] = norm["id"]
        if "fit_verdict" not in norm and "fit" in norm:
            norm["fit_verdict"] = norm["fit"]
        if "pain_angles" not in norm and "angles" in norm:
            norm["pain_angles"] = norm["angles"]
        try:
            item = EnrichmentItem.model_validate(norm)
            valid.append(item)
        except ValidationError as exc:
            errors.append(f"Item #{idx}: {exc}")
    return valid, errors


def apply_manual_chatbot_import(
    conn: Any,
    campaign: Campaign,
    raw_text: str,
) -> dict[str, Any]:
    items, errors = parse_chatbot_output(raw_text)
    applied = 0
    missing_ids: list[int] = []

    with db.transaction(conn):
        for item in items:
            if item.lead_id is None:
                errors.append("Skipped an item missing lead_id")
                continue
            lead = db.get_lead(conn, int(item.lead_id))
            if not lead or lead["campaign_id"] != campaign.id:
                missing_ids.append(int(item.lead_id))
                continue
            total, breakdown = score.compute_total_score(
                int(lead["base_score"]),
                lead["score_breakdown"],
                item.fit_verdict,
                len(item.pain_angles),
            )
            draft = item.outreach_draft.strip() or outreach.fallback_draft(lead, campaign)
            db.save_enrichment(
                conn,
                lead["id"],
                provider="manual_chatbot",
                model="pasted",
                fit_verdict=item.fit_verdict.value,
                summary=item.summary,
                pain_angles=item.pain_angles,
                email_hook=item.email_hook,
                call_opener=item.call_opener,
                raw_json=item.model_dump_json(),
                ai_status="ok",
                total_score=total,
                breakdown=breakdown,
                draft_text=draft,
                commit=False,
            )
            applied += 1

    return {"applied": applied, "missing_ids": missing_ids, "errors": errors}


# ------------------------------------------------------------------ Automated Async API Caller (Groq primary)
async def _call_provider(
    client: httpx.AsyncClient,
    provider: str,
    model: str,
    prompt: str,
    settings: Settings,
) -> str:
    if provider in OPENAI_COMPAT_ENDPOINTS:
        url, env_name = OPENAI_COMPAT_ENDPOINTS[provider]
        key = config.api_key(env_name)
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        if provider == "openrouter":
            headers.update({"HTTP-Referer": "http://localhost", "X-Title": "leadgen-local"})
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
            "max_tokens": settings.ai.max_tokens,
            "response_format": {"type": "json_object"},
        }
        resp = await client.post(url, headers=headers, json=payload, timeout=60.0)
        if resp.status_code in {401, 403}:
            raise AIProviderError("auth_error", f"{provider} HTTP {resp.status_code}")
        if resp.status_code == 429:
            ra = float(resp.headers.get("retry-after", "5") or 5)
            raise AIProviderError("rate_limited", f"{provider} rate limited", retry_after=min(ra, 30.0))
        if resp.status_code >= 400:
            raise AIProviderError("provider_down", f"{provider} HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        return ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")

    if provider == "gemini":
        key = config.api_key("GEMINI_API_KEY")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        resp = await client.post(
            url,
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
            },
            timeout=60.0,
        )
        if resp.status_code in {401, 403}:
            raise AIProviderError("auth_error", f"gemini HTTP {resp.status_code}")
        if resp.status_code == 429:
            raise AIProviderError("rate_limited", "gemini rate limited", retry_after=5.0)
        resp.raise_for_status()
        parts = (((resp.json().get("candidates") or [{}])[0]).get("content") or {}).get("parts") or []
        return "".join(str(p.get("text", "")) for p in parts)

    if provider == "ollama":
        url = settings.ai.ollama_url.rstrip("/") + "/api/chat"
        resp = await client.post(
            url,
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "format": "json",
                "options": {"temperature": 0.2},
            },
            timeout=90.0,
        )
        resp.raise_for_status()
        return (resp.json().get("message") or {}).get("content", "")

    raise AIProviderError("unavailable", f"Unknown provider {provider}")


async def enrich_campaign_async(
    conn: Any,
    cache_conn: Any,
    campaign: Campaign,
    settings: Settings,
    presets: dict[str, Preset],
    *,
    max_calls: int | None = None,
    limit: int = 100,
    offline: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    leads = db.list_leads_for_enrichment(conn, campaign.id, limit=limit)
    if not leads:
        return {"attempted": 0, "enriched": 0, "cache_hits": 0, "failed": 0, "notice": "No pending leads to enrich."}

    if offline or not settings.ai.provider_order:
        # Ensure rule-based fallback drafts exist so leads are immediately usable offline
        with db.transaction(conn):
            for lead in leads:
                db.save_draft(conn, lead["id"], outreach.fallback_draft(lead, campaign), edited=False, commit=False)
                conn.execute("UPDATE leads SET ai_status='needs_manual' WHERE id=?", (lead["id"],))
        return {
            "attempted": 0,
            "enriched": 0,
            "cache_hits": 0,
            "failed": 0,
            "needs_manual": len(leads),
            "notice": "Offline mode: rule-based drafts generated; use Chatbot Bridge to enrich manually.",
        }

    available: list[tuple[str, str]] = []
    skip_reasons: list[str] = []
    for name in settings.ai.provider_order:
        ok, reason = provider_available(name, settings)
        if ok:
            available.append((name, settings.ai.models.get(name, "")))
        else:
            skip_reasons.append(f"{name}: {reason}")

    if not available:
        with db.transaction(conn):
            for lead in leads:
                db.save_draft(conn, lead["id"], outreach.fallback_draft(lead, campaign), edited=False, commit=False)
                conn.execute("UPDATE leads SET ai_status='needs_manual' WHERE id=?", (lead["id"],))
        return {
            "attempted": 0,
            "enriched": 0,
            "cache_hits": 0,
            "failed": 0,
            "needs_manual": len(leads),
            "notice": "No AI provider configured (" + "; ".join(skip_reasons) + "). Generated offline drafts; use Chatbot Bridge.",
        }

    budget = int(max_calls if max_calls is not None else campaign.max_ai_calls)
    call_count = 0
    disabled: set[str] = set()
    sem = asyncio.Semaphore(max(1, settings.ai.concurrency))
    pace_lock = asyncio.Lock()
    last_call = [0.0]

    stats = {"attempted": 0, "enriched": 0, "cache_hits": 0, "failed": 0, "needs_manual": 0}
    client_kwargs: dict[str, Any] = {}
    if transport is not None:
        client_kwargs["transport"] = transport

    async def enrich_one(client: httpx.AsyncClient, lead: dict[str, Any]) -> dict[str, Any]:
        nonlocal call_count
        cs = db.contact_summary(conn, lead["id"])
        prompt = build_single_lead_prompt(lead, campaign, presets, cs)

        for prov, model in available:
            if prov in disabled:
                continue
            cache_key = "ai:" + hashlib.sha256(f"{prov}:{model}\n{prompt}".encode()).hexdigest()
            cached = db.ai_cache_get(cache_conn, cache_key)
            if cached:
                stats["cache_hits"] += 1
                item = EnrichmentItem.model_validate(cached["item"])
                return {"lead": lead, "provider": prov, "model": model, "item": item, "raw": cached["raw"], "status": "ok"}

            async with sem:
                if call_count >= budget:
                    return {"lead": lead, "status": "needs_manual", "error": "AI call budget reached"}
                async with pace_lock:
                    gap = settings.ai.min_seconds_between_calls - (time.monotonic() - last_call[0])
                    if gap > 0:
                        await asyncio.sleep(gap)
                    last_call[0] = time.monotonic()

                try:
                    call_count += 1
                    stats["attempted"] += 1
                    raw = await _call_provider(client, prov, model, prompt, settings)
                except AIProviderError as exc:
                    if exc.kind == "rate_limited":
                        await asyncio.sleep(exc.retry_after or 2.0)
                        try:
                            if call_count >= budget:
                                return {"lead": lead, "status": "needs_manual", "error": "Budget reached"}
                            call_count += 1
                            stats["attempted"] += 1
                            raw = await _call_provider(client, prov, model, prompt, settings)
                        except AIProviderError as exc2:
                            if exc2.kind in {"auth_error", "rate_limited"}:
                                disabled.add(prov)
                            continue
                    else:
                        if exc.kind == "auth_error":
                            disabled.add(prov)
                        continue
                except Exception as exc:
                    log.warning("Provider %s error for lead %s: %s", prov, lead["id"], exc)
                    continue

                # Parse JSON + 1 repair attempt if malformed
                try:
                    items, _ = parse_chatbot_output(raw)
                    if not items:
                        raise ValueError("No enrichment item returned")
                    item = items[0]
                except Exception as parse_err:
                    if call_count < budget:
                        try:
                            call_count += 1
                            stats["attempted"] += 1
                            repair = prompt + f"\n\nFix invalid JSON ({str(parse_err)[:200]}). Return ONLY valid JSON."
                            raw = await _call_provider(client, prov, model, repair, settings)
                            items, _ = parse_chatbot_output(raw)
                            item = items[0]
                        except Exception:
                            continue
                    else:
                        continue

                db.ai_cache_set(cache_conn, cache_key, {"item": item.model_dump(mode="json"), "raw": raw})
                return {"lead": lead, "provider": prov, "model": model, "item": item, "raw": raw, "status": "ok"}

        return {"lead": lead, "status": "needs_manual", "error": "Providers unavailable or failed"}

    async with httpx.AsyncClient(**client_kwargs) as client:
        outcomes = await asyncio.gather(*(enrich_one(client, lead) for lead in leads))

    with db.transaction(conn):
        for res in outcomes:
            lead = res["lead"]
            if res["status"] == "ok":
                item: EnrichmentItem = res["item"]
                total, breakdown = score.compute_total_score(
                    int(lead["base_score"]),
                    lead["score_breakdown"],
                    item.fit_verdict,
                    len(item.pain_angles),
                )
                draft = item.outreach_draft.strip() or outreach.fallback_draft(lead, campaign)
                db.save_enrichment(
                    conn,
                    lead["id"],
                    provider=res["provider"],
                    model=res["model"],
                    fit_verdict=item.fit_verdict.value,
                    summary=item.summary,
                    pain_angles=item.pain_angles,
                    email_hook=item.email_hook,
                    call_opener=item.call_opener,
                    raw_json=res["raw"],
                    ai_status="ok",
                    total_score=total,
                    breakdown=breakdown,
                    draft_text=draft,
                    commit=False,
                )
                stats["enriched"] += 1
            else:
                stats["needs_manual"] += 1
                stats["failed"] += 1
                db.save_draft(conn, lead["id"], outreach.fallback_draft(lead, campaign), edited=False, commit=False)
                conn.execute("UPDATE leads SET ai_status='needs_manual' WHERE id=?", (lead["id"],))

    notice = ""
    if disabled:
        notice = f"Providers disabled mid-run ({', '.join(sorted(disabled))}); remaining leads queued for Chatbot Bridge."
    return {**stats, "notice": notice}
