"""Bundles activated on 'go' 25.12 (Вл): reflect-wake / agent-periodic-bounds /
target-accept / planning-sync (+ precondition) / heartbeat-dedup, plus the
zero-vector semantics of planning_store (Вл 25.12: endpoint down => ZERO vector,
never hash garbage; backfill recomputes when the provider returns)."""

import sqlite3
from pathlib import Path

import numpy as np
import pytest

from hermes_cli import feature_bundles


# ---- bundle registry ----------------------------------------------------------

def test_new_bundles_registered():
    names = set(feature_bundles.bundle_names())
    assert {"reflect-wake", "agent-periodic-bounds", "target-accept",
            "planning-sync", "heartbeat-dedup"} <= names


def test_planning_sync_precondition_blocks_flip_without_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text("model:\n  provider: nous\n", encoding="utf-8")

    def dead_endpoint(_texts):
        raise ConnectionError("endpoint down")

    from gateway import dialogue_watcher
    monkeypatch.setattr(dialogue_watcher, "_embed", dead_endpoint)
    with pytest.raises(RuntimeError, match="precondition failed"):
        feature_bundles.apply_bundle("planning-sync", True)

    import hermes_yaml as yaml
    raw = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    assert not (raw or {}).get("planning", {}).get("enabled"), \
        "a blocked flip must not write half a bundle"


def test_planning_sync_flips_when_provider_alive(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text("model:\n  provider: nous\n", encoding="utf-8")
    vec = [0.1] * 2048

    def ok_endpoint(texts):
        return [vec for _ in texts]

    from gateway import dialogue_watcher
    monkeypatch.setattr(dialogue_watcher, "_embed", ok_endpoint)
    feature_bundles.apply_bundle("planning-sync", True)

    import hermes_yaml as yaml
    raw = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    assert raw["planning"]["enabled"] is True
    assert raw["planning"]["auto_sync"] is True


def test_off_never_needs_the_provider(tmp_path, monkeypatch):
    """Deactivation must work even with the endpoint down."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text(
        "planning:\n  enabled: true\n  auto_sync: true\n", encoding="utf-8")

    from gateway import dialogue_watcher
    monkeypatch.setattr(feature_bundles, "PRECONDITIONS",
                        {"planning-sync": lambda: "provider down"})
    feature_bundles.apply_bundle("planning-sync", False)

    import hermes_yaml as yaml
    raw = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    assert raw["planning"]["enabled"] is False


# ---- zero-vector semantics (Вл 25.12) ------------------------------------------

@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    planning_store._EMBED_CACHE.clear()
    yield PlanningStore(Path(tmp_path) / "planning_lancedb")
    planning_store._EMBED_CACHE.clear()


from gateway import planning_store
from gateway.planning_store import EMBED_DIM, PlanningStore, ZERO_EMBEDDING


def _down(monkeypatch):
    from gateway import dialogue_watcher

    def dead(_texts):
        raise ConnectionError("down")
    monkeypatch.setattr(dialogue_watcher, "_embed", dead)


def _alive(monkeypatch, seed: int = 42):
    from gateway import dialogue_watcher
    rng = np.random.default_rng(seed)

    def live(texts):
        return [rng.standard_normal(2048).tolist() for _ in texts]
    monkeypatch.setattr(dialogue_watcher, "_embed", live)


def test_offline_add_writes_zero_vector_and_search_stays_clean(store, monkeypatch):
    _down(monkeypatch)
    store.add_artifact("run-1", "art-1", "contract", "контракт задачи А")
    assert store.count_zero_vectors() == 1

    # zero rows are excluded by any threshold>0 search — even for a real query vector
    _alive(monkeypatch)
    hits = store.search_similar("задача Б", threshold=0.7)
    assert all(h["_cosine_similarity"] > 0.0 for h in hits) or hits == []
    # ...and specifically do NOT match with spurious hash similarity
    qvec = np.asarray(planning_store.get_embedding("задача Б"), dtype=np.float32)
    assert not np.allclose(qvec, np.zeros(2048))


def test_backfill_recomputes_zero_rows_when_provider_returns(store, monkeypatch):
    _down(monkeypatch)
    store.add_artifact("run-2", "art-x", "step_output", "текст раз")
    store.add_artifact("run-2", "art-y", "step_output", "текст два")
    assert store.count_zero_vectors() == 2

    _alive(monkeypatch)
    fixed = store.backfill_zero_vectors()
    assert fixed == 2
    assert store.count_zero_vectors() == 0

    # idempotent second pass + results now reachable by meaning-ish query
    assert store.backfill_zero_vectors() == 0
    hits = store.search_similar("текст раз", threshold=0.05, limit=5)
    assert any(h["id"].endswith("art-x") for h in hits)


def test_get_embedding_dim_contract(store, monkeypatch):
    _down(monkeypatch)
    v = planning_store.get_embedding("что угодно")
    assert len(v) == EMBED_DIM and not any(v)          # zeros, honest marker
    _alive(monkeypatch)
    v2 = planning_store.embed_or_none("что угодно")     # cache untouched by offline marker
    assert v2 is not None and len(v2) == EMBED_DIM and any(v2)


# ---- heartbeat dedup config resolver --------------------------------------------

def test_heartbeat_dedup_resolves_from_config(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text(
        "heartbeat_dedup:\n  enabled: true\n", encoding="utf-8")
    from controller import followups
    # reset override/cache seams via module globals (public API keeps compat)
    monkeypatch.setattr(followups, "_heartbeat_dedup_override", None)
    monkeypatch.setattr(followups, "_heartbeat_dedup_cache", None)
    assert followups.is_heartbeat_dedup_enabled() is True


def test_heartbeat_dedup_default_off_with_fresh_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text("model:\n  provider: nous\n", encoding="utf-8")
    from controller import followups
    monkeypatch.setattr(followups, "_heartbeat_dedup_override", None)
    monkeypatch.setattr(followups, "_heartbeat_dedup_cache", None)
    assert followups.is_heartbeat_dedup_enabled() is False
