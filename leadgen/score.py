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

