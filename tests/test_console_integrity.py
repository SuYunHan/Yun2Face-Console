"""Local failure injection only: no production accounts, network or subprocesses."""
import base64
import configparser
from concurrent.futures import ThreadPoolExecutor
import io
import json
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image

import node_manager
import web_app as w
import web_shared


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    for key in ("config_root", "photos", "annos", "tasks"):
        root = tmp_path / key
        (root / "A").mkdir(parents=True)
        monkeypatch.setitem(w.CFG, key, str(root))
    monkeypatch.setitem(w.CFG, "project_tasks", w.CFG["tasks"])
    monkeypatch.setitem(w.CFG, "project", str(tmp_path))
    monkeypatch.setattr(w, "RUN_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(w, "SCHEDULES_FILE", str(tmp_path / "schedules.json"))
    monkeypatch.setattr(w, "NODES_FILE", str(tmp_path / "nodes.json"))
    monkeypatch.setattr(w, "SCHEDULES", {})
    monkeypatch.setattr(w, "RUNS", {})
    (tmp_path / "main.py").touch()
    cfg = tmp_path / "config_root/A/config.ini"
    cfg.write_bytes(b"[User]\nexample=old\n")
    return tmp_path


def fail(*args, **kwargs):
    raise OSError("simulated disk failure")


@pytest.mark.parametrize("action", ["create", "toggle", "delete"])
def test_schedule_failure_keeps_snapshot(sandbox, monkeypatch, action):
    item = w.create_schedule({"enabled": False})
    before = json.dumps(w.SCHEDULES)
    monkeypatch.setattr(w, "_persist_schedules", fail)
    with pytest.raises(OSError):
        {"create": lambda: w.create_schedule({}),
         "toggle": lambda: w.set_schedule_enabled(item["id"], True),
         "delete": lambda: w.delete_schedule(item["id"])}[action]()
    assert json.dumps(w.SCHEDULES) == before


def test_corruption_is_not_a_new_store(sandbox):
    for path, read in [(w.SCHEDULES_FILE, w._load_schedules),
                       (w.NODES_FILE, lambda: node_manager.set_node_settings(w.NODES_FILE, auto_failover_405=False)),
                       (sandbox / web_shared.MAP_CONFIG_FILE, lambda: web_shared.save_map_config({}, str(sandbox)))]:
        Path(path).write_bytes(b'{"truncated":')
        with pytest.raises(ValueError):
            read()
        assert Path(path).read_bytes() == b'{"truncated":'


def test_no_second_launch_after_run_log_failure(sandbox, monkeypatch):
    cfg = sandbox / "config_root/A/config.ini"
    item = w.create_schedule({"options": {"mode": "dry", "config": str(cfg)}})
    now = item["next_run"]
    popen = Mock()
    popen.return_value.poll.return_value = None
    monkeypatch.setattr("subprocess.Popen", popen)
    monkeypatch.setattr(w.threading, "Thread", Mock())
    monkeypatch.setattr(w, "_persist_run", fail)
    w._schedule_step(now)
    w._schedule_step(now + w.SCHEDULE_RETRY_SEC + 1)
    assert popen.call_count == 1
    assert item["last_run"] in w.RUNS and not item.get("retry_at")


def test_long_run_keeps_absolute_cursor(sandbox):
    w.RUNS["r1"] = dict(id="r1", lines=[], status="running", returncode=None,
                        mode="dry", started=time.time(), ended=None, argv=[])
    w._reader("r1", io.BytesIO(b"text\n" * 6000 + b"END\n"))
    view = w.run_view("r1", 5900)
    assert view["total_lines"] == 6001
    assert len(view["lines"]) == 101 and view["lines"][-1] == "END"
    assert w.run_view("r1", 6001)["lines"] == []


def test_config_failure_preserves_bytes(sandbox, monkeypatch):
    path = sandbox / "config_root/A/config.ini"
    original = path.read_bytes()
    monkeypatch.setattr("configparser.ConfigParser.write", fail)
    with pytest.raises(OSError):
        w.save_control_config({"User": {"example": "new"}}, "A")
    assert path.read_bytes() == original


def test_rename_conflict_and_schedule_guard(sandbox):
    (sandbox / "photos/B").mkdir()
    client = w.app.test_client()
    r = client.post("/api/students", json=dict(action="rename", student="A", new_student="B"))
    assert not r.json["ok"] and (sandbox / "config_root/A/config.ini").exists()
    w.create_schedule({"options": {"student": "A"}})
    r = client.post("/api/students", json=dict(action="delete", student="A"))
    assert not r.json["ok"] and (sandbox / "config_root/A/config.ini").exists()


def test_photo_validated_before_replacement(sandbox):
    client = w.app.test_client()
    stream = io.BytesIO()
    Image.new("RGB", (2, 2)).save(stream, format="PNG")
    raw = stream.getvalue()
    payload = dict(student="A", name="test.1.png", data=base64.b64encode(raw).decode())
    assert client.post("/api/upload", json=payload).json["ok"]
    assert w._list_images("A")[0]["name"] == "test.1.png"
    assert not client.post("/api/upload", json=dict(payload, name="test.1.jpg")).json["ok"]
    result = client.post("/api/upload", json=dict(payload, data="", overwrite=True))
    assert result.status_code == 400
    assert (sandbox / "photos/A/test.1.png").read_bytes() == raw


def test_project_copy_same_file_is_noop(sandbox):
    path = sandbox / "tasks/example.json"
    path.write_bytes(b"{}")
    result = w.app.test_client().post("/api/task", json={"action": "to_project", "name": path.name})
    assert result.json["ok"] and path.read_bytes() == b"{}"


def test_recover_pending_dispatch_paused_without_replay(sandbox, monkeypatch):
    item = w.create_schedule({"options": {"mode": "dry"}})
    w._reserve_dispatch(item)
    w.SCHEDULES.clear()
    w._load_schedules()
    recovered = w.SCHEDULES[item["id"]]
    assert not recovered["enabled"] and recovered["last_error"]
    assert "dispatch_pending" not in recovered
    monkeypatch.setattr(w, "start_run", lambda *_: pytest.fail("must not replay"))
    assert w._schedule_step(recovered["next_run"]) == 0


def test_dispatch_does_not_lock_out_other_schedules(sandbox, monkeypatch):
    item = w.create_schedule({"options": {"mode": "dry"}})
    observed = []

    def launch(opts):
        observed.append(w.SCHEDULE_LOCK._is_owned())
        with pytest.raises(ValueError):
            w.delete_schedule(item["id"])
        return {"id": "r1"}

    monkeypatch.setattr(w, "start_run", launch)
    w._schedule_step(item["next_run"])
    assert observed == [False] and item["last_run"] == "r1"


def test_final_save_failure_cannot_retry_launched_process(sandbox, monkeypatch):
    item = w.create_schedule({"options": {"mode": "dry"}})
    now = item["next_run"]
    launch = Mock(return_value={"id": "r1"})
    monkeypatch.setattr(w, "start_run", launch)
    persist = w._persist_schedules

    def persist_only_reservation(snapshot):
        if not snapshot[item["id"]].get("dispatch_pending"):
            fail()
        persist(snapshot)

    monkeypatch.setattr(w, "_persist_schedules", persist_only_reservation)
    w._schedule_step(now)
    w._schedule_step(now + 301)
    assert not item["enabled"] and item["last_run"] == "r1"
    assert launch.call_count == 1
    assert json.loads(Path(w.SCHEDULES_FILE).read_text(encoding="utf-8"))[item["id"]]["dispatch_pending"]


def test_account_rename_rolls_back_first_move(sandbox, monkeypatch):
    rename = w.os.rename

    def reject_second(src, dst):
        if Path(src) == sandbox / "photos/A":
            fail()
        rename(src, dst)

    monkeypatch.setattr(w.os, "rename", reject_second)
    r = w.app.test_client().post("/api/students", json=dict(action="rename", student="A", new_student="B"))
    assert r.status_code == 500
    for directory in ("config_root", "photos", "annos"):
        assert (sandbox / directory / "A").is_dir()
        assert not (sandbox / directory / "B").exists()


def test_concurrent_config_edits_keep_other_fields_and_backup(sandbox):
    path = sandbox / "config_root/A/config.ini"

    def edit(i):
        w.save_control_config({"User": {f"field{i}": i}}, "A")

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(edit, range(6)))
    cp = configparser.ConfigParser()
    cp.read(path)
    assert [cp.getint("User", f"field{i}") for i in range(6)] == list(range(6))
    previous = configparser.ConfigParser()
    previous.read(str(path) + ".bak")
    assert len(previous["User"]) == 6 and previous["User"]["example"] == "old"


def test_watcher_uses_drained_output_not_just_exit_code(sandbox):
    proc = Mock()
    proc.wait.return_value = 0
    reader = Mock()
    run = {"id": "r1", "mode": "dry", "proc": proc, "started": time.time(), "lines": []}
    w.RUNS["r1"] = run
    reader.join.side_effect = lambda: run["lines"].append("[停止] test")
    w._watcher("r1", reader)
    assert run["status"] == "stopped"
