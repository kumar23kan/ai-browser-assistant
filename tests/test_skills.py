import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "companion"))

import skills
import storage


@pytest.fixture
def conn(tmp_path):
    return storage.connect(str(tmp_path / "t.sqlite3"))


def fields(**over):
    base = {"purpose": "p", "trigger_text": "summarize invoice", "goal_template": "Summarize this invoice",
            "needs_page": True, "needs_file": False, "expected_action_type": "answer", "checks": ""}
    base.update(over)
    return skills.clean_fields(base)


def test_clean_fields_rejects_bad_action_type_and_empty_goal():
    with pytest.raises(ValueError):
        skills.clean_fields({"goal_template": "x", "expected_action_type": "delete_everything"})
    with pytest.raises(ValueError):
        skills.clean_fields({"goal_template": "  "})
    with pytest.raises(ValueError):
        skills.clean_fields({"goal_template": "x" * 2000})


def test_draft_from_run_captures_shape_not_content():
    name, f = skills.draft_from_run({"goal": "summarize this page", "page_url": "http://a", "file_ref": None,
                                     "action_type": "answer"})
    assert f["needs_page"] and not f["needs_file"] and f["expected_action_type"] == "answer"
    assert f["goal_template"] == "summarize this page"


def test_draft_is_not_replayable_until_approved(conn):
    _, vid = storage.create_skill_draft(conn, "s", fields())
    assert storage.get_approved_version(conn, vid) is None
    assert storage.approve_version(conn, vid)
    assert storage.get_approved_version(conn, vid)["status"] == "approved"


def test_approved_version_is_immutable_and_edits_make_new_draft(conn):
    sid, v1 = storage.create_skill_draft(conn, "s", fields())
    storage.approve_version(conn, v1)
    assert not storage.update_draft(conn, v1, fields(goal_template="changed"))
    assert storage.get_version(conn, v1)["goal_template"] == "Summarize this invoice"

    v2 = storage.new_draft(conn, sid)
    assert v2 and storage.get_version(conn, v2)["version"] == 2
    assert storage.new_draft(conn, sid) is None  # only one open draft at a time
    # active version stays v1 until v2 is approved
    assert storage.list_skills(conn)[0]["active"]["id"] == v1
    storage.update_draft(conn, v2, fields(goal_template="Summarize invoice totals"))
    storage.approve_version(conn, v2)
    assert storage.get_version(conn, v1)["status"] == "superseded"
    assert storage.get_approved_version(conn, v1) is None
    assert storage.list_skills(conn)[0]["active"]["id"] == v2


def test_discard_only_version_removes_skill(conn):
    sid, vid = storage.create_skill_draft(conn, "s", fields())
    assert storage.discard_draft(conn, vid)
    assert storage.list_skills(conn) == []


def test_discard_second_draft_keeps_skill(conn):
    sid, v1 = storage.create_skill_draft(conn, "s", fields())
    storage.approve_version(conn, v1)
    v2 = storage.new_draft(conn, sid)
    assert storage.discard_draft(conn, v2)
    assert storage.list_skills(conn)[0]["active"]["id"] == v1


def test_export_and_delete(conn):
    sid, v1 = storage.create_skill_draft(conn, "s", fields())
    storage.approve_version(conn, v1)
    ex = storage.export_skill(conn, sid)
    assert ex["name"] == "s" and ex["versions"][0]["status"] == "approved"
    assert storage.delete_skill(conn, sid)
    assert storage.export_skill(conn, sid) is None


def test_replay_input_and_action_checks():
    v = {"needs_page": True, "needs_file": True, "expected_action_type": "answer"}
    assert "page" in skills.check_replay_inputs(v, "", True)
    assert "file" in skills.check_replay_inputs(v, "text", False)
    assert skills.check_replay_inputs(v, "text", True) is None
    assert skills.check_expected_action(v, "draft_fill")
    assert skills.check_expected_action(v, "answer") is None


def test_suggest_ranks_by_keyword_overlap():
    vs = [{"id": 1, "name": "Summarize invoice", "purpose": "", "trigger_text": "summarize invoice totals"},
          {"id": 2, "name": "Reply to email", "purpose": "", "trigger_text": "draft polite reply"}]
    got = skills.suggest("please summarize this invoice", vs)
    assert [v["id"] for v in got] == [1]
    assert skills.suggest("weather today", vs) == []


def test_run_records_skill_ref(conn):
    storage.record_proposal(conn, "r1", "g", "m", None, "answer", {"a": 1}, skill_ref="3:1")
    assert storage.get_run(conn, "r1")["skill_ref"] == "3:1"


def test_parse_import_flat_and_list():
    flat = {"name": "Summarize", "goal_template": "Summarize the page", "needs_page": True,
            "expected_action_type": "answer"}
    out = skills.parse_import([flat, {"name": "B", "goal_template": "x"}])
    assert [n for n, _ in out] == ["Summarize", "B"]
    assert out[0][1]["needs_page"] is True


def test_parse_import_exported_uses_newest_version_and_ignores_status():
    exported = {"name": "S", "versions": [
        {"version": 1, "status": "approved", "goal_template": "old"},
        {"version": 2, "status": "approved", "approved_at": "x", "goal_template": "new"}]}
    (name, f), = skills.parse_import(exported)
    assert f["goal_template"] == "new"
    assert "status" not in f and "approved_at" not in f


@pytest.mark.parametrize("bad", [
    [], "text", 5, [5], {"goal_template": "x"}, {"name": "n"},
    {"name": "n", "goal_template": "x", "expected_action_type": "delete_everything"},
    {"name": "n", "versions": []}, {"name": "n", "versions": ["x"]}, [{"name": "n", "goal_template": "x"}] * 21,
])
def test_parse_import_rejects_malformed(bad):
    with pytest.raises(ValueError):
        skills.parse_import(bad)


def test_imported_skill_is_draft_not_replayable(conn):
    (name, f), = skills.parse_import({"name": "n", "goal_template": "x", "status": "approved"})
    sid, vid = storage.create_skill_draft(conn, name, f)
    assert storage.get_approved_version(conn, vid) is None
