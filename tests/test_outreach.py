from __future__ import annotations

import pytest

from leadgen import outreach


def test_claims_stripping_banned_phrases_and_footer(campaign, settings):
    body = "We helped 20 clients double revenue. I noticed your client portal."
    with pytest.raises(ValueError, match="Banned"):
        outreach.prepare_for_approval(campaign, body, settings, outreach.extract_claims(body))

    clean_body = "We saved 10 hours a week. I noticed your client portal."
    res = outreach.prepare_for_approval(campaign, clean_body, settings, [])
    assert "10 hours" not in res["final_text"]
    assert "I noticed your client portal." in res["final_text"]
    assert "123 Main St, Chicago" in res["final_text"]
    assert len(res["final_hash"]) == 64
