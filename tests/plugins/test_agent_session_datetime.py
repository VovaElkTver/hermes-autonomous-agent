"""Red tests: LanceDB episode writes crash on datetime in metadata (Z9b-adjacent fix).

Root cause: hierarchical_memory passes raw ``datetime`` objects in metadata dict
(start_time/end_time); memory_store.store() json.dumps's them without default=str
→ TypeError('Object of type datetime is not JSON serializable') → episode row
silently dropped (asyncio 'Task exception was never retrieved').
"""
import json
from datetime import datetime, timezone

import pytest


@pytest.fixture
def store(tmp_path, monkeypatch):
    pytest.importorskip("lancedb")
    import plugins.agent_session.memory_store as ms

    try:
        s = ms.LanceDBMemoryStore(db_path=tmp_path / "lance")
    except TypeError:
        s = ms.LanceDBMemoryStore()
    return s


def _vec():
    import numpy as np
    return np.zeros(8, dtype=np.float32)  # EMBED_DIM patched below if differs


def test_metadata_with_datetime_serializes(store):
    """The exact live failure: datetime objects inside metadata must survive."""
    meta = {
        "size": 3,
        "start_time": datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc),
        "end_time": datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc),
    }
    row_meta = json.dumps(meta, ensure_ascii=False, default=str) if False else None
    # call the real path with a fake vector of the right dim
    import numpy as np
    from plugins.agent_session import memory_store as ms
    vec = np.zeros(ms.EMBED_DIM, dtype=np.float32)
    store.store(
        id="ep-test-1", head_uid="h1", n=3, layer="window", text="t",
        vector=vec, message_uids=["m1"], session_id="s1",
        metadata={"size": 3,
                  "start_time": datetime.now(timezone.utc),
                  "end_time": datetime.now(timezone.utc)},
    )


def test_datetime_stored_as_iso_string(store):
    """Row lands in the table and start_time is an ISO string, not a datetime repr."""
    import numpy as np
    from plugins.agent_session import memory_store as ms
    now = datetime(2026, 12, 21, 15, 30, tzinfo=timezone.utc)
    store.store(
        id="ep-test-2", head_uid="h2", n=1, layer="window", text="t2",
        vector=np.zeros(ms.EMBED_DIM, dtype=np.float32),
        message_uids=["m2"], session_id="s1",
        metadata={"size": 1, "start_time": now, "end_time": now},
    )
    rows = store.table.search().limit(10).to_list() if hasattr(store.table, "search") else store.table.to_arrow().to_pylist()
    found = [r for r in rows if r.get("id") == "ep-test-2"]
    assert found, "episode row missing after store() — the live bug"
    meta = json.loads(found[0]["metadata"])
    assert isinstance(meta["start_time"], str)
    # ISO-формат, парсится datetime.fromisoformat (T-разделитель на месте)
    from datetime import datetime as _dt
    parsed = _dt.fromisoformat(meta["start_time"])
    assert parsed.year == 2026 and parsed.tzinfo is not None
