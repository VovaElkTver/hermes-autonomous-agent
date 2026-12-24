"""Shadow-stage E2E for steering level A/B: REAL ``hermes -z`` processes against
the loopback chat fake, three identical tool failures in a row, then final text.

* flags OFF (default): no steering rows anywhere;
* flags ON (registry master + tag): the seed-migrated ``repeat-failure`` rule
  (steering_rules_registry) injects exactly ONE marked steer row after the third
  failing batch, wrapped in <system-reminder> with the marker as its first line.
"""

from __future__ import annotations

import sys

import pytest

from tests.e2e.core.providers._openai_helpers import (
    Home,
    bounded_turn,
    chat_messages,
    custom_chat_config,
)
from tests.fakes.providers.chat_variants import CText, CTools, FakeChatVariantServer

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="subprocess harness is Linux-gated")

TURN_BUDGET = 240.0


def _steer_rows(records: list[dict]) -> list[tuple[int, dict]]:
    """(request_index, user-row) pairs carrying harness-steer content."""
    out: list[tuple[int, dict]] = []
    for i, r in enumerate(records):
        body = r["body"]
        if not isinstance(body, dict):
            continue
        for m in chat_messages(body):
            if m.get("role") == "user" and "[hermes-steer" in str(m.get("content") or ""):
                out.append((i, m))
    return out


def _script() -> list:
    miss = [("read_file", {"path": "missing.txt"})]
    return [CTools(miss)] * 3 + [CText("DONE")]


def test_flags_off_no_steering_rows(tmp_path) -> None:
    h = Home(tmp_path)
    with FakeChatVariantServer(_script()) as srv:
        cfg = custom_chat_config(srv.base_url)
        cfg["agent"] = {"auto_recovery_cycles": 0}
        h.write(cfg, dotenv={"OPENAI_API_KEY": "sk-fake"})
        run = bounded_turn(h, "read missing.txt", TURN_BUDGET)
        records = srv.main_records()
    assert run.proc.returncode == 0, run.describe()
    assert run.stdout.strip() == "DONE"
    assert _steer_rows(records) == [], "flags OFF must never inject steering rows"


def test_repeat_failure_seed_rule_fires_with_tag(tmp_path) -> None:
    h = Home(tmp_path)
    with FakeChatVariantServer(_script()) as srv:
        cfg = custom_chat_config(srv.base_url)
        cfg["agent"] = {"auto_recovery_cycles": 0}
        cfg["context_steer"] = {"enabled": True}
        cfg["steer_repeat"] = {"enabled": True}
        cfg["steering_reminders_enabled"] = True
        cfg["steering"] = {"enabled": True, "rules": {}}
        h.write(cfg, dotenv={"OPENAI_API_KEY": "sk-fake"})
        run = bounded_turn(h, "read missing.txt", TURN_BUDGET)
        records = srv.main_records()

    assert run.proc.returncode == 0, run.describe()
    assert run.stdout.strip() == "DONE", run.describe()
    rows = _steer_rows(records)
    assert len(rows) == 1, f"expected exactly one steer row, got {len(rows)}: {[c[:80] for _, c in rows]}"
    idx, row = rows[0]
    content = str(row["content"])
    # Tag wrapper present AND marker stays the FIRST line inside it.
    assert content.startswith("<system-reminder>\n[hermes-steer level=trusted kind=repeat-failure]"), content[:140]
    assert content.endswith("</system-reminder>")
    # The row is visible to the model only from the 4th request on (after batch 3).
    assert idx >= 3, f"steer row appeared too early: request {idx}"
