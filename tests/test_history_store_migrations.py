import sqlite3

from hydra_history_store import HistoryStore


def test_existing_db_with_mismatched_schema_version_raises(tmp_path):
    """Opening a DB tagged with a mismatched schema_version fails loudly
    rather than silently corrupting data."""
    db = tmp_path / "h.sqlite"
    with sqlite3.connect(str(db)) as conn:
        conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO meta VALUES('schema_version', '0')")
        conn.commit()
    try:
        HistoryStore(str(db))
    except RuntimeError as e:
        assert "schema_version=0" in str(e)
        return
    raise AssertionError("expected RuntimeError")


def test_v1_db_upgrades_to_v2_without_error(tmp_path):
    """Existing v1 operator DBs upgrade additively to v2."""
    db = tmp_path / "v1.sqlite"
    with sqlite3.connect(str(db)) as conn:
        conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO meta VALUES('schema_version', '1')")
        conn.commit()
    store = HistoryStore(str(db))
    with sqlite3.connect(str(db)) as conn:
        ver = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    assert ver == "2"
    assert store.coverage("BTC/USD", 60).candle_count == 0
