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


def test_record_proposal_stores_file_ref_when_given(tmp_path):
    conn = storage.connect(tmp_path / "test.sqlite3")
    storage.record_proposal(conn, "run-1", "goal", "model", None, "answer", {}, file_ref="3:notes.txt")
    runs = storage.recent_runs(conn)
    assert runs[0]["file_ref"] == "3:notes.txt"


def test_add_and_list_active_file_grants(tmp_path):
    conn = storage.connect(tmp_path / "test.sqlite3")
    gid = storage.add_file_grant(conn, "/home/user/Documents/grants")
    grants = storage.active_grants(conn)
    assert len(grants) == 1
    assert grants[0]["id"] == gid
    assert grants[0]["path"] == "/home/user/Documents/grants"
    assert grants[0]["revoked_at"] is None


def test_get_grant_returns_none_for_unknown_id(tmp_path):
    conn = storage.connect(tmp_path / "test.sqlite3")
    assert storage.get_grant(conn, 999) is None


def test_revoke_grant_removes_it_from_active_list(tmp_path):
    conn = storage.connect(tmp_path / "test.sqlite3")
    gid = storage.add_file_grant(conn, "/some/folder")
    assert storage.revoke_grant(conn, gid) is True
    assert storage.active_grants(conn) == []
    assert storage.get_grant(conn, gid) is None  # get_grant only returns active grants


def test_revoke_grant_returns_false_for_already_revoked_or_unknown(tmp_path):
    conn = storage.connect(tmp_path / "test.sqlite3")
    gid = storage.add_file_grant(conn, "/some/folder")
    storage.revoke_grant(conn, gid)
    assert storage.revoke_grant(conn, gid) is False  # already revoked
    assert storage.revoke_grant(conn, 999) is False  # never existed


def test_recent_activity_merges_runs_and_grant_events_newest_first(tmp_path):
    conn = storage.connect(tmp_path / "test.sqlite3")
    gid = storage.add_file_grant(conn, "/some/folder")
    storage.record_proposal(conn, "run-1", "goal", "model", None, "answer", {},
                            file_ref=f"{gid}:notes.txt")
    storage.revoke_grant(conn, gid)
    events = storage.recent_activity(conn)
    assert {e["kind"] for e in events} == {"run", "grant", "revoke"}
    assert [e["at"] for e in events] == sorted((e["at"] for e in events), reverse=True)
    run = next(e for e in events if e["kind"] == "run")
    assert run["file_ref"] == f"{gid}:notes.txt"
    assert next(e for e in events if e["kind"] == "revoke")["path"] == "/some/folder"
