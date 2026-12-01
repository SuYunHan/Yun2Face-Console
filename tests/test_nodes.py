# -*- coding: utf-8 -*-
"""多节点出口池、账号分流、WAF 405 探测与自动故障切换单元测试。"""
from __future__ import annotations

import configparser
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

import node_manager
import web_app
import yun_http
from account_context import AccountContext
from yun_http import HttpStatusException, mask_proxy_url


def _write_student_ini(root: Path, stu: str, proxy: str = "", token: str = "tok_test_123456") -> Path:
    d = root / stu
    d.mkdir(parents=True, exist_ok=True)
    ini = d / "config.ini"
    cp = configparser.ConfigParser()
    cp["Yun"] = {
        "school_host": "https://sports.example.test:8000",
        "school_name": "测试学院",
        "platform": "android",
        "app_edition": "3.6.7",
        "md5key": "testmd5",
        "PublicKey": "",
        "PrivateKey": "",
    }
    if proxy:
        cp["Yun"]["proxy"] = proxy
    cp["User"] = {
        "token": token,
        "device_id": f"dev-{stu}",
        "uuid": f"dev-{stu}",
        "device_name": "TestPhone",
        "sys_edition": "14",
    }
    cp["Login"] = {"username": stu, "password": "secret"}
    with open(ini, "w", encoding="utf-8") as fh:
        cp.write(fh)
    return ini


def test_proxy_normalization_and_masking():
    assert node_manager.normalize_proxy("") == "direct"
    assert node_manager.normalize_proxy("direct") == "direct"
    assert node_manager.normalize_proxy("NONE") == "direct"
    assert node_manager.normalize_proxy("off") == "direct"
    assert node_manager.normalize_proxy("http://127.0.0.1:8888") == "http://127.0.0.1:8888"
    assert node_manager.normalize_proxy("socks5://u:p@198.51.100.10:1080") == "socks5://u:p@198.51.100.10:1080"

    for bad in ("ftp://127.0.0.1:21", "http://bad host:8888", "http://127.0.0.1:99999", "http://"):
        with pytest.raises(ValueError):
            node_manager.normalize_proxy(bad)

    assert mask_proxy_url("direct") == "direct"
    assert mask_proxy_url("http://127.0.0.1:8888") == "http://127.0.0.1:8888"
    assert mask_proxy_url("http://alice:s3cr3t@198.51.100.2:18888") == "http://alice:***@198.51.100.2:18888"
    assert "***" in web_app._mask_line("proxy=http://alice:s3cr3t@198.51.100.2:18888")
    assert "s3cr3t" not in web_app._mask_line("proxy=http://alice:s3cr3t@198.51.100.2:18888")


def test_yun_http_per_account_proxy_and_override(tmp_path, monkeypatch):
    ini_proxy = _write_student_ini(tmp_path, "STU001", proxy="http://198.51.100.1:18888")
    ini_direct = _write_student_ini(tmp_path, "STU002", proxy="direct")

    # 即使全局环境变量设置了代理，direct 账号也必须强制直连，代理账号走自身代理
    monkeypatch.setenv("HTTPS_PROXY", "http://198.51.100.99:9999")
    monkeypatch.delenv("YUN_PROXY_OVERRIDE", raising=False)

    ctx_p = AccountContext.from_config(str(ini_proxy))
    assert ctx_p.client.session.trust_env is False
    assert ctx_p.client.session.proxies == {
        "http": "http://198.51.100.1:18888",
        "https": "http://198.51.100.1:18888",
    }

    ctx_d = AccountContext.from_config(str(ini_direct))
    assert ctx_d.client.session.trust_env is False
    assert ctx_d.client.session.proxies == {}

    # YUN_PROXY_OVERRIDE 环境变量优先级高于 config.ini（供 405 临时故障切换使用）
    monkeypatch.setenv("YUN_PROXY_OVERRIDE", "http://198.51.100.2:18888")
    ctx_ov_env = AccountContext.from_config(str(ini_direct))
    assert ctx_ov_env.client.session.proxies["https"] == "http://198.51.100.2:18888"

    # 显式 proxy_override 参数优先级最高
    ctx_ov_arg = AccountContext.from_config(str(ini_proxy), proxy_override="direct")
    assert ctx_ov_arg.client.session.proxies == {}
    assert ctx_ov_arg.client.session.trust_env is False


