# -*- coding: utf-8 -*-
"""多出口节点池管理、账号分流、健康/WAF 探测与 HTTP 405 自动故障切换。

设计约束：
- 节点池配置持久化于 web_data/nodes.json（已纳入 .gitignore，不入库，避免泄露内网/公网 IP）。
- 账号绑定关系以各账号 config.ini 的 [Yun] proxy 字段为唯一真相源，网页端、定时调度器与
  命令行 main.py 行为完全一致，切换节点无需重启服务。
- 含认证凭据的代理 URL 在日志与前端展示中自动脱敏（mask_proxy_url）。
"""
from __future__ import annotations

import concurrent.futures
import configparser
import copy
import json
import os
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import requests

from yun_http import HttpStatusException, mask_proxy_url

NODE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
ALLOWED_PROXY_SCHEMES = ("http", "https", "socks5", "socks5h")
BUILTIN_DIRECT_ID = "direct"

NODES_LOCK = threading.RLock()
NODE_PROBES: Dict[str, Dict[str, Any]] = {}


def _default_direct_node() -> Dict[str, Any]:
    return {
        "id": BUILTIN_DIRECT_ID,
        "name": "本机直连",
        "proxy": "direct",
        "enabled": True,
        "builtin": True,
        "note": "当前服务器默认公网出口",
    }


def _default_store() -> Dict[str, Any]:
    return {
        "auto_failover_405": True,
        "nodes": [_default_direct_node()],
    }


def normalize_proxy(proxy: Optional[str]) -> str:
    """校验并规范化代理配置：空/direct/none/off -> 'direct'，其余校验协议与主机。"""
    p = (proxy or "").strip()
    if not p or p.lower() in ("direct", "none", "off"):
        return "direct"
    if any(ch in p for ch in (" ", "\t", "\r", "\n")):
        raise ValueError("代理地址不能包含空格或换行符")
    parsed = urlparse(p)
    if (parsed.scheme or "").lower() not in ALLOWED_PROXY_SCHEMES:
        raise ValueError(f"不支持的代理协议（仅支持 {', '.join(ALLOWED_PROXY_SCHEMES)}）")
    if not parsed.hostname:
        raise ValueError("代理地址缺少主机名或 IP")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("代理端口格式非法") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("代理端口必须在 1-65535 之间")
    return p


def is_http_405_error(exc_or_msg: Any) -> bool:
    """判断异常或错误文本是否由 HTTP 405（如 WAF 拦截）引起。"""
    if isinstance(exc_or_msg, HttpStatusException):
        return exc_or_msg.status == 405
    text = str(exc_or_msg or "")
    return "HTTP 405" in text or "405 Not Allowed" in text


def _atomic_write_json(path: str, payload: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _normalize_store(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return _default_store()
    auto_failover = bool(raw.get("auto_failover_405", True))
    nodes_in = raw.get("nodes")
    out_nodes: List[Dict[str, Any]] = []
    seen_ids = set()
    has_direct = False
    if isinstance(nodes_in, list):
        for item in nodes_in:
            if not isinstance(item, dict):
                continue
            nid = str(item.get("id") or "").strip()
            if not nid or not NODE_ID_RE.match(nid) or nid in seen_ids:
                continue
            is_builtin = nid == BUILTIN_DIRECT_ID
            try:
                proxy = "direct" if is_builtin else normalize_proxy(item.get("proxy"))
            except ValueError:
                continue
            if not is_builtin and proxy == "direct":
                continue
            name = str(item.get("name") or "").strip() or ("本机直连" if is_builtin else nid)
            node = {
                "id": nid,
                "name": name[:60],
                "proxy": proxy,
                "enabled": bool(item.get("enabled", True)),
                "builtin": is_builtin,
                "note": str(item.get("note") or "").strip()[:200],
            }
            if is_builtin:
                has_direct = True
                out_nodes.insert(0, node)
            else:
                out_nodes.append(node)
            seen_ids.add(nid)
    if not has_direct:
        out_nodes.insert(0, _default_direct_node())
    return {
        "auto_failover_405": auto_failover,
        "nodes": out_nodes,
    }


def load_nodes_store(nodes_file: str) -> Dict[str, Any]:
    with NODES_LOCK:
        if not os.path.isfile(nodes_file):
            return _default_store()
        try:
            with open(nodes_file, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:  # noqa: BLE001
            return _default_store()
        return _normalize_store(raw)


def save_nodes_store(nodes_file: str, store: Dict[str, Any]) -> Dict[str, Any]:
    with NODES_LOCK:
        clean = _normalize_store(store)
        _atomic_write_json(nodes_file, clean)
        return clean


def read_account_proxy(config_path: str) -> str:
    """读取账号 config.ini 中的 [Yun] proxy 并规范化。"""
    if not config_path or not os.path.isfile(config_path):
        return "direct"
    cp = configparser.ConfigParser()
    try:
        cp.read(config_path, encoding="utf-8")
        raw = (cp.get("Yun", "proxy", fallback="") or "").strip()
        return normalize_proxy(raw)
    except Exception:  # noqa: BLE001
        return "direct"


def write_account_proxy(config_path: str, proxy_value: str) -> str:
    """将出口代理写入账号 config.ini 的 [Yun] proxy（保留大小写，原子替换）。"""
    resolved = os.path.abspath(config_path)
    if not os.path.isfile(resolved):
        raise FileNotFoundError(f"配置文件不存在: {resolved}")
    norm = normalize_proxy(proxy_value)
    cp = configparser.ConfigParser()
    cp.optionxform = str  # type: ignore[assignment]
    cp.read(resolved, encoding="utf-8")
    if not cp.has_section("Yun"):
        cp.add_section("Yun")
    cp.set("Yun", "proxy", norm)
    tmp = resolved + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        cp.write(fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, resolved)
    return norm


def match_node_for_proxy(store: Dict[str, Any], proxy_value: str) -> Dict[str, Any]:
    """根据账号当前 proxy 值反查其所属节点（未登记的代理返回自定义占位信息）。"""
    try:
        norm = normalize_proxy(proxy_value)
    except ValueError:
        norm = (proxy_value or "").strip() or "direct"
    for node in store.get("nodes", []):
        if node.get("proxy") == norm:
            return dict(node)
    if norm == "direct":
        return _default_direct_node()
    return {
        "id": "__custom__",
        "name": f"自定义代理 ({mask_proxy_url(norm)})",
        "proxy": norm,
        "enabled": True,
        "builtin": False,
        "custom": True,
        "note": "未在节点池登记的独立代理配置",
    }


def _next_node_id(store: Dict[str, Any]) -> str:
    used = {n["id"] for n in store.get("nodes", [])}
    idx = 1
    while f"node_{idx}" in used:
        idx += 1
    return f"node_{idx}"


def upsert_node(nodes_file: str,
                payload: Dict[str, Any],
                config_paths: Optional[List[str]] = None) -> Dict[str, Any]:
    """新增或更新节点；若现有节点代理地址变化，自动同步绑定该节点的账号配置。"""
    with NODES_LOCK:
        store = load_nodes_store(nodes_file)
        raw_id = str(payload.get("id") or "").strip()
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("节点名称不能为空")
        if len(name) > 60:
            raise ValueError("节点名称长度不能超过 60 个字符")
        note = str(payload.get("note") or "").strip()[:200]
        enabled = bool(payload.get("enabled", True))

        existing = None
        if raw_id:
            if not NODE_ID_RE.match(raw_id):
                raise ValueError("节点 ID 只能包含字母、数字、下划线或连字符（1~40 位）")
            for n in store["nodes"]:
                if n["id"] == raw_id:
                    existing = n
                    break
            nid = raw_id
        else:
            nid = _next_node_id(store)

        is_builtin = nid == BUILTIN_DIRECT_ID
        old_proxy = existing["proxy"] if existing else None

        if is_builtin:
            new_proxy = "direct"
        else:
            raw_proxy = str(payload.get("proxy") or "").strip()
            if existing and raw_proxy == mask_proxy_url(existing["proxy"]):
                new_proxy = existing["proxy"]
            else:
                new_proxy = normalize_proxy(raw_proxy)
                if new_proxy == "direct":
                    raise ValueError("新增代理节点必须填写有效的代理地址（例如 http://127.0.0.1:8888）")
            # 防止两个节点填写完全相同的代理地址
            for n in store["nodes"]:
                if n["id"] != nid and n["proxy"] == new_proxy:
                    raise ValueError(f"代理地址已存在于节点「{n['name']}」")

        node_obj = {
            "id": nid,
            "name": name,
            "proxy": new_proxy,
            "enabled": enabled,
            "builtin": is_builtin,
            "note": note,
        }
        if existing is not None:
            idx = store["nodes"].index(existing)
            store["nodes"][idx] = node_obj
        else:
            store["nodes"].append(node_obj)

        save_nodes_store(nodes_file, store)

        synced = 0
        if old_proxy and old_proxy != new_proxy and config_paths:
            for cfgp in config_paths:
                if read_account_proxy(cfgp) == old_proxy:
                    write_account_proxy(cfgp, new_proxy)
                    synced += 1
        if old_proxy != new_proxy:
            NODE_PROBES.pop(nid, None)

        return {"node": _public_node(node_obj), "synced_accounts": synced}


def delete_node(nodes_file: str,
                node_id: str,
                config_paths: Optional[List[str]] = None) -> Dict[str, Any]:
    """删除自定义节点，并将绑定该节点的账号安全回退至本机直连。"""
    with NODES_LOCK:
        nid = str(node_id or "").strip()
        if nid == BUILTIN_DIRECT_ID:
            raise ValueError("内置本机直连节点不可删除")
        store = load_nodes_store(nodes_file)
        target = None
        for n in store["nodes"]:
            if n["id"] == nid:
                target = n
                break
        if target is None:
            raise KeyError(f"节点不存在: {nid}")
        old_proxy = target["proxy"]
        store["nodes"] = [n for n in store["nodes"] if n["id"] != nid]
        save_nodes_store(nodes_file, store)
        NODE_PROBES.pop(nid, None)

        reset = 0
        if config_paths:
            for cfgp in config_paths:
                if read_account_proxy(cfgp) == old_proxy:
                    write_account_proxy(cfgp, "direct")
                    reset += 1
        return {"deleted": nid, "reset_accounts": reset}


def toggle_node(nodes_file: str, node_id: str, enabled: bool) -> Dict[str, Any]:
    with NODES_LOCK:
        nid = str(node_id or "").strip()
        store = load_nodes_store(nodes_file)
        for n in store["nodes"]:
            if n["id"] == nid:
                n["enabled"] = bool(enabled)
                save_nodes_store(nodes_file, store)
                return _public_node(n)
        raise KeyError(f"节点不存在: {nid}")


def set_node_settings(nodes_file: str, *, auto_failover_405: bool) -> Dict[str, Any]:
    with NODES_LOCK:
        store = load_nodes_store(nodes_file)
        store["auto_failover_405"] = bool(auto_failover_405)
        clean = save_nodes_store(nodes_file, store)
        return {"auto_failover_405": clean["auto_failover_405"]}


def is_auto_failover_enabled(nodes_file: str) -> bool:
    return bool(load_nodes_store(nodes_file).get("auto_failover_405", True))


def assign_account_node(nodes_file: str, config_path: str, node_id: str) -> Dict[str, Any]:
    with NODES_LOCK:
        store = load_nodes_store(nodes_file)
        nid = str(node_id or "").strip()
        target = next((n for n in store["nodes"] if n["id"] == nid), None)
        if target is None:
            raise KeyError(f"目标节点不存在: {nid}")
        write_account_proxy(config_path, target["proxy"])
        return _public_node(target)


def migrate_accounts(nodes_file: str,
                     accounts: List[Dict[str, Any]],
                     from_node_id: str,
                     to_node_id: str) -> Dict[str, Any]:
    """将指定来源节点（或 '*' 表示全部账号）下的账号批量迁移到目标节点。"""
    with NODES_LOCK:
        store = load_nodes_store(nodes_file)
        to_id = str(to_node_id or "").strip()
        from_id = str(from_node_id or "").strip()
        target = next((n for n in store["nodes"] if n["id"] == to_id), None)
        if target is None:
            raise KeyError(f"目标节点不存在: {to_id}")
        if from_id == to_id:
            return {"migrated": 0, "students": [], "to_node": _public_node(target)}
        migrated: List[str] = []
        for acc in accounts:
            cfgp = acc.get("config") or ""
            if not cfgp or not os.path.isfile(cfgp):
                continue
            cur_proxy = read_account_proxy(cfgp)
            cur_node = match_node_for_proxy(store, cur_proxy)
            if from_id == "*" or cur_node["id"] == from_id:
                if cur_proxy != target["proxy"]:
                    write_account_proxy(cfgp, target["proxy"])
                    migrated.append(acc.get("student") or os.path.basename(os.path.dirname(cfgp)))
        return {"migrated": len(migrated), "students": migrated, "to_node": _public_node(target)}


def balance_accounts(nodes_file: str,
                     accounts: List[Dict[str, Any]],
                     *,
                     node_ids: Optional[List[str]] = None,
                     healthy_only: bool = False) -> Dict[str, Any]:
    """按定时任务权重将账号均匀分配到各启用节点（可选仅分配至健康节点）。"""
    with NODES_LOCK:
        store = load_nodes_store(nodes_file)
        if node_ids:
            want = set(node_ids)
            targets = [n for n in store["nodes"] if n["id"] in want and n.get("enabled", True)]
        else:
            targets = [n for n in store["nodes"] if n.get("enabled", True)]

        if healthy_only:
            healthy = []
            for n in targets:
                probe = NODE_PROBES.get(n["id"])
                if probe is None or probe.get("waf_status") == "ok":
                    healthy.append(n)
            targets = healthy

        if not targets:
            raise ValueError("没有可用于均衡分配的启用健康节点")

        valid_accounts = [a for a in accounts if a.get("config") and os.path.isfile(a["config"])]
        # 按定时任务数降序、学号升序做贪心负载均衡
        valid_accounts.sort(key=lambda a: (-int(a.get("schedule_count") or 0), str(a.get("student") or "")))

        loads: Dict[str, List[int]] = {n["id"]: [0, 0] for n in targets}  # [schedule_sum, account_count]
        distribution: Dict[str, int] = {n["id"]: 0 for n in targets}
        changed = 0
        for acc in valid_accounts:
            sc = int(acc.get("schedule_count") or 0)
            if sc > 0:
                best = min(targets, key=lambda n: (loads[n["id"]][0], loads[n["id"]][1], targets.index(n)))
            else:
                best = min(targets, key=lambda n: (loads[n["id"]][1], loads[n["id"]][0], targets.index(n)))
            cfgp = acc["config"]
            if read_account_proxy(cfgp) != best["proxy"]:
                write_account_proxy(cfgp, best["proxy"])
                changed += 1
            loads[best["id"]][0] += sc
            loads[best["id"]][1] += 1
            distribution[best["id"]] += 1

        return {
            "total": len(valid_accounts),
            "changed": changed,
            "targets": [_public_node(n) for n in targets],
            "distribution": distribution,
        }


def _public_node(node: Dict[str, Any]) -> Dict[str, Any]:
    """返回前端展示用节点对象（代理凭据脱敏）。"""
    proxy = node.get("proxy") or "direct"
    masked = mask_proxy_url(proxy)
    return {
        "id": node["id"],
        "name": node["name"],
        "proxy": masked,
        "proxy_display": "本机直连" if proxy == "direct" else masked,
        "enabled": bool(node.get("enabled", True)),
        "builtin": bool(node.get("builtin", False)),
        "note": node.get("note", ""),
    }


def record_node_405(node_id: str, detail: str = "") -> None:
    """运行中实时捕获 HTTP 405 时刷新该节点状态缓存，便于面板即时告警。"""
    if not node_id or node_id == "__custom__":
        return
    with NODES_LOCK:
        prev = dict(NODE_PROBES.get(node_id) or {})
        prev.update({
            "ok": False,
            "waf_status": "blocked_405",
            "waf_label": "被 WAF 拦截 (HTTP 405)",
            "http_status": 405,
            "detail": detail or "运行期探测触发 HTTP 405",
            "checked_at": time.time(),
        })
        NODE_PROBES[node_id] = prev


def record_node_ok(node_id: str) -> None:
    if not node_id or node_id == "__custom__":
        return
    with NODES_LOCK:
        prev = dict(NODE_PROBES.get(node_id) or {})
        prev.update({
            "ok": True,
            "waf_status": "ok",
            "waf_label": "正常 (HTTP 200)",
            "http_status": 200,
            "checked_at": time.time(),
        })
        NODE_PROBES[node_id] = prev


def failover_candidate_nodes(nodes_file: str, failed_proxy: str) -> List[Dict[str, Any]]:
    """返回除当前失败出口外的所有启用备用节点，优先排已知健康节点。"""
    store = load_nodes_store(nodes_file)
    try:
        failed_norm = normalize_proxy(failed_proxy)
    except ValueError:
        failed_norm = (failed_proxy or "").strip()
    cands = [n for n in store["nodes"] if n.get("enabled", True) and n["proxy"] != failed_norm]

    def _rank(node: Dict[str, Any]) -> tuple:
        probe = NODE_PROBES.get(node["id"]) or {}
        st = probe.get("waf_status") or ""
        if st == "ok":
            tier = 0
        elif not st:
            tier = 1
        elif st == "blocked_405":
            tier = 3
        else:
            tier = 2
        return (tier, float(probe.get("latency_ms") or 9999.0))

    cands.sort(key=_rank)
    return cands


def _parse_ipip_text(text: str) -> tuple[str, str]:
    """解析 http://myip.ipip.net 返回的 IP 与归属地文本。"""
    s = (text or "").strip()
    ip_m = re.search(r"([0-9a-fA-F:\.]{7,45})", s)
    ip = ip_m.group(1) if ip_m else ""
    reg_m = re.search(r"来自于[:：]\s*(.+)", s)
    region = reg_m.group(1).strip() if reg_m else ""
    return ip, region


def probe_node(node: Dict[str, Any],
               *,
               target_host: str = "",
               session_factory: Optional[Callable[[], requests.Session]] = None) -> Dict[str, Any]:
    """探测单个节点：检查学校接口 WAF 状态、响应延迟及出口公网 IP/归属地。"""
    sess = session_factory() if session_factory else requests.Session()
    sess.trust_env = False
    proxy = node.get("proxy") or "direct"
    if proxy == "direct":
        sess.proxies = {}
    else:
        sess.proxies = {"http": proxy, "https": proxy}
    sess.headers.update({"User-Agent": "okhttp/4.9.1"})

    result: Dict[str, Any] = {
        "node_id": node["id"],
        "ok": False,
        "waf_status": "unknown",
        "waf_label": "未检测目标",
        "http_status": None,
        "latency_ms": None,
        "egress_ip": "",
        "egress_region": "",
        "detail": "",
        "checked_at": time.time(),
    }

    # 1) 目标学校接口连通性与 WAF 405 探测（只读接口，无副作用）
    host = (target_host or "").strip().rstrip("/")
    if host:
        probe_url = host + "/run/getHomeRunInfo"
        t0 = time.monotonic()
        try:
            resp = sess.post(probe_url, data="", timeout=(4, 6))
            latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
            result["latency_ms"] = latency_ms
            result["http_status"] = resp.status_code
            body = resp.text or ""
            if resp.status_code == 405 or ("errors.aliyun.com" in body and "block_message" in body):
                result["ok"] = False
                result["waf_status"] = "blocked_405"
                result["waf_label"] = "被 WAF 拦截 (HTTP 405)"
                result["detail"] = "出口 IP 触发目标服务器防火墙阻断"
            elif resp.status_code == 200:
                result["ok"] = True
                result["waf_status"] = "ok"
                result["waf_label"] = "正常可达 (HTTP 200)"
                result["detail"] = "通过 WAF 校验"
            else:
                result["ok"] = False
                result["waf_status"] = "http_error"
                result["waf_label"] = f"异常状态 (HTTP {resp.status_code})"
                result["detail"] = f"目标返回 HTTP {resp.status_code}"
        except Exception as exc:  # noqa: BLE001
            result["ok"] = False
            result["waf_status"] = "unreachable"
            result["waf_label"] = "不可达 / 超时"
            result["detail"] = f"{type(exc).__name__}: {str(exc)[:140]}"

    # 2) 出口公网 IP 与归属地探测（非致命，超时跳过）
    try:
        r_ip = sess.get("http://myip.ipip.net", timeout=(3, 4))
        if r_ip.status_code == 200 and r_ip.text:
            ip, region = _parse_ipip_text(r_ip.text)
            result["egress_ip"] = ip
            result["egress_region"] = region
    except Exception:  # noqa: BLE001
        try:
            r_ip2 = sess.get("https://api.ipify.org?format=json", timeout=(3, 4))
            if r_ip2.status_code == 200:
                result["egress_ip"] = str((r_ip2.json() or {}).get("ip") or "")
        except Exception:  # noqa: BLE001
            pass

    if not host:
        if result["egress_ip"]:
            result["ok"] = True
            result["waf_status"] = "ok"
            result["waf_label"] = "出口连通"
        else:
            result["waf_status"] = "unreachable"
            result["waf_label"] = "不可达"

    with NODES_LOCK:
        NODE_PROBES[node["id"]] = copy.deepcopy(result)
    return result


def probe_nodes(nodes_file: str,
                *,
                node_id: str = "",
                target_host: str = "") -> Dict[str, Dict[str, Any]]:
    """并发探测单个或全部节点，并更新内存探针缓存。"""
    store = load_nodes_store(nodes_file)
    nid = str(node_id or "").strip()
    if nid and nid != "*":
        targets = [n for n in store["nodes"] if n["id"] == nid]
        if not targets:
            raise KeyError(f"节点不存在: {nid}")
    else:
        targets = list(store["nodes"])

    results: Dict[str, Dict[str, Any]] = {}
    if len(targets) == 1:
        r = probe_node(targets[0], target_host=target_host)
        results[targets[0]["id"]] = r
        return results

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(targets))) as ex:
        fut_map = {ex.submit(probe_node, n, target_host=target_host): n["id"] for n in targets}
        for fut in concurrent.futures.as_completed(fut_map):
            nid_k = fut_map[fut]
            try:
                results[nid_k] = fut.result()
            except Exception as exc:  # noqa: BLE001
                results[nid_k] = {
                    "node_id": nid_k,
                    "ok": False,
                    "waf_status": "unreachable",
                    "waf_label": "探测异常",
                    "detail": str(exc)[:140],
                    "checked_at": time.time(),
                }
    return results


def build_nodes_overview(nodes_file: str,
                         accounts: List[Dict[str, Any]]) -> Dict[str, Any]:
    """聚合节点池、探针状态与全部账号分配情况，供 /api/nodes 一次返回。"""
    with NODES_LOCK:
        store = load_nodes_store(nodes_file)
        acc_count: Dict[str, int] = {n["id"]: 0 for n in store["nodes"]}
        sch_count: Dict[str, int] = {n["id"]: 0 for n in store["nodes"]}

        acc_rows: List[Dict[str, Any]] = []
        for acc in accounts:
            cfgp = acc.get("config") or ""
            proxy = read_account_proxy(cfgp) if cfgp else "direct"
            matched = match_node_for_proxy(store, proxy)
            nid = matched["id"]
            sc = int(acc.get("schedule_count") or 0)
            if nid in acc_count:
                acc_count[nid] += 1
                sch_count[nid] += sc
            acc_rows.append({
                "student": acc.get("student") or acc.get("name") or "",
                "name": acc.get("name") or "",
                "config": cfgp,
                "school": acc.get("school") or "",
                "host": acc.get("host") or "",
                "token": bool(acc.get("token")),
                "proxy": mask_proxy_url(proxy),
                "node_id": nid,
                "node_name": matched["name"],
                "node_enabled": bool(matched.get("enabled", True)),
                "schedule_count": sc,
            })

        nodes_out: List[Dict[str, Any]] = []
        for n in store["nodes"]:
            pub = _public_node(n)
            pub["account_count"] = acc_count.get(n["id"], 0)
            pub["schedule_count"] = sch_count.get(n["id"], 0)
            pub["last_probe"] = copy.deepcopy(NODE_PROBES.get(n["id"]))
            nodes_out.append(pub)

        return {
            "auto_failover_405": bool(store.get("auto_failover_405", True)),
            "nodes": nodes_out,
            "accounts": acc_rows,
        }
