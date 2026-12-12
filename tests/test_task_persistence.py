"""Task persistence regression tests. All files, including the sidecar, are temporary."""
import base64
import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

import task_storage
import task_tools as tt
import web_app as web
from conftest import offline_task


@pytest.fixture
def library(tmp_path, monkeypatch):
    root = tmp_path / "tasks"
    root.mkdir()
    monkeypatch.setitem(web.CFG, "tasks", str(root))
    monkeypatch.setattr(tt, "TASK_GROUPS_FILE", str(tmp_path / "groups.json"))
    return root


def post(action, **kwargs):
    with web.app.test_client() as client:
        return client.post("/api/task", json={"action": action, "name": "unit.json", **kwargs})


def upload(record, overwrite=True):
    payload = base64.b64encode(json.dumps(record).encode()).decode()
    return post("upload", data="data:application/json;base64," + payload, overwrite=overwrite)


@pytest.mark.parametrize("bad", [
    None, {"data": {"pointsList": []}}, {"data": {"pointsList": [1]}},
    {"data": {"pointsList": [{"point": "0,1"}, None, {"point": "0,1"}]}},
    {"data": {"pointsList": [{"point": "0,1"}], "recordMileage": "bad", "duration": 15}},
])
def test_reject_before_overwrite(library, bad):
    path = library / "unit.json"
    old = json.dumps(offline_task()).encode()
    path.write_bytes(old)
    response = upload(bad)
    assert path.read_bytes() == old
    assert response.status_code == 400 and not response.json["ok"]


@pytest.mark.parametrize("payload", ["!!!!", "e30=!", "bm90LWpzb24=", 123])
def test_reject_bad_encoding_or_json(library, payload):
    response = post("upload", data=payload)
    assert response.status_code == 400 and not response.json["ok"]
    assert not list(library.iterdir())


@pytest.mark.parametrize("new_group", ["female", ""])
def test_change_or_clear_conflicting_fields(library, new_group):
    path = library / "unit.json"
    record = offline_task(group="female")
    record["group"] = "male"
    path.write_text(json.dumps(record))
    tt.save_task_groups_map({"unit.json": "male", "other.json": "male"})
    response = post("set_group", group=new_group)
    assert response.json["ok"]
    assert tt.task_summary(path)["group"] == new_group
    assert "group" not in tt.load_task(path)
    assert tt.load_task(path)["data"].get("group", "") == new_group
    assert tt.load_task_groups_map().get("unit.json", "") == new_group
    assert tt.load_task_groups_map()["other.json"] == "male"


def test_missing_or_unreadable_task_cannot_create_group(library):
    assert post("set_group", group="female").status_code == 404
    (library / "unit.json").write_bytes(b"{")
    assert post("set_group", group="female").status_code == 400
    assert not Path(tt.TASK_GROUPS_FILE).exists()


@pytest.mark.parametrize("bad", [b"{", b"[]", b'{"other.json":"unknown"}'])
def test_bad_sidecar_never_replaced(library, bad):
    path = library / "unit.json"
    old = json.dumps(offline_task()).encode()
    path.write_bytes(old)
    sidecar = Path(tt.TASK_GROUPS_FILE)
    sidecar.write_bytes(bad)
    response = post("set_group", group="male")
    assert not response.json["ok"]
    assert path.read_bytes() == old and sidecar.read_bytes() == bad


def test_overwrite_keeps_or_explicitly_changes_group(library):
    assert upload(offline_task(group="male"), False).json["ok"]
    assert not upload(offline_task(), "false").json["ok"]
    assert upload(offline_task()).json["summary"]["group"] == "male"
    assert upload(dict(offline_task(), group="female")).json["summary"]["group"] == "female"
    assert tt.task_summary(library / "unit.json")["group"] == "female"
    assert tt.load_task_groups_map()["unit.json"] == "female"


@pytest.mark.parametrize("failed_file", ["unit.json", "groups.json"])
def test_replace_failure_keeps_originals(library, monkeypatch, failed_file):
    path = library / "unit.json"
    old = json.dumps(offline_task(group="male")).encode()
    path.write_bytes(old)
    sidecar = Path(tt.TASK_GROUPS_FILE)
    mapping = b'{"unit.json":"male"}'
    sidecar.write_bytes(mapping)
    replace = os.replace

    def fail(src, dst):
        if Path(dst).name == failed_file:
            raise PermissionError("simulated failure")
        return replace(src, dst)

    monkeypatch.setattr(os, "replace", fail)
    response = upload(offline_task(group="female"))
    assert response.is_json and not response.json["ok"]
    assert path.read_bytes() == old and sidecar.read_bytes() == mapping
    assert not list(library.parent.rglob("*.tmp"))


@pytest.mark.parametrize("action", ["copy", "rename", "delete"])
def test_sidecar_failure_cannot_partially_change_files(library, monkeypatch, action):
    path = library / "unit.json"
    old = json.dumps(offline_task()).encode()
    path.write_bytes(old)
    tt.save_task_groups_map({"unit.json": "male"})

    def fail(*args, **kwargs):
        raise OSError("simulated write failure")

    monkeypatch.setattr(tt, "save_task_groups_map", fail)
    response = post(action, new_name="new.json")
    assert response.is_json and not response.json["ok"]
    assert path.read_bytes() == old and not (library / "new.json").exists()
    assert tt.load_task_groups_map() == {"unit.json": "male"}


