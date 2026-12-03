from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from typing import Any, Iterable

from .models import Campaign, Settings, SiteSignals

CLAIM_RE = re.compile(
    r"(\d+\s*%|\b\d+\b\s*(clients|customers|leads|hours|days|weeks|years|businesses)|"
    r"we helped|our clients|guarantee|award[- ]winning|trusted by|case study|testimonial|"
    r"\bsave[sd]?\b|\bincrease[sd]?\b|\bdouble|\btriple|revenue|\broi\b|\bproven\b|results)",
    re.IGNORECASE,
)


def footer(campaign: Campaign) -> str:
    s = campaign.sender
    lines = ["", "--", s.name, s.business, s.postal_address, s.email, s.opt_out_line]
    return "\n".join(line for line in lines if line).strip("\n")


def with_footer(text: str, campaign: Campaign) -> str:
    body = (text or "").strip()
    block = footer(campaign)
    if not block:
        return body
    if block.strip() in body:
        return body
    return (body + "\n\n" + block).strip()


def banned_phrases_warnings(text: str, settings: Settings) -> list[str]:
    low = (text or "").lower()
    return [
        f"Banned phrase: '{p}'"
        for p in settings.outreach.banned_phrases
        if str(p).strip() and str(p).strip().lower() in low
    ]


def extract_claims(text: str) -> list[str]:
    sentences = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text or "") if p.strip()]
    claims: list[str] = []
    for s in sentences:
        if len(s) >= 8 and CLAIM_RE.search(s) and s not in claims:
            claims.append(s)
    return claims


def apply_verified_claims(body: str, claims: Iterable[str], verified: Iterable[str]) -> tuple[str, list[str]]:
    vset = {str(v).strip() for v in verified}
    removed = [c for c in claims if c.strip() not in vset]
    cleaned = body
    for c in removed:
        cleaned = cleaned.replace(c, "")
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, removed


def prepare_for_approval(
    campaign: Campaign,
    draft_body: str,
    settings: Settings,
    verified_claims: Iterable[str] = (),
    *,
    require_postal_address: bool = True,
) -> dict[str, Any]:
    if require_postal_address and not (campaign.sender.postal_address or "").strip():
        raise ValueError("Add sender.postal_address in campaign config before approving email outreach.")
    claims = extract_claims(draft_body)
    body, removed = apply_verified_claims(draft_body, claims, verified_claims)
    if not body.strip():
        raise ValueError("Draft has no body text remaining after stripping unverified claims.")
    final_text = with_footer(body, campaign)
    banned = banned_phrases_warnings(final_text, settings)
    if banned:
        raise ValueError("Banned phrases present: " + "; ".join(banned))
    return {
        "final_text": final_text,
        "final_hash": hashlib.sha256(final_text.encode("utf-8")).hexdigest(),
        "removed_claims": removed,
    }


def fallback_draft(lead: dict[str, Any], campaign: Campaign, signals: dict[str, Any] | None = None) -> str:
    """Deterministic usable draft grounded in actual extracted signals (no API required)."""
    sig = SiteSignals(**(signals or lead.get("signals") or {}))
    name = lead.get("name", "there")
    site = lead.get("website", "")
    clues: list[str] = []
    if sig.cms:
        clues.append(f"running on {', '.join(sig.cms)}")
    if sig.has_client_portal:
        clues.append("using a client portal")
    if sig.pdf_count:
        clues.append(f"{sig.pdf_count} downloadable PDF(s)")
    if sig.has_careers_page:
        clues.append("actively hiring")

    obs = f"I was looking at {site}" + (f" (noticed {', '.join(clues[:2])})" if clues else "") + "." if site else ""
    offer = campaign.offer or f"workflow automation for {campaign.niche} teams"
    return (
        f"Hi {name} team,\n\n"
        f"{obs}\n\n"
        f"I build {offer.lower()} and thought this might save your team manual back-office work.\n\n"
        "If it's relevant, happy to send over a quick breakdown — worth a brief look?"
    ).strip()


