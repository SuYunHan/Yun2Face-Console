"""Offline boundary tests: no school API, subprocess, personal config or timers."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

import config_store
import web_app as w
import web_shared


@pytest.fixture
def store(tmp_path, monkeypatch):
    for key in ("config_root", "photos", "annos", "tasks"):
        monkeypatch.setitem(w.CFG, key, str(tmp_path / key))
    for name in ("A", "B"):
        folder = tmp_path / "config_root" / name
        folder.mkdir(parents=True)
        (folder / "config.ini").write_bytes(b"[User]\ndevice_name=original\ntoken=demo\n")
    monkeypatch.setitem(w.CFG, "project", str(tmp_path))
    (tmp_path / "main.py").touch()
    monkeypatch.setattr(w, "SCHEDULES_FILE", str(tmp_path / "schedules.json"))
    monkeypatch.setattr(w, "NODES_FILE", str(tmp_path / "nodes.json"))
    monkeypatch.setattr(w, "SCHEDULES", {})
    monkeypatch.setattr(w, "RUNS", {})
    monkeypatch.setattr(w.subprocess, "Popen", Mock(side_effect=AssertionError("no process")))
    monkeypatch.setattr(w, "ensure_real_credentials", Mock(side_effect=AssertionError("no login")))
    return w.app.test_client()


@pytest.mark.parametrize("patch", [{"enabled": "false"}, {"enabled": 1}, {"days_of_week": []},
    {"days_of_week": [False]}, {"days_of_week": [2, 9]}, {"days_of_week": "n/a"},
    {"days_of_week": [1.7]}, {"options": {"save_token": "false"}}, {"options": {}},
    {"options": {"student": "A", "mode": None}}, {"time_of_day": ""}])
def test_invalid_plan_cannot_widen_scope_or_write(store, patch):
    payload = {"action": "create", "options": {"student": "A", "mode": "dry"}, **patch}
    r = store.post("/api/schedules", json=payload)
    assert r.status_code == 400 and not r.json["ok"]
    assert not w.SCHEDULES and not Path(w.SCHEDULES_FILE).exists()


def test_absent_mode_defaults_to_dry_and_toggle_is_strict(store):
    created = store.post("/api/schedules", json={"action": "create", "options": {"student": "A"},
                                                 "enabled": False}).json["schedule"]
    assert created["options"]["mode"] == "dry"
    for invalid in ("false", 1, None):
        r = store.post("/api/schedules", json=dict(action="toggle", id=created["id"], enabled=invalid))
        assert r.status_code == 400
    assert not w.SCHEDULES[created["id"]]["enabled"]


def test_missing_or_invalid_direct_mode_never_starts_live(store):
    for mode in ("other", None):
        r = store.post("/api/runs", json=dict(action="start", student="A", mode=mode))
        assert r.status_code == 400
    w.ensure_real_credentials.assert_not_called()


@pytest.mark.parametrize("change", [{"student": "B"}, {"face_student": "B"}, {"mode": None}])
def test_schedule_edits_cannot_mix_accounts(store, change):
    original = store.post("/api/schedules", json={"action": "create",
                          "options": {"student": "A", "mode": "real"}}).json["schedule"]
    before = Path(w.SCHEDULES_FILE).read_bytes()
    r = store.post("/api/schedules", json=dict(action="update", id=original["id"], options=change))
    assert r.status_code == 400
    assert Path(w.SCHEDULES_FILE).read_bytes() == before
    assert w.SCHEDULES[original["id"]] == original


def test_partial_edit_keeps_existing_mode(store):
    created = store.post("/api/schedules", json={"action": "create",
                         "options": {"student": "A", "mode": "real"}}).json["schedule"]
    r = store.post("/api/schedules", json=dict(action="update", id=created["id"], options={"drift": True}))
    assert r.json["schedule"]["options"]["mode"] == "real"


@pytest.mark.parametrize("window,day,hour,minute", [
    ("07:00-07:35", 11, 7, 34), ("23:55", 11, 23, 55), ("23:00-01:00", 12, 0, 57)])
def test_late_first_tick_respects_original_window(store, monkeypatch, window, day, hour, minute):
    item = w.create_schedule({"time_of_day": window, "days_of_week": [5], "options": {"mode": "dry"}})
    due = datetime(2026, 12, day, hour, minute, tzinfo=w.SCHEDULE_TZ).timestamp()
    item["next_run"] = due
    launch = Mock(return_value={"id": "unexpected"})
    monkeypatch.setattr(w, "start_run", launch)
    assert w._schedule_step(due + 360) == 1
    launch.assert_not_called()
    assert item["skipped_count"] == 1 and item["next_run"] > due + 360


def test_non_transient_failure_is_not_retried_or_saved_verbatim(store, monkeypatch):
    item = w.create_schedule({"time_of_day": "10:00", "options": {"mode": "dry"}})
    due = item["next_run"]
    launch = Mock(side_effect=ValueError("private-detail-demo"))
    monkeypatch.setattr(w, "start_run", launch)
    w._schedule_step(due)
    w._schedule_step(due + 301)
    assert launch.call_count == 1
    assert item["last_error"] and "retry_at" not in item
    assert "private-detail-demo" not in Path(w.SCHEDULES_FILE).read_text(encoding="utf8")


def test_stale_retry_cannot_hold_schedule_forever(store):
    item = w.create_schedule({"time_of_day": "10:00", "options": {"mode": "dry"}})
    item["retry_at"] = item["next_run"] + 86400 * 30
    w._persist_schedules()
    w.SCHEDULES.clear()
    w._load_schedules()
    recovered = w.SCHEDULES[item["id"]]
    assert not recovered["enabled"] and "retry_at" not in recovered and recovered["last_error"]


def test_active_account_rejected_before_any_external_work(store):
    w.RUNS["r1"] = {"student": "A", "status": "running", "mode": "real"}
    r = store.post("/api/runs", json={"action": "start", "student": "A", "mode": "real"})
    assert r.status_code in (400, 409)
    w.ensure_real_credentials.assert_not_called()
    w.subprocess.Popen.assert_not_called()


def test_foreign_photo_rejected_before_preflight(store):
    r = store.post("/api/runs", json=dict(action="start", mode="real", student="A",
                                         face_student="B", face_photo="b.jpg", face_stem="b"))
    assert r.status_code == 400
    w.ensure_real_credentials.assert_not_called()


def test_atomic_edit_conflict_and_versions_are_account_specific(store):
    uri = "/api/control-config"
    initial = store.get(uri + "?student=A").json
    version = initial["version"]
    assert store.get(uri + "?student=B").json["version"] != version

    def edit(label):
        return w.app.test_client().post(uri, json=dict(student="A", version=version,
                                         config={"User": {"device_name": label}}))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, ["first", "second"]))
    assert sorted(r.status_code for r in results) == [200, 409]
    saved = next(r for r in results if r.status_code == 200)
    assert saved.json["version"] != version
    assert store.get(uri + "?student=A").json["version"] == saved.json["version"]
    assert store.get(uri + "?student=B").json["config"]["User"]["device_name"] == "original"


@pytest.mark.parametrize("payload", [[], {"User": []}, {"User": {"device_name": {"x": 1}}},
                                      {"User": {"bad\nkey": "bad"}}, {"User": {"TOKEN": "a", "token": "b"}}])
def test_invalid_config_fails_before_any_write(store, payload):
    path = Path(w.CFG["config_root"]) / "A/config.ini"
    before = path.read_bytes()
    r = store.post("/api/control-config", json={"student": "A", "config": payload})
    assert r.status_code == 400 and not r.json["ok"]
    assert path.read_bytes() == before and not Path(str(path) + ".bak").exists()


def test_config_oserror_is_not_a_bad_request_or_raw_diagnostic(store, monkeypatch):
    monkeypatch.setattr(config_store, "atomic_write", Mock(side_effect=OSError("private-detail-demo")))
    r = store.post("/api/control-config", json={"student": "A", "config": {"User": {"device_name": "new"}}})
    assert r.status_code == 500 and not r.json["ok"] and b"private-detail-demo" not in r.data


def test_malformed_ini_returns_safe_json(store):
    path = Path(w.CFG["config_root"]) / "A/config.ini"
    path.write_bytes(b"private-detail-demo\n")
    r = store.get("/api/control-config?student=A")
    assert r.status_code == 500 and r.is_json and b"private-detail-demo" not in r.data


def test_map_save_does_not_copy_inherited_key_into_global_file(tmp_path):
    ini = tmp_path / "config.ini"
    ini.write_bytes(b"[User]\nmap_key=browser-demo\n")
    state = web_shared.get_map_config(str(tmp_path))
    state["map_type"] = "terrain"
    web_shared.save_map_config(state, str(tmp_path))
    assert "browser-demo" not in (tmp_path / "map_config.json").read_text(encoding="utf8")
    ini.write_bytes(b"[User]\nmap_key=updated\n")
    assert web_shared.get_map_config(str(tmp_path))["amap_key"] == "updated"


def test_history_exception_is_not_sent_to_browser(store, monkeypatch):
    monkeypatch.setattr(w, "history_terms", Mock(side_effect=RuntimeError("private-detail-demo")))
    r = store.get("/api/history/terms?student=A")
    assert r.status_code == 502 and r.is_json and b"private-detail-demo" not in r.data


@pytest.mark.parametrize("bad", [{"created": "invalid"}, {"last_run": []}, {"time_of_day": None},
                                  {"next_run": True}, {"days_of_week": [8]}])
def test_invalid_schedule_restore_never_publishes_or_rewrites(store, bad):
    good = w.create_schedule({"options": {"mode": "dry"}})
    snapshot = dict(w.SCHEDULES)
    path = Path(w.SCHEDULES_FILE)
    broken = {**good, "id": "s999", **bad}
    path.write_text(json.dumps({**snapshot, "s999": broken}), encoding="utf8")
    before = path.read_bytes()
    with pytest.raises(ValueError):
        w._load_schedules()
    assert w.SCHEDULES == snapshot
    assert path.read_bytes() == before


def test_off_calendar_timestamp_cannot_dispatch(store, monkeypatch):
    item = w.create_schedule({"time_of_day": "09:00", "options": {"mode": "dry"}})
    item["next_run"] += 3600
    due = item["next_run"]
    launch = Mock(return_value={"id": "not-expected"})
    monkeypatch.setattr(w, "start_run", launch)
    w._schedule_step(now=due)
    launch.assert_not_called()
    assert item["next_run"] > due


def test_missing_photo_metadata_is_a_validation_error_not_an_account_probe(store):
    r = store.post("/api/runs", json=dict(action="start", mode="real", student="A", face_student="A"))
    assert r.status_code == 400
    w.ensure_real_credentials.assert_not_called()


def test_map_storage_error_preserves_previous_state(store, monkeypatch, tmp_path):
    monkeypatch.setattr(w, "HERE", str(tmp_path))
    web_shared.save_map_config({"provider": "amap"}, str(tmp_path))
    path = tmp_path / "map_config.json"
    before = path.read_bytes()
    monkeypatch.setattr(web_shared, "atomic_json", Mock(side_effect=OSError("private-detail-demo")))
    r = store.post("/api/map-config", json={"config": {"provider": "osm"}})
    assert r.status_code == 500 and b"private-detail-demo" not in r.data
    assert path.read_bytes() == before