def test_concurrent_history_imports(library):
    import history

    def save(i):
        record = dict(offline_task(), sequence=i)
        if i % 2:
            return Path(history.save_history_record(json.dumps(record), str(library)))
        with web.app.test_client() as client:
            response = client.post("/api/history/save", json={"record": record})
            assert response.json["ok"]
            return Path(response.json["path"])

    with ThreadPoolExecutor(max_workers=10) as pool:
        paths = list(pool.map(save, range(20)))
    assert {p.name for p in paths} == {f"tasklist_{i}.json" for i in range(20)}
    assert [tt.load_task(p)["sequence"] for p in paths] == list(range(20))
    assert not list(library.glob("*.tmp"))


def test_write_failure_does_not_truncate(library, monkeypatch):
    path = library / "unit.json"
    old = json.dumps(offline_task(group="male")).encode()
    path.write_bytes(old)
    tt.save_task_groups_map({"unit.json": "male"})

    def fail(fd):
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", fail)
    response = upload(offline_task(count=5, group="female"))
    assert response.status_code == 500 and not response.json["ok"]
    assert path.read_bytes() == old
    assert tt.load_task_groups_map() == {"unit.json": "male"}
    assert not list(library.parent.rglob("*.tmp"))


def test_posix_move_cannot_replace_concurrent_import(library, monkeypatch):
    src, dst = library / "unit.json", library / "other.json"
    src.write_bytes(b"original")
    dst.write_bytes(b"concurrent")
    monkeypatch.setattr(task_storage, "os", SimpleNamespace(name="posix", link=os.link, unlink=os.unlink))
    with pytest.raises(FileExistsError):
        task_storage.move_exclusive(src, dst)
    assert src.read_bytes() == b"original" and dst.read_bytes() == b"concurrent"
    target = library / "new.json"
    task_storage.move_exclusive(src, target)
    assert target.read_bytes() == b"original" and not src.exists()


def test_rename_failure_rolls_back_mapping(library, monkeypatch):
    path = library / "unit.json"
    path.write_text(json.dumps(offline_task()))
    tt.save_task_groups_map({"unit.json": "female"})

    def fail(src, dst):
        raise PermissionError("simulated rename failure")

    monkeypatch.setattr(tt, "move_exclusive", fail)
    response = post("rename", new_name="other.json")
    assert response.status_code == 500 and not response.json["ok"]
    assert tt.load_task_groups_map() == {"unit.json": "female"}
    assert path.exists() and not (library / "other.json").exists()


def test_copy_rename_delete_update_legacy_mapping(library):
    (library / "unit.json").write_text(json.dumps(offline_task()))
    tt.save_task_groups_map({"unit.json": "female"})
    assert post("copy", new_name="second").json["summary"]["group"] == "female"
    assert post("rename", new_name="second.json").status_code == 400
    assert post("rename", new_name="third.json").json["ok"]
    assert post("delete", name="second.json").json["ok"]
    assert tt.load_task_groups_map() == {"third.json": "female"}
    assert tt.task_summary(library / "third.json")["group"] == "female"


def test_parallel_group_changes_retain_all_entries(library):
    paths = [library / f"entry_{i}.json" for i in range(10)]
    for path in paths:
        path.write_text(json.dumps(offline_task()))
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda p: tt.set_task_group(p, "female"), paths))
    assert tt.load_task_groups_map() == {p.name: "female" for p in paths}


def test_batch_ui_continues_after_read_and_overwrite_errors():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the upload UI regression")
    source = Path(__file__).resolve().parents[1] / "web" / "app.js"
    script = r"""
const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('async function uploadTasks(');
const code = source.slice(start, source.indexOf('\n}', start) + 2);
const status = {}, calls = [];
let refreshes = 0;
const upload = require('node:vm').runInNewContext(code + '\nuploadTasks', {
  $: () => status, log: () => {}, confirm: msg => msg.startsWith('retry'),
  FileReader: class {
    readAsDataURL(file) { if (file.name === 'broken') this.onerror(); else this.onload(); }
  },
  api: async (url, body) => {
    calls.push(body.name);
    if (body.overwrite) throw new Error('write failed');
    if (body.name !== 'last') throw new Error('已存在: ' + body.name);
  },
  loadTasks: async () => { refreshes++; }
});
const files = ['broken', 'retry', 'skip', 'last'].map(name => ({name}));
const watchdog = setTimeout(() => { process.exitCode = 1; }, 2000);
upload({files}).then(() => {
  assert.deepEqual(calls, ['retry', 'retry', 'skip', 'last']);
  assert.equal(refreshes, 1);
  assert.equal(status.textContent, '导入完成：成功 1，失败 2，跳过 1');
}).finally(() => clearTimeout(watchdog));
"""
    subprocess.run([node, "-e", script, str(source)], check=True, timeout=10)