def test_node_pool_crud_sync_and_credentials(tmp_path):
    nodes_file = str(tmp_path / "nodes.json")
    ini1 = _write_student_ini(tmp_path / "cfg", "STU001")
    ini2 = _write_student_ini(tmp_path / "cfg", "STU002")
    cfgs = [str(ini1), str(ini2)]

    # 默认包含内置 direct 节点且开启 405 自动故障切换
    store = node_manager.load_nodes_store(nodes_file)
    assert store["auto_failover_405"] is True
    assert len(store["nodes"]) == 1 and store["nodes"][0]["id"] == "direct"

    # 新增带认证凭据的代理节点
    r = node_manager.upsert_node(nodes_file, {
        "id": "east",
        "name": "华东节点",
        "proxy": "http://bot:pass123@198.51.100.10:18888",
        "note": "测试节点",
        "enabled": True,
    }, config_paths=cfgs)
    assert r["node"]["id"] == "east"
    assert "pass123" not in r["node"]["proxy"]
    assert "***" in r["node"]["proxy"]

    # 重复代理地址应被拒绝
    with pytest.raises(ValueError, match="已存在"):
        node_manager.upsert_node(nodes_file, {
            "name": "重复节点",
            "proxy": "http://bot:pass123@198.51.100.10:18888",
        })

    # 将 STU001 分配到 east
    node_manager.assign_account_node(nodes_file, str(ini1), "east")
    assert node_manager.read_account_proxy(str(ini1)) == "http://bot:pass123@198.51.100.10:18888"

    # 编辑节点备注但提交脱敏后的代理地址时，应保留原真实密码
    node_manager.upsert_node(nodes_file, {
        "id": "east",
        "name": "华东节点-改名",
        "proxy": "http://bot:***@198.51.100.10:18888",
        "note": "已更新备注",
        "enabled": True,
    }, config_paths=cfgs)
    saved_east = next(n for n in node_manager.load_nodes_store(nodes_file)["nodes"] if n["id"] == "east")
    assert saved_east["proxy"] == "http://bot:pass123@198.51.100.10:18888"

    # 修改代理端口时，应自动同步已绑定账号的 config.ini
    r_upd = node_manager.upsert_node(nodes_file, {
        "id": "east",
        "name": "华东节点-改名",
        "proxy": "http://198.51.100.10:19999",
        "enabled": True,
    }, config_paths=cfgs)
    assert r_upd["synced_accounts"] == 1
    assert node_manager.read_account_proxy(str(ini1)) == "http://198.51.100.10:19999"
    assert node_manager.read_account_proxy(str(ini2)) == "direct"

    # 内置直连节点不可删除
    with pytest.raises(ValueError, match="不可删除"):
        node_manager.delete_node(nodes_file, "direct", config_paths=cfgs)

    # 删除自定义节点后，已绑定账号安全回退至 direct
    r_del = node_manager.delete_node(nodes_file, "east", config_paths=cfgs)
    assert r_del["reset_accounts"] == 1
    assert node_manager.read_account_proxy(str(ini1)) == "direct"


def test_balance_and_migrate_accounts(tmp_path):
    nodes_file = str(tmp_path / "nodes.json")
    node_manager.NODE_PROBES.clear()
    node_manager.upsert_node(nodes_file, {
        "id": "node_a", "name": "节点A", "proxy": "http://198.51.100.21:18888", "enabled": True,
    })
    node_manager.upsert_node(nodes_file, {
        "id": "node_b", "name": "节点B", "proxy": "http://198.51.100.22:18888", "enabled": True,
    })

    accounts = []
    for i, sc in enumerate((2, 2, 2, 1, 0, 0), start=1):
        stu = f"STU00{i}"
        ini = _write_student_ini(tmp_path / "cfg", stu)
        accounts.append({"student": stu, "config": str(ini), "schedule_count": sc})

    # 一键均衡到全部 3 个启用节点（direct, node_a, node_b）
    res = node_manager.balance_accounts(nodes_file, accounts)
    assert res["total"] == 6
    assert set(res["distribution"].keys()) == {"direct", "node_a", "node_b"}
    assert all(cnt == 2 for cnt in res["distribution"].values())

    # 标记 direct 被 405 后，仅均衡至健康节点应跳过 direct
    node_manager.record_node_405("direct")
    res_h = node_manager.balance_accounts(nodes_file, accounts, healthy_only=True)
    assert "direct" not in res_h["distribution"]
    assert res_h["distribution"]["node_a"] == 3
    assert res_h["distribution"]["node_b"] == 3

    # 批量迁移 node_a -> node_b
    res_m = node_manager.migrate_accounts(nodes_file, accounts, "node_a", "node_b")
    assert res_m["migrated"] == 3
    for acc in accounts:
        assert node_manager.read_account_proxy(acc["config"]) == "http://198.51.100.22:18888"


def test_probe_node_statuses():
    node = {"id": "n1", "name": "测试节点", "proxy": "http://198.51.100.30:18888"}

    # 1) 正常 200
    sess_ok = MagicMock(spec=requests.Session)
    sess_ok.headers = {}
    resp_200 = MagicMock(status_code=200, text='{"code": 500, "msg": "ok"}')
    resp_ip = MagicMock(status_code=200, text="当前 IP：198.51.100.30  来自于：测试省 测试市  电信")
    sess_ok.post.return_value = resp_200
    sess_ok.get.return_value = resp_ip
    r1 = node_manager.probe_node(node, target_host="https://sports.example.test:8000", session_factory=lambda: sess_ok)
    assert r1["ok"] is True
    assert r1["waf_status"] == "ok"
    assert r1["egress_ip"] == "198.51.100.30"
    assert "测试市" in r1["egress_region"]

    # 2) WAF 405
    sess_405 = MagicMock(spec=requests.Session)
    sess_405.headers = {}
    sess_405.post.return_value = MagicMock(status_code=405, text="<title>405</title>errors.aliyun.com")
    sess_405.get.side_effect = requests.Timeout()
    r2 = node_manager.probe_node(node, target_host="https://sports.example.test:8000", session_factory=lambda: sess_405)
    assert r2["ok"] is False
    assert r2["waf_status"] == "blocked_405"
    assert r2["http_status"] == 405

    # 3) 不可达
    sess_err = MagicMock(spec=requests.Session)
    sess_err.headers = {}
    sess_err.post.side_effect = requests.ConnectionError("refused")
    sess_err.get.side_effect = requests.ConnectionError("refused")
    r3 = node_manager.probe_node(node, target_host="https://sports.example.test:8000", session_factory=lambda: sess_err)
    assert r3["ok"] is False
    assert r3["waf_status"] == "unreachable"


