from __future__ import annotations

from typing import Any

from .models import FitVerdict, SiteSignals


def _clamp(val: float, lo: int = 0, hi: int = 100) -> int:
    return int(round(max(lo, min(hi, val))))


def compute_base_score(
    lead: dict[str, Any],
    contact_info: dict[str, Any],
    signals: SiteSignals | dict[str, Any] | None,
) -> tuple[int, dict[str, int]]:
    """Stage A: 100% deterministic score usable with zero AI calls."""
    sig = signals if isinstance(signals, SiteSignals) else SiteSignals(**(signals or {}))

    # 1. Reachability (0-100)
    reach = 0
    if contact_info.get("has_email"):
        reach = 70 + (15 if contact_info.get("own_domain_email") else 0)
    elif contact_info.get("has_form"):
        reach = 55
    elif contact_info.get("has_phone"):
        reach = 40
    channels = sum(1 for k in ("has_email", "has_form", "has_phone") if contact_info.get(k))
    reach = _clamp(reach + max(0, channels - 1) * 10)

    # 2. Generalizable Site Signals & Ops Complexity (0-100)
    sig_pts = 20 if sig.pages_checked else 0
    sig_pts += min(len(sig.tools) * 8, 24)
    if sig.has_client_portal:
        sig_pts += 12
    if sig.has_careers_page:
        sig_pts += 14
    if sig.pdf_count > 0:
        sig_pts += min(sig.pdf_count * 5, 15)
    if sig.has_pricing_page:
        sig_pts += 8
    if sig.mobile_friendly:
        sig_pts += 7
    sig_pts = _clamp(sig_pts)

    # 3. Deterministic Target Keyword / Intent Match (0-100)
    hits = len(sig.keyword_hits)
    intent = _clamp(hits * 22) if hits else 0

    # 4. Data Completeness (0-100)
    comp = 25
    if lead.get("website"):
        comp += 25
    if lead.get("address"):
        comp += 20
    if contact_info.get("has_phone"):
        comp += 15
    if contact_info.get("has_email"):
        comp += 15
    comp = _clamp(comp)

