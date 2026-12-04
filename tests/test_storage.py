import storage


def test_record_and_read_back_a_proposal(tmp_path):
    conn = storage.connect(tmp_path / "test.sqlite3")
    storage.record_proposal(
        conn, "run-1", goal="summarize", model="qwen2.5:3b",
        page_url="https://example.com", action_type="answer",
        proposal={"text": "ok", "reasoning": "", "field_hint": None},
    )
    runs = storage.recent_runs(conn)
    assert len(runs) == 1
    assert runs[0]["id"] == "run-1"
    assert runs[0]["status"] == "proposed"


def test_update_status_transitions_a_known_run(tmp_path):
    conn = storage.connect(tmp_path / "test.sqlite3")
    storage.record_proposal(conn, "run-1", "goal", "model", None, "answer", {})
    ok = storage.update_status(conn, "run-1", "executed", detail="copied to clipboard")
    assert ok is True
    runs = storage.recent_runs(conn)
    assert runs[0]["status"] == "executed"
    assert runs[0]["detail"] == "copied to clipboard"


def test_update_status_returns_false_for_unknown_run_id(tmp_path):
    """Guards against a stale/forged id silently no-op-ing instead of
    surfacing a 404 in app.py's /log handler."""
    conn = storage.connect(tmp_path / "test.sqlite3")
    ok = storage.update_status(conn, "does-not-exist", "executed")
    assert ok is False


def test_recent_runs_orders_newest_first(tmp_path):
    """Inserts with explicit, distinct timestamps (bypassing the wall
    clock) so this doesn't depend on real time passing between calls."""
    conn = storage.connect(tmp_path / "test.sqlite3")
    conn.execute(
        "INSERT INTO runs (id, created_at, updated_at, goal, model, page_url, action_type, proposal_json, status, detail) "
        "VALUES ('run-1', '2026-01-01T00:00:00', '2026-01-01T00:00:00', 'first', 'm', NULL, 'answer', '{}', 'proposed', NULL)"
    )
    conn.execute(
        "INSERT INTO runs (id, created_at, updated_at, goal, model, page_url, action_type, proposal_json, status, detail) "
        "VALUES ('run-2', '2026-01-02T00:00:00', '2026-01-02T00:00:00', 'second', 'm', NULL, 'answer', '{}', 'proposed', NULL)"
    )
    conn.commit()
    runs = storage.recent_runs(conn)
    assert [r["id"] for r in runs] == ["run-2", "run-1"]