def export_leads_json(rows: list[dict[str, Any]], campaign: Campaign | None = None) -> str:
    """Complete structured JSON dump of leads, signals, site copy, enrichments, and notes for AI tools."""
    payload: list[dict[str, Any]] = []
    for r in rows:
        payload.append(
            {
                "lead_id": r["id"],
                "name": r["name"],
                "website": r.get("website") or "",
                "domain": r.get("domain") or "",
                "address": r.get("address") or "",
                "source": r.get("source") or "",
                "stage": r.get("stage") or "",
                "flagged": bool(r.get("flagged")),
                "tags": r.get("tags") or [],
                "notes": r.get("notes") or "",
                "scores": {
                    "total": r.get("total_score", 0),
                    "base": r.get("base_score", 0),
                    "breakdown": r.get("score_breakdown") or {},
                },
                "contacts": {
                    "emails": [x for x in (r.get("emails_csv") or "").split("; ") if x],
                    "phones": [x for x in (r.get("phones_csv") or r.get("phone_e164") or "").split("; ") if x],
                    "forms": [x for x in (r.get("forms_csv") or "").split("; ") if x],
                    "socials": [x for x in (r.get("socials_csv") or "").split("; ") if x],
                },
                "crawl_status": r.get("crawl_status") or "",
                "site_signals": r.get("signals") or {},
                "site_copy": r.get("distilled_text") or "",
                "ai_enrichment": {
                    "provider": r.get("ai_provider") or "",
                    "fit_verdict": r.get("fit_verdict") or "",
                    "summary": r.get("summary") or "",
                    "pain_angles": r.get("pain_angles") or [],
                    "email_hook": r.get("email_hook") or "",
                    "call_opener": r.get("call_opener") or "",
                },
                "draft": r.get("final_text") or r.get("draft_text") or "",
            }
        )
    wrapper: Any = payload
    if campaign is not None:
        wrapper = {
            "campaign_id": campaign.id,
            "niche": campaign.niche,
            "region": campaign.region,
            "offer": campaign.offer,
            "target_signals": campaign.target_signals,
            "lead_count": len(payload),
            "leads": payload,
        }
    return json.dumps(wrapper, ensure_ascii=False, indent=2)


def export_leads_markdown(rows: list[dict[str, Any]], campaign: Campaign | None = None) -> str:
    """Clean Markdown dossier ready to upload or paste into ChatGPT, Claude, Gemini, or NotebookLM."""
    lines: list[str] = []
    if campaign is not None:
        lines.extend(
            [
                f"# Lead Export — {campaign.id}",
                f"- **Niche:** {campaign.niche}",
                f"- **Region:** {campaign.region}",
                f"- **Offer:** {campaign.offer}",
                f"- **Target Signals:** {', '.join(campaign.target_signals)}",
                f"- **Total Exported:** {len(rows)}",
                "",
                "---",
                "",
            ]
        )

    for idx, r in enumerate(rows, start=1):
        sig = r.get("signals") or {}
        emails = r.get("emails_csv") or "none"
        phones = r.get("phones_csv") or r.get("phone_e164") or "none"
        forms = r.get("forms_csv") or "none"
        lines.append(f"## {idx}. {r['name']} (lead_id: {r['id']} | score: {r.get('total_score', 0)}/100 | stage: {r.get('stage', '')})")
        lines.append(f"- **Website:** {r.get('website') or 'none'} | **Address:** {r.get('address') or 'none'}")
        lines.append(f"- **Contacts:** Email: {emails} | Phone: {phones} | Form: {forms}")
        if sig:
            lines.append(
                f"- **Site Signals ({r.get('crawl_status', '')}):** CMS={', '.join(sig.get('cms') or []) or 'none'} | "
                f"Tools={', '.join(sig.get('tools') or []) or 'none'} | Portal={sig.get('has_client_portal', False)} | "
                f"Careers={sig.get('has_careers_page', False)} | PDFs={sig.get('pdf_count', 0)} | "
                f"Keyword Hits={', '.join(sig.get('keyword_hits') or []) or 'none'}"
            )
        if r.get("distilled_text"):
            lines.append(f"- **Extracted Site Copy:**\n> {str(r['distilled_text']).replace(chr(10), ' ')}")
        if r.get("summary") or r.get("fit_verdict"):
            lines.append(f"- **AI Fit ({r.get('fit_verdict') or 'unknown'}):** {r.get('summary') or ''}")
        if r.get("pain_angles"):
            lines.append(f"- **Pain Angles:** {'; '.join(r['pain_angles'])}")
        if r.get("email_hook"):
            lines.append(f"- **Email Hook:** {r['email_hook']}")
        if r.get("call_opener"):
            lines.append(f"- **Call Opener:** {r['call_opener']}")
        if r.get("notes") or r.get("tags"):
            lines.append(f"- **Notes / Tags:** {', '.join(r.get('tags') or [])} — {r.get('notes') or ''}")
        lines.append("")
    return "\n".join(lines)


