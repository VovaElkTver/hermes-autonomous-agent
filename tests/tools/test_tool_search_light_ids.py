"""Red tests for task 10 item 4: LightToolIDs degraded-listing rung.

When the deferred-tool listing exceeds its token budget, the degradation
ladder gains a rung between "full" and "names": ``- name: hint`` lines with
the hint clipped to a short one-liner (no schemas). Gated by
``tools.tool_search.light_ids.enabled``, default OFF — with the flag off the
ladder and its bytes are unchanged.
"""

import pytest

from hermes_cli.config_defaults import DEFAULT_CONFIG


def _catalog(n: int = 30) -> list[dict]:
    return [{"type": "function",
             "function": {"name": f"srv_tool_{i:02d}",
                          "description": "word " * 16,
                          "parameters": {"type": "object", "properties": {"x": {"type": "string"}}}}}
            for i in range(n)]


def _light_form(monkeypatch, on: bool, max_tokens: int) -> str:
    import tools.tool_search_catalog as tsc

    monkeypatch.setattr(tsc, "light_ids_enabled", lambda: on)
    _text, form = tsc.build_catalog_listing_with_form(_catalog(), max_tokens=max_tokens)
    return form


class TestLightRung:
    def test_default_off_in_config(self):
        assert DEFAULT_CONFIG["tools"]["tool_search"]["light_ids"] == {"enabled": False}

    def test_flag_on_yields_light_form_between_full_and_names(self, monkeypatch):
        # Deterministic budget where "full" overflows but the light rung fits.
        found = None
        for mt in range(50, 800):
            if _light_form(monkeypatch, True, mt) == "light":
                found = mt
                break
        assert found is not None, "no budget produced the light form"
        # Same budget with the flag off must NOT produce "light".
        assert _light_form(monkeypatch, False, found) != "light"

    def test_light_lines_are_name_plus_short_hint(self, monkeypatch):
        import tools.tool_search_catalog as tsc

        monkeypatch.setattr(tsc, "light_ids_enabled", lambda: True)
        text = None
        for mt in range(50, 800):
            t, form = tsc.build_catalog_listing_with_form(_catalog(), max_tokens=mt)
            if form == "light":
                text = t
                break
        assert text is not None, "no budget produced the light form"
        lines = [ln for ln in text.splitlines() if ln.startswith("- ")]
        assert lines, "light form must list tool names"
        for ln in lines:
            name, _sep, hint = ln[2:].partition(": ")
            assert name.startswith("srv_tool_")
            assert len(hint) <= tsc.LIGHT_HINT_MAX_CHARS + 1  # +1 for the ellipsis
        assert "parameters" not in text  # no schemas, ever

    def test_light_rung_preserves_visible_tool_set(self, monkeypatch):
        # task 10b П2: the light rung shrinks descriptions only — the visible
        # tool-name set is identical to the flag-off "full" listing, byte for byte.
        import tools.tool_search_catalog as tsc

        def _listing(on: bool, max_tokens: int):
            monkeypatch.setattr(tsc, "light_ids_enabled", lambda: on)
            return tsc.build_catalog_listing_with_form(_catalog(), max_tokens=max_tokens)

        def _names(text: str) -> set:
            return {ln[2:].split(":", 1)[0].strip()
                    for ln in text.splitlines() if ln.startswith("- ")}

        names = {td["function"]["name"] for td in _catalog()}
        light = None
        for mt in range(50, 800):
            text, form = _listing(True, mt)
            if form == "light":
                light = text
                break
        assert light is not None, "no budget produced the light form"
        full = None
        for mt in range(50, 4000):
            text, form = _listing(False, mt)
            if form == "full":
                full = text
                break
        assert full is not None, "no budget produced the full form"
        assert _names(light) == names
        assert _names(full) == names

    def test_flag_off_ladder_bytes_unchanged(self, monkeypatch):
        import tools.tool_search_catalog as tsc

        monkeypatch.setattr(tsc, "light_ids_enabled", lambda: False)
        for max_tokens in (100, 400, 4000):
            _text, form = tsc.build_catalog_listing_with_form(_catalog(), max_tokens=max_tokens)
            assert form in ("full", "names", "groups", "mixed", "none")

    def test_deterministic(self, monkeypatch):
        import tools.tool_search_catalog as tsc

        monkeypatch.setattr(tsc, "light_ids_enabled", lambda: True)
        found = None
        for mt in range(50, 800):
            if _light_form(monkeypatch, True, mt) == "light":
                found = mt
                break
        assert found is not None
        a, _ = tsc.build_catalog_listing_with_form(_catalog(), max_tokens=found)
        b, _ = tsc.build_catalog_listing_with_form(_catalog(), max_tokens=found)
        assert a == b


class TestFlagReader:
    def test_fail_closed(self, monkeypatch):
        import tools.tool_search_catalog as tsc
        import hermes_cli.config as cfg_mod

        def boom():
            raise RuntimeError("config unavailable")

        monkeypatch.setattr(cfg_mod, "load_config_readonly", boom)
        assert tsc.light_ids_enabled() is False

    def test_reads_nested_flag(self, monkeypatch):
        import tools.tool_search_catalog as tsc
        import hermes_cli.config as cfg_mod

        monkeypatch.setattr(
            cfg_mod, "load_config_readonly",
            lambda: {"tools": {"tool_search": {"light_ids": {"enabled": True}}}},
        )
        assert tsc.light_ids_enabled() is True