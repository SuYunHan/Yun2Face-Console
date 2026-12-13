"""Offline authentication regressions. No real credentials, sockets or tasks."""
import base64
import configparser
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from cryptography.fernet import Fernet
from werkzeug.security import generate_password_hash

import config_store
import main
import tools.Login as login
import web_app as w
import web_shared
import yun_session
from conftest import FIXTURES


@pytest.fixture
def account(tmp_path, monkeypatch):
    for k in ("config_root", "photos", "annos", "tasks"):
        monkeypatch.setitem(w.CFG, k, str(tmp_path / k))
    monkeypatch.setitem(w.CFG, "project", str(tmp_path))
    monkeypatch.setattr(w, "NODES_FILE", str(tmp_path / "nodes.json"))
    monkeypatch.setattr(w, "RUNS", {})
    monkeypatch.setattr(w, "SCHEDULES", {})
    monkeypatch.setenv("YUN_CREDENTIAL_KEY", Fernet.generate_key().decode())
    for student in ("A", "B"):
        path = tmp_path / "config_root" / student / "config.ini"
        path.parent.mkdir(parents=True)
        cp = configparser.ConfigParser()
        cp.read(Path(FIXTURES) / "test_config.ini", encoding="utf8")
        cp["Login"].update(username=student, password="legacy-demo")
        cp["User"]["token"] = "old-demo"
        cp["Yun"]["school_name"] = "Fixture"
        with path.open("w", encoding="utf8") as out:
            cp.write(out)
    return tmp_path / "config_root/A/config.ini"


def fake_result(monkeypatch, ok=True):
    identity = ["ephemeral-demo", "device", "model", "uuid", "14"]
    encoded = base64.b64encode(json.dumps(identity).encode()).decode()
    output = f"LOGIN_DATA {encoded}\nLOGIN_OK\n" if ok else "LOGIN_FAIL\n"
    monkeypatch.setattr(w.subprocess, "run", Mock(return_value=SimpleNamespace(
        stdout=output.encode(), stderr=b"private-diagnostic", returncode=0)))
    return identity


@pytest.mark.parametrize("ok", [True, False])
def test_public_login_never_returns_internal_data(account, monkeypatch, ok):
    fake_result(monkeypatch, ok)
    r = w.app.test_client().post("/api/runs", json=dict(action="login", student="A",
                                                        config=str(account), save_token=False))
    assert r.json["ok"] is ok
    assert set(r.json) <= {"ok", "saved", "node", "error", "failover_from"}
    assert b"private-diagnostic" not in r.data and b"LOGIN_DATA" not in r.data
    assert "LOGIN_DATA" not in w._mask_line("LOGIN_DATA demo")
    assert "ephemeral-demo" not in account.read_text(encoding="utf8")


def test_login_api_drops_internal_node_override(account, monkeypatch):
    monkeypatch.setattr(w, "do_login", Mock(return_value=dict(
        ok=True, saved=True, proxy_override="private-value", log="private-value",
        node={"name": "public", "proxy": "private-value"}, failover_from="first")))
    result = w.app.test_client().post("/api/runs", json={"action": "login", "student": "A"})
    assert result.json["node"]["name"] == "public"
    assert b"private-value" not in result.data


@pytest.mark.parametrize("save", [False, True])
def test_run_and_schedule_respect_persistence(account, save):
    opts = dict(mode="real", config=str(account), save_token=save)
    for source in (opts, w._schedule_run_options(opts)):
        assert ("--reauth-save-token" in w._main_argv(source)) == save


@pytest.mark.parametrize("code", [401, "401"])
def test_preflight_business_auth_is_not_success(account, monkeypatch, code):
    client = Mock()
    client.post_json.return_value = {"code": code}
    monkeypatch.setattr(w.AccountContext, "from_config", Mock(return_value=SimpleNamespace(client=client)))
    identity = fake_result(monkeypatch)
    result = w.ensure_real_credentials(str(account), save_token=False)
    assert result["renewed"] and list(result["identity"]) == identity
    assert "ephemeral-demo" not in account.read_text(encoding="utf8")
    assert not Path(str(account) + ".bak").exists()


@pytest.mark.parametrize("code", [403, 500, None])
def test_other_business_rejections_do_not_relogin(account, monkeypatch, code):
    client = Mock()
    client.post_json.return_value = {"code": code, "msg": "not permitted"}
    monkeypatch.setattr(w.AccountContext, "from_config", Mock(return_value=SimpleNamespace(client=client)))
    relogin = Mock(side_effect=AssertionError)
    monkeypatch.setattr(w, "do_login", relogin)
    with pytest.raises(ValueError):
        w.ensure_real_credentials(str(account))
    relogin.assert_not_called()


def test_ephemeral_transfer_is_pipe_only(account, monkeypatch):
    (account.parents[2] / "main.py").touch()
    identity = fake_result(monkeypatch)
    monkeypatch.setattr(w, "ensure_real_credentials", Mock(return_value=dict(
        renewed=True, identity=identity)))
    monkeypatch.setattr(w, "_persist_run", Mock())
    monkeypatch.setattr(w.threading, "Thread", Mock())
    popen = Mock()
    popen.return_value.stdin.write.side_effect = len
    monkeypatch.setattr(w.subprocess, "Popen", popen)
    w.start_run(dict(mode="real", config=str(account), student="A", save_token=False))
    args, kwargs = popen.call_args
    assert kwargs["stdin"] == w.subprocess.PIPE
    assert "ephemeral-demo" not in str((args, kwargs, w.list_runs()))
    stream = popen.return_value.stdin
    assert json.loads(stream.write.call_args.args[0]) == identity
    stream.close.assert_called_once()


@pytest.mark.parametrize("field", ["username", "password", "school_name"])
def test_missing_web_input_is_rejected_before_spawn(account, field, monkeypatch):
    cp = configparser.ConfigParser()
    cp.read(account, encoding="utf8")
    cp["Yun" if field == "school_name" else "Login"][field] = ""
    with account.open("w", encoding="utf8") as out:
        cp.write(out)
    before = account.read_bytes()
    monkeypatch.setattr(w.subprocess, "run", Mock(side_effect=AssertionError))
    result = w.do_login(str(account), save_token=True)
    assert not result["ok"] and field in result["error"]
    assert before == account.read_bytes()


def test_mask_and_encrypted_password_roundtrip(account, monkeypatch):
    secret = "new%private-demo"
    w.save_control_config({"Login": {"password": secret}, "Yun": {
        "md5key": "secret", "privatekey": "secret", "future_secret": "secret"}}, "A")
    for file in (account, Path(str(account) + ".bak")):
        content = file.read_text(encoding="utf8")
        assert secret not in content and "legacy-demo" not in content
    cp = configparser.ConfigParser()
    cp.read(account, encoding="utf8")
    assert config_store.login_password(cp) == secret
    for data in (w.control_config("A"), web_shared.read_config_masked(str(account))):
        for key in ("privatekey", "md5key", "future_secret"):
            assert data["Yun"][key] == web_shared.MASK
        assert data["Login"]["password"] == web_shared.MASK
    monkeypatch.setenv("YUN_CREDENTIAL_KEY", Fernet.generate_key().decode())
    with pytest.raises(ValueError):
        config_store.login_password(cp)


def test_operator_scope_applies_before_account_actions(account, monkeypatch):
    users = {name: dict(password_hash=generate_password_hash("demo", method="pbkdf2:sha256:1000"),
                        students=[name]) for name in ("A", "B")}
    monkeypatch.setitem(w.app.config, "OPERATORS", users)
    c = w.app.test_client()
    assert c.get("/api/students").status_code == 401
    assert c.get("/api/students", auth=("A", "bad")).status_code == 401
    for name, other in (("A", "B"), ("B", "A")):
        auth = (name, "demo")
        assert [s["student"] for s in c.get("/api/students", auth=auth).json["students"]] == [name]
        assert [s["name"] for s in c.get("/api/projects", auth=auth).json["projects"]] == [name]
        assert c.get("/api/control-config?student=" + name, auth=auth).status_code == 200
        for url in ("/api/images?student=", "/api/statistics?student=", "/api/control-config?student=",
                    "/api/history/terms?student=", "/api/media/file/"):
            path = url + other + ("/a.jpg" if url.endswith("/") else "")
            assert c.get(path, auth=auth).status_code == 403
        assert c.post("/api/control-config", auth=auth, json={"student": other, "config": {}}).status_code == 403
        assert c.post("/api/runs", auth=auth, json={"student": other, "action": "login"}).status_code == 403
        assert c.get("/api/nodes", auth=auth).status_code == 403


def test_unmanaged_config_rejected_before_login_or_launch(account, monkeypatch):
    monkeypatch.setattr(w, "do_login", Mock(side_effect=AssertionError))
    monkeypatch.setattr(w, "start_run", Mock(side_effect=AssertionError))
    for act in ("login", "start"):
        response = w.app.test_client().post("/api/runs", json={
            "action": act, "student": "B", "config": str(account)})
        assert response.status_code in (400, 403)


@pytest.mark.parametrize("error,count", [(requests.ConnectTimeout, 2), (requests.ReadTimeout, 1),
                                          (requests.ConnectionError, 1)])
def test_retry_classification_at_transport(account, monkeypatch, error, count):
    monkeypatch.setattr(login, "getschool_Url_Id", lambda *a, **kw: ("https://example.invalid", 1))
    sender = Mock(side_effect=error("offline"))
    def attempt():
        return login.Login.main(str(account), transport=sender)
    if count == 2:
        with pytest.raises(requests.ConnectTimeout):
            yun_session.login_with_retries(attempt, attempts=2, delay=0)
    else:
        assert yun_session.login_with_retries(attempt, attempts=2, delay=0) is None
    assert sender.call_count == count


def test_noninteractive_failure_does_not_modify_config(account, monkeypatch):
    before = account.read_bytes()
    monkeypatch.setattr(login, "getschool_Url_Id", lambda *a, **k: ("https://example.invalid", 2))
    client = Mock()
    client.return_value.post_json.return_value = {"code": 403}
    monkeypatch.setattr(login, "YunClient", client)
    assert login.Login.main(str(account), interactive=False) is None
    assert before == account.read_bytes()
    assert not Path(str(account) + ".bak").exists()


def test_scoped_runs_and_plans_do_not_mix_accounts(account, monkeypatch):
    user = dict(password_hash=generate_password_hash("demo", method="pbkdf2:sha256:1000"), students=["A"])
    monkeypatch.setitem(w.app.config, "OPERATORS", {"alice": user})
    c = w.app.test_client()
    auth = ("alice", "demo")
    monkeypatch.setattr(w, "start_run", Mock(side_effect=AssertionError))
    w.RUNS["hidden"] = {"student": "B"}
    w.SCHEDULES["s1"] = {"id": "s1", "options": {"student": "B"}, "next_run": 1}
    assert c.get("/api/run?id=hidden", auth=auth).status_code == 403
    assert c.get("/api/schedules", auth=auth).json["schedules"] == []
    assert c.post("/api/runs", json={"action": "stop", "id": "hidden"}, auth=auth).status_code == 403
    assert c.post("/api/runs", json={"action": "start", "student": "A",
                  "face_student": "B", "options": {"student": "A"}}, auth=auth).status_code == 403
    assert c.post("/api/schedules", json={"action": "run_now", "id": "s1"}, auth=auth).status_code == 403