def test_http_405_auto_failover(tmp_path, monkeypatch):
    nodes_file = str(tmp_path / "nodes.json")
    monkeypatch.setattr(web_app, "NODES_FILE", nodes_file)
    node_manager.NODE_PROBES.clear()

    node_manager.upsert_node(nodes_file, {
        "id": "backup_east",
        "name": "备用节点",
        "proxy": "http://198.51.100.55:18888",
        "enabled": True,
    })
    ini = _write_student_ini(tmp_path / "cfg", "STU001", proxy="direct")

    class _FakeClient:
        def __init__(self, proxy: str):
            self.proxy = proxy

        def post_json(self, router, body=""):
            if self.proxy == "direct":
                raise HttpStatusException(405, "https://sports.example.test:8000" + router, "405")
            return {"code": 200, "msg": "操作成功", "data": {}}

    class _FakeCtx:
        def __init__(self, proxy: str):
            self.client = _FakeClient(proxy)

    def _fake_from_config(cfg_path, proxy_override=None):
        p = proxy_override if proxy_override is not None else node_manager.read_account_proxy(cfg_path)
        return _FakeCtx(p)

    monkeypatch.setattr(web_app.AccountContext, "from_config", staticmethod(_fake_from_config))

    # 开启自动故障切换：主节点 direct 报 405 -> 自动切换至 backup_east，不篡改原 config.ini
    res = web_app.ensure_real_credentials(str(ini))
    assert res["proxy_override"] == "http://198.51.100.55:18888"
    assert res["node"]["id"] == "backup_east"
    assert res["failover_from"] == "本机直连"
    assert node_manager.read_account_proxy(str(ini)) == "direct"
    assert node_manager.NODE_PROBES["direct"]["waf_status"] == "blocked_405"

    # 只读 API 同样支持 405 自动故障切换
    api_res = web_app._call_with_405_failover(str(ini), lambda c: c.post_json("/run/listXnYearXqByStudentId", ""))
    assert api_res["code"] == 200

    # 关闭自动故障切换：不再切换至备用节点
    node_manager.set_node_settings(nodes_file, auto_failover_405=False)
    res_off = web_app.ensure_real_credentials(str(ini))
    assert "proxy_override" not in res_off
    assert "HTTP 405" in res_off.get("probe_error", "")
    with pytest.raises(HttpStatusException):
        web_app._call_with_405_failover(str(ini), lambda c: c.post_json("/run/listXnYearXqByStudentId", ""))


def test_flask_api_nodes_and_ui_sanitized(tmp_path, monkeypatch):
    cfg_root = tmp_path / "students_cofig"
    nodes_file = str(tmp_path / "nodes.json")
    _write_student_ini(cfg_root, "STU001", proxy="direct")
    _write_student_ini(cfg_root, "STU002", proxy="direct")

    monkeypatch.setitem(web_app.CFG, "config_root", str(cfg_root))
    monkeypatch.setattr(web_app, "NODES_FILE", nodes_file)
    node_manager.NODE_PROBES.clear()

    client = web_app.app.test_client()
    r = client.get("/api/nodes")
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is True
    assert len(data["nodes"]) == 1
    assert len(data["accounts"]) == 2

    # 新增节点
    r2 = client.post("/api/nodes", json={
        "action": "save_node",
        "node": {"id": "n_east", "name": "华东节点", "proxy": "http://198.51.100.88:18888", "enabled": True},
    })
    assert r2.status_code == 200 and r2.get_json()["ok"] is True

    # 分配 STU001 到 n_east
    r3 = client.post("/api/nodes", json={"action": "assign", "student": "STU001", "node_id": "n_east"})
    assert r3.status_code == 200
    accs = {a["student"]: a["node_id"] for a in r3.get_json()["accounts"]}
    assert accs == {"STU001": "n_east", "STU002": "direct"}

    # 检查前端文件包含节点管理入口且默认节点池仅内置本机直连（无硬编码真实代理地址）
    repo_root = Path(__file__).resolve().parent.parent
    default_store = node_manager._default_store()
    assert len(default_store["nodes"]) == 1
    assert default_store["nodes"][0]["id"] == "direct"
    assert default_store["nodes"][0]["proxy"] == "direct"
    html = (repo_root / "web/index.html").read_text(encoding="utf-8")
    assert 'id="tab-nodes"' in html
    assert 'id="pane-nodes"' in html
    assert 'id="nodeAutoFailover"' in html


