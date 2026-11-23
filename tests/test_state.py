import json

from politewatch.state import (
    FAIL_ALERT_AFTER,
    clear_refused,
    load_state,
    note_failure,
    note_refused,
    note_success,
    save_state,
)


def test_state_round_trips_and_leaves_no_temp_file(tmp_path):
    path = tmp_path / "nested" / "state.json"
    state = {"pages": {"A": {"text": "hi"}}, "hosts": {}}
    save_state(path, state)
    assert json.loads(path.read_text(encoding="utf-8")) == state
    assert load_state(path) == state
    assert [p.name for p in path.parent.iterdir()] == ["state.json"]


def test_load_state_missing_file_is_empty(tmp_path):
    assert load_state(tmp_path / "nope.json") == {}


def test_save_state_overwrites_cleanly(tmp_path):
    path = tmp_path / "state.json"
    save_state(path, {"value": 1})
    save_state(path, {"value": 2})
    assert load_state(path) == {"value": 2}


def test_failure_alert_is_due_exactly_on_the_third_failure():
    entry = {}
    results = [note_failure(entry, "boom") for _ in range(5)]
    assert results == [False, False, True, False, False]
    assert entry["failures"] == FAIL_ALERT_AFTER
    assert entry["last_error"] == "boom"


def test_recovery_alert_only_after_a_broken_period():
    entry = {"failures": 1}
    assert note_success(entry) is False
    entry = {"failures": 3, "last_error": "boom"}
    assert note_success(entry) is True
    assert "failures" not in entry
    assert "last_error" not in entry


def test_robots_refusal_alerts_once():
    entry = {}
    assert note_refused(entry) is True
    assert note_refused(entry) is False
    clear_refused(entry)
    assert note_refused(entry) is True