def export_leads_csv(rows: list[dict[str, Any]], channel: str = "all") -> str:
    buf = io.StringIO()
    if channel == "email":
        fields = ["id", "name", "email", "domain", "total_score", "fit_verdict", "email_hook", "final_or_draft", "stage", "notes"]
    elif channel == "phone":
        fields = ["id", "name", "phone", "address", "website", "total_score", "fit_verdict", "call_opener", "summary", "stage", "notes"]
    elif channel == "form":
        fields = ["id", "name", "form_url", "website", "total_score", "fit_verdict", "final_or_draft", "stage", "notes"]
    else:
        fields = [
            "id", "name", "domain", "website", "address", "source", "stage", "flagged", "tags", "notes",
            "crawl_status", "base_score", "total_score",
            "emails", "phones", "forms", "socials",
            "cms", "tools", "has_client_portal", "has_careers_page", "pdf_count", "keyword_hits", "site_copy",
            "ai_provider", "fit_verdict", "summary", "pain_angles", "email_hook", "call_opener", "final_or_draft",
        ]

    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        emails = r.get("emails_csv") or ""
        phones = r.get("phones_csv") or r.get("phone_e164") or ""
        forms = r.get("forms_csv") or ""
        socials = r.get("socials_csv") or ""
        draft = r.get("final_text") or r.get("draft_text") or ""
        sig = r.get("signals") or {}

        if channel == "email" and not emails:
            continue
        if channel == "phone" and not phones:
            continue
        if channel == "form" and not forms:
            continue

        writer.writerow(
            {
                "id": r["id"],
                "name": r["name"],
                "domain": r.get("domain", ""),
                "website": r.get("website", ""),
                "address": r.get("address", ""),
                "source": r.get("source", ""),
                "stage": r.get("stage", ""),
                "flagged": bool(r.get("flagged")),
                "tags": "; ".join(r.get("tags") or []),
                "notes": r.get("notes") or "",
                "crawl_status": r.get("crawl_status", ""),
                "base_score": r.get("base_score", 0),
                "total_score": r.get("total_score", 0),
                "email": emails.split("; ")[0] if emails else "",
                "emails": emails,
                "phone": phones.split("; ")[0] if phones else "",
                "phones": phones,
                "form_url": forms.split("; ")[0] if forms else "",
                "forms": forms,
                "socials": socials,
                "cms": "; ".join(sig.get("cms") or []),
                "tools": "; ".join(sig.get("tools") or []),
                "has_client_portal": sig.get("has_client_portal", False),
                "has_careers_page": sig.get("has_careers_page", False),
                "pdf_count": sig.get("pdf_count", 0),
                "keyword_hits": "; ".join(sig.get("keyword_hits") or []),
                "site_copy": r.get("distilled_text") or "",
                "ai_provider": r.get("ai_provider") or "",
                "fit_verdict": r.get("fit_verdict") or "",
                "summary": r.get("summary") or "",
                "pain_angles": "; ".join(r.get("pain_angles") or []),
                "email_hook": r.get("email_hook") or "",
                "call_opener": r.get("call_opener") or "",
                "final_or_draft": draft,
            }
        )
    return buf.getvalue()
