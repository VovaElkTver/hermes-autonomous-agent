"""Д4 windowed inbound dedupe (fleet, 29.11) — the incident classes from the
nj snapshot must classify differently: zero-gap double writes are dropped,
redeliveries inside the window are dropped, and an id REUSED 9.9 days apart
with different content is a fresh ask, not a duplicate.
"""

import time

from gateway.inbound_dedupe import (
    DUPE_WINDOW_SECONDS, classify_existing, content_digest,
)

NOW = 1_790_000_000.0


def _row(content, ts):
    return {"timestamp": ts, "content": content}


def _digest(content):
    return content_digest(content)


def test_first_seen_persists():
    v = classify_existing(None, now=NOW, digest=_digest("hi"))
    assert v.action == "persist" and v.diag_kind is None


def test_zero_gap_double_write_skipped():
    v = classify_existing(_row("hi", NOW), now=NOW, digest=_digest("hi"))
    assert v.action == "skip_duplicate"


def test_redelivery_within_window_skipped():
    v = classify_existing(_row("hi", NOW - 2878), now=NOW, digest=_digest("hi"))
    assert v.action == "skip_duplicate"


def test_id_reused_with_different_content_persists():
    v = classify_existing(_row("image description", NOW - 9 * 86400),
                          now=NOW, digest=_digest("background process notice"))
    assert v.action == "persist_id_reuse" and v.diag_kind == "id-reuse"


def test_same_content_outside_window_is_late_dupe_but_persists():
    v = classify_existing(_row("hi", NOW - DUPE_WINDOW_SECONDS - 10),
                          now=NOW, digest=_digest("hi"))
    assert v.action == "persist_id_reuse" and v.diag_kind == "late-dupe"


def test_row_without_usable_timestamp_persists_with_diag():
    v = classify_existing({"timestamp": None, "content": "hi"}, now=NOW, digest=_digest("hi"))
    assert v.action == "persist_id_reuse" and v.diag_kind == "id-reuse"


def test_digest_is_content_addressed():
    assert content_digest("abc") == content_digest("abc")
    assert content_digest("abc") != content_digest("abd")
    assert content_digest(None) == content_digest("")


def test_window_covers_observed_redelivery_gap_and_stays_below_id_reuse():
    # Observed duplicate classes: <= 48 min redelivery; 9.9 days is NOT a duplicate window.
    assert 48 * 60 < DUPE_WINDOW_SECONDS < 9.9 * 86400