def test_school_directory_and_login_use_account_node_proxy(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import json as _json
    from tools import getUrl_Id as directory
    from tools.Login import Login

    # 1) fetch_school_directory 必须走 yun_http._new_session(proxy) 而非裸 requests.post
    seen_proxies = []

    def _fake_new_session(proxy=""):
        seen_proxies.append(proxy)
        sess = MagicMock()
        sess.post.return_value = SimpleNamespace(
            status_code=200,
            text=_json.dumps({"code": 200, "data": [
                {"schoolName": "测试学院", "schoolId": "195", "schoolUrl": "https://sports.example.test:8000"}
            ]}),
        )
        return sess

    monkeypatch.setattr(yun_http, "_new_session", _fake_new_session)
    rows = directory.fetch_school_directory(proxy="http://198.51.100.77:18888")
    assert len(rows) == 1
    assert seen_proxies == ["http://198.51.100.77:18888"]

    # 2) Login.main 将账号 config.ini 的 [Yun] proxy 传给 getschool_Url_Id，且目录 405 时自动沿用已配置的 school_host 继续登录
    ini = _write_student_ini(tmp_path, "STU009", proxy="http://198.51.100.77:18888", token="")
    cp = configparser.ConfigParser()
    cp.read(ini, encoding="utf-8")
    cp.set("Yun", "school_id", "195")
    cp.set("Yun", "school_login_url", "appLogin")
    with open(ini, "w", encoding="utf-8") as fh:
        cp.write(fh)

    dir_calls = []

    def _fake_get_school(name, conf_path=None, transport=None, rng=None, proxy=None):
        dir_calls.append(proxy)
        raise HttpStatusException(405, "https://sports.aiyyd.com:9011/api/app/lisshtcool", "405")

    monkeypatch.setattr("tools.Login.getschool_Url_Id", _fake_get_school)

    client_proxies = []

    class _FakeLoginClient:
        def __init__(self, profile, base_url="", transport=None):
            client_proxies.append(profile.proxy)

        def post_json(self, router, body, absolute_url=None, fixed_envelope=False):
            return {"code": 200, "data": {"token": "new_tok_9999"}}

    monkeypatch.setattr("tools.Login.YunClient", _FakeLoginClient)
    monkeypatch.delenv("YUN_PROXY_OVERRIDE", raising=False)

    res = Login.main(str(ini))
    assert res is not None and res[0] == "new_tok_9999"
    assert dir_calls == ["http://198.51.100.77:18888"]
    assert client_proxies == ["http://198.51.100.77:18888"]


def test_do_login_auto_failover_on_405(tmp_path, monkeypatch):
    import base64
    import json as _json
    import subprocess
    from types import SimpleNamespace

    nodes_file = str(tmp_path / "nodes.json")
    monkeypatch.setattr(web_app, "NODES_FILE", nodes_file)
    node_manager.NODE_PROBES.clear()
    node_manager.upsert_node(nodes_file, {
        "id": "backup_east",
        "name": "备用节点",
        "proxy": "http://198.51.100.66:18888",
        "enabled": True,
    })
    ini = _write_student_ini(tmp_path / "cfg", "STU010", proxy="direct", token="")

    seen_overrides = []
    payload = base64.b64encode(_json.dumps(["tok_ok_8888", "dev10", "Phone", "u10", "14"]).encode()).decode()

    def _fake_run(cmd, cwd=None, env=None, capture_output=True, timeout=300):
        ov = (env or {}).get("YUN_PROXY_OVERRIDE")
        seen_overrides.append(ov)
        if ov is None:
            return SimpleNamespace(
                stdout="登录请求失败: HTTP 405 @ https://sports.example.test:8000/login/appLogin\nLOGIN_DATA -\nLOGIN_FAIL\n".encode(),
                stderr=b"",
            )
        return SimpleNamespace(
            stdout=f"LOGIN_DATA {payload}\nLOGIN_OK\nTOKEN tok_***\n".encode(),
            stderr=b"",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)
    res = web_app.do_login(str(ini), save_token=True)
    assert res["ok"] is True
    assert res["saved"] is True
    assert res["failover_from"] == "本机直连"
    assert res["node"]["id"] == "backup_east"
    assert seen_overrides == [None, "http://198.51.100.66:18888"]
    cp = configparser.ConfigParser()
    cp.read(ini, encoding="utf-8")
    assert cp.get("User", "token") == "tok_ok_8888"
    assert cp.get("Yun", "proxy") == "direct"