def test_local_config_bootstrap_is_exclusive_and_dry_run_read_only(tmp_path):
    sample = tmp_path / "config.example.ini"
    sample.write_bytes(b"[User]\ntoken=\n")
    local = tmp_path / "config.ini"
    assert Path(config_store.runtime_config(local, dry_run=True)) == sample
    assert not local.exists()
    assert Path(config_store.runtime_config(local)) == local
    assert local.read_bytes() == sample.read_bytes()
    local.write_bytes(b"[User]\ntoken=dummy\n")
    config_store.runtime_config(local)
    assert b"dummy" in local.read_bytes() and b"dummy" not in sample.read_bytes()


def test_runtime_identity_changes_only_child_memory(account, monkeypatch, capsys):
    import io
    import sys
    before = account.read_bytes()
    identity = ["temporary-identity-demo", "dev", "phone", "uuid", "14"]
    monkeypatch.setattr(sys, "argv", ["main.py", "-a", "-f", str(account), "--identity-stdin"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(identity)))
    monkeypatch.setattr(main, "install_session_recovery", Mock())
    main.main(run=False)
    assert main.default_client().profile.token == identity[0]
    assert account.read_bytes() == before
    assert identity[0] not in capsys.readouterr().out


def test_invalid_operator_file_never_enables_unrestricted_access(tmp_path):
    import console_access
    path = tmp_path / "operators.json"
    for payload in ({}, {"admin": {"admin": True, "password_hash": "plain"}}):
        path.write_text(json.dumps(payload), encoding="utf8")
        with pytest.raises(ValueError):
            console_access.load_operators(path, w.NAME_RE)


def test_generated_key_survives_reload_and_missing_key_fails_closed(account, monkeypatch):
    monkeypatch.delenv("YUN_CREDENTIAL_KEY")
    key = account.parents[2] / "private" / "login.key"
    monkeypatch.setattr(config_store, "_KEY_PATH", key)
    w.save_control_config({"Login": {"password": "private fixture"}}, "A")
    cp = configparser.ConfigParser()
    cp.read(account, encoding="utf8")
    assert config_store.login_password(cp) == "private fixture"
    monkeypatch.setattr(config_store, "_KEY_PATH", key.with_suffix(".missing"))
    with pytest.raises(ValueError):
        config_store.login_password(cp)


def test_unknown_preflight_stops_before_process_creation(account, monkeypatch):
    (account.parents[2] / "main.py").touch()
    monkeypatch.setattr(w.AccountContext, "from_config", Mock(side_effect=requests.ReadTimeout))
    monkeypatch.setattr(w.subprocess, "Popen", Mock(side_effect=AssertionError))
    with pytest.raises(ValueError, match="未启动"):
        w.start_run({"student": "A", "mode": "real", "save_token": False})


def test_no_legacy_token_save_when_empty(account, monkeypatch):
    config_store.update_section(account, "User", {"token": ""})
    identity = fake_result(monkeypatch)
    result = w.ensure_real_credentials(str(account), save_token=False)
    assert list(result["identity"]) == identity
    for p in (account, Path(str(account) + ".bak")):
        assert identity[0] not in p.read_text(encoding="utf8")


def test_browser_map_fallback_does_not_unmask_project_secrets(account, monkeypatch):
    monkeypatch.setattr(w.route_web, "get_map_config", lambda _: {"amap_key": ""})
    config_store.update_section(account, "User", {"map_key": "browser-sdk-demo"})
    c = w.app.test_client()
    cfg = c.get("/api/control-config?student=A").json["config"]
    assert cfg["User"]["map_key"] == web_shared.MASK
    assert c.get("/api/map-config?student=A").json["config"]["amap_key"] == "browser-sdk-demo"


def test_new_schedule_uses_managed_path_and_opt_in(account, monkeypatch):
    monkeypatch.setattr(w, "SCHEDULES_FILE", str(account.parents[2] / "schedules.json"))
    c = w.app.test_client()
    response = c.post("/api/schedules", json=dict(action="create", options={"student": "A"}))
    options = response.json["schedule"]["options"]
    assert options["save_token"] is False and options["config"] == str(account)
    assert c.post("/api/runs", json=dict(action="login", student="A", save_token="false")).status_code == 400
