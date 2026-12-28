# -*- coding: utf-8 -*-
"""Yun2Face JSON API and scheduler. The browser console is hosted from web/."""
from __future__ import annotations

import argparse
import base64
import configparser
import contextlib
import glob
from functools import wraps
import hashlib
import io
import ipaddress
import itertools
import json
import math
import mimetypes
import os
import random
import re
import subprocess
import sys
import threading
import time
import traceback
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
_LIB = os.path.join(HERE, "lib")
# lib/ may contain Windows bundled wheels; only use it on Windows.
if os.name == "nt" and os.path.isdir(_LIB) and _LIB not in sys.path:
    sys.path.append(_LIB)

import console_access as access
import core  # noqa: E402
from config_store import (ConfigConflict, ConfigDataError, edit_config, existing_key,
                          protect_password, runtime_config, save_identity)
from task_storage import atomic_json, atomic_write, staged_file, publish
import face_check  # noqa: E402
import node_manager  # noqa: E402
import task_tools  # noqa: E402
from task_storage import TASK_LOCK, next_history_filename  # noqa: E402,F401
import web_shared as route_web  # noqa: E402
from account_context import AccountContext  # noqa: E402
from yun_http import BusinessException, mask_proxy_url  # noqa: E402
from flask import Flask, jsonify, request  # noqa: E402
from PIL import Image  # noqa: E402
from werkzeug.exceptions import BadRequest, HTTPException  # noqa: E402

CACHE_DIR = os.path.join(HERE, "out", "web_cache")
PHOTO_EXT = (".jpg", ".jpeg", ".png", ".bmp", ".webp")
# 学号/目录名：不含点号，避免出现类似 ".." 的段
NAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff]{1,64}$")
# 文件名：允许点号（扩展名），但显式禁止 "." ".." 与路径分隔符（见 _safe_name）
FILE_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff. ]{1,120}$")
STEM_RE = FILE_RE

# 全局：检测器与文件写入的并发保护（Pillow/cv2 的模块级对象不是线程安全的）
_LOCK = threading.RLock()
_LOG_LOCK = threading.RLock()
SCHEDULE_LOCK = threading.RLock()

CFG = {
    # 云端部署使用项目根目录下的轻量账号资料目录。
    "config_root": os.path.join(HERE, "students_cofig"),
    "photos": os.path.join(HERE, "sutdents_face"),
    "annos": os.path.join(HERE, "students_face_json"),
    # 任务表库：默认指向当前项目的打表目录（--tasks 可改）
    "tasks": os.path.join(HERE, "tasks_fch"),
    "split_count": 10,
    "strides": 0.8,
    # 运行控制台
    "project": HERE,
    # 兼容旧参数，但默认不再依赖外部 Windows 项目目录。
    "projects_root": HERE,
    "project_glob": "students_cofig*",
    "python": "",
    "dry_home": os.path.join(HERE, "dry_run_home.json"),
}

RUN_DATA_DIR = os.path.join(HERE, "web_data", "runs")
SCHEDULES_FILE = os.path.join(RUN_DATA_DIR, "schedules.json")
NODES_FILE = os.path.join(HERE, "web_data", "nodes.json")
ACCOUNT_CONFIG_TEMPLATE = os.path.join(HERE, "deploy", "account-config.example.ini")
_RUN_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
_RUN_DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.json$")
HISTORY_DIR = os.path.join(HERE, "students_history")

TASK_FOLDER_RE = re.compile(r"^tasks_[A-Za-z0-9_\-]{1,32}$")

# ---------------------------------------------------------------- 运行控制台
# 每个 run：{id, argv, proc, lines, status, started, ended, returncode, mode, note}
RUNS: Dict[str, Dict[str, Any]] = {}
_RUN_SEQ = itertools.count(1)
RUN_LINE_CAP = 3000          # 每个 run 保留的最大行数（防内存爆）


def _run_calendar_day(started: Any) -> str:
    """运行开始时间所在的日期（与定时任务同一时区，默认北京时间）。无法解析时返回空串。"""
    if started is None or started == "":
        return ""
    try:
        ts = float(started)
    except (TypeError, ValueError):
        return ""
    if ts != ts:  # NaN
        return ""
    try:
        return datetime.fromtimestamp(ts, SCHEDULE_TZ).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return ""


def _run_store_path(day: str) -> str:
    """每月一文件夹、每天一文件：web_data/runs/YYYY-MM/YYYY-MM-DD.json。"""
    if not day or not _RUN_DAY_RE.match(day + ".json") or not day.startswith(day[:7] + "-"):
        return os.path.join(RUN_DATA_DIR, "unknown", "unknown.json")
    return os.path.join(RUN_DATA_DIR, day[:7], day + ".json")


def _read_run_file(path: str, *, legacy: bool = False) -> Dict[str, Any] | None:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return None
    try:
        records = json.loads(raw)
    except json.JSONDecodeError:
        if not legacy:
            raise ValueError(f"运行日志 JSON 损坏: {path}") from None
        try:
            # 旧版本有时会在完整 JSON 对象后留下尾部残片。
            records, _ = json.JSONDecoder().raw_decode(raw.lstrip())
        except json.JSONDecodeError as exc:
            raise ValueError(f"旧运行日志 JSON 损坏: {path}") from exc
    if not isinstance(records, dict) or any(not isinstance(record, dict) for record in records.values()):
        raise ValueError(f"运行日志格式无效: {path}")
    return records


def _write_run_file(path: str, records: Dict[str, Any]) -> None:
    atomic_json(path, records)


def _iter_run_store_files() -> List[str]:
    root = RUN_DATA_DIR
    try:
        with os.scandir(root) as entries:
            directories = sorted(entry.name for entry in entries if entry.is_dir())
    except FileNotFoundError:
        return []
    found: List[str] = []
    if "unknown" in directories:
        found.append(_run_store_path(""))
    for month in directories:
        if not _RUN_MONTH_RE.match(month):
            continue
        mdir = os.path.join(root, month)
        for name in sorted(os.listdir(mdir)):
            matched = _RUN_DAY_RE.match(name)
            if not matched or not matched.group(1).startswith(month + "-"):
                continue
            found.append(os.path.join(mdir, name))
    return found


def _remove_empty_run_dir(path: str) -> None:
    """只删除跑完后变空的月份目录或 unknown 目录，不动 web_data/runs 本身。"""
    root = os.path.normcase(os.path.abspath(RUN_DATA_DIR))
    cur = os.path.normcase(os.path.abspath(path))
    if cur == root or not cur.startswith(root + os.sep):
        return
    try:
        if os.path.isdir(path) and not os.listdir(path):
            os.rmdir(path)
    except OSError:
        pass


def _run_record(run: Dict[str, Any]) -> Dict[str, Any]:
    record = {k: v for k, v in run.items() if k not in {"proc", "_store_path"}}
    with _LOG_LOCK:
        lines = run.get("lines") or []
        record["line_offset"] = run.get("line_offset", 0) + max(0, len(lines) - RUN_LINE_CAP)
        record["lines"] = lines[-RUN_LINE_CAP:]
    return record


def _persist_run(run: Dict[str, Any]) -> None:
    """首次写入按开始日期归档，之后始终更新同一个文件。"""
    with _LOCK:
        rid = run["id"]
        if RUNS.get(rid) is not run:
            return
        path = run.get("_store_path") or _run_store_path(_run_calendar_day(run.get("started")))
        records = _read_run_file(path) or {}
        records[rid] = _run_record(run)
        _write_run_file(path, records)
        run["_store_path"] = path


def _restore_run(rid: str, record: Dict[str, Any], path: str) -> Dict[str, Any]:
    record = dict(record)
    record["id"] = rid
    record["proc"] = None
    record["_store_path"] = path
    record["lines"] = list(record.get("lines") or [])[-RUN_LINE_CAP:]
    if record.get("status") == "running":
        record["status"] = "stopped"
        record["verdict"] = "网页服务重启时中断"
    return record


def _migrate_legacy_runs_file(records_by_path: Dict[str, Dict[str, Any]],
                              paths_by_id: Dict[str, str]) -> None:
    """已有一致的日文件可用于重试，全部写入成功后才删除旧文件。"""
    legacy = os.path.join(RUN_DATA_DIR, "runs.json")
    records = _read_run_file(legacy, legacy=True)
    if records is None:
        return
    buckets: Dict[str, Dict[str, Any]] = {}
    for rid, record in records.items():
        existing_path = paths_by_id.get(rid)
        if existing_path is not None:
            if records_by_path[existing_path][rid] != record:
                raise ValueError(f"运行日志迁移冲突: {rid} 同时存在于 {legacy} 和 {existing_path}")
            continue
        day = _run_calendar_day(record.get("started"))
        path = _run_store_path(day)
        buckets.setdefault(path, {})[rid] = record
    for path, items in buckets.items():
        merged = {**records_by_path.get(path, {}), **items}
        _write_run_file(path, merged)
        records_by_path[path] = merged
    os.remove(legacy)


def _load_persisted_runs() -> None:
    global _RUN_SEQ
    with _LOCK:
        records_by_path = {path: _read_run_file(path) or {} for path in _iter_run_store_files()}
        paths_by_id: Dict[str, str] = {}
        for path, records in records_by_path.items():
            for rid in records:
                if rid in paths_by_id:
                    raise ValueError(f"运行编号 {rid} 重复: {paths_by_id[rid]} 和 {path}")
                paths_by_id[rid] = path
        _migrate_legacy_runs_file(records_by_path, paths_by_id)
        loaded = {rid: _restore_run(rid, record, path)
                  for path, records in records_by_path.items()
                  for rid, record in records.items()}
        RUNS.update(loaded)
        nums = [int(rid[1:]) for rid in RUNS if re.fullmatch(r"r[0-9]+", rid)]
        _RUN_SEQ = itertools.count(max(nums, default=0) + 1)


def clear_finished_runs() -> None:
    """删掉已经结束的实例；仍在运行的留在对应日期文件里。"""
    with _LOCK:
        finished_by_path: Dict[str, List[str]] = {}
        for rid, run in RUNS.items():
            if run.get("status") != "running":
                path = run.get("_store_path") or _run_store_path(_run_calendar_day(run.get("started")))
                finished_by_path.setdefault(path, []).append(rid)
        for path, finished_ids in finished_by_path.items():
            records = _read_run_file(path) or {}
            for rid in finished_ids:
                records.pop(rid, None)
            if records:
                _write_run_file(path, records)
            else:
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
                _remove_empty_run_dir(os.path.dirname(path))
            for rid in finished_ids:
                RUNS.pop(rid)


def _mask_line(line: str) -> str:
    """日志脱敏：token / sign / 代理凭据之类的值不原样显示。"""
    line = "\n".join(part for part in line.split("\n") if "LOGIN_DATA" not in part)
    line = re.sub(r'(?i)("?token"?\s*[:=]\s*")([^"]{4,})(")',
                  lambda m: m.group(1) + m.group(2)[:4] + "***" + m.group(3), line)
    line = re.sub(r"(?i)(token为[:：]\s*)(\S{4})\S*", r"\1\2***", line)
    line = re.sub(r"(?i)((?:https?|socks5h?)://[^:/\s@]+):[^@\s/]+@", r"\1:***@", line)
    return line


def _save_run_status(run):
    try:
        _persist_run(run)
    except Exception:
        run["warning"] = "运行记录保存失败，请核对当前进程，勿重复启动"
        app.logger.exception("运行 %s 的记录保存失败", run["id"])


def _trim_lines(run):
    excess = len(run["lines"]) - RUN_LINE_CAP
    if excess > 0:
        run["line_offset"] = run.get("line_offset", 0) + excess
        del run["lines"][:excess]


def _reader(run_id: str, stream) -> None:
    with stream:
        run = RUNS.get(run_id)
        if run is None:
            return
        try:
            for raw in iter(stream.readline, b""):
                text = raw.decode("utf-8", "replace").rstrip("\r\n")
                lines = [_mask_line(piece) for piece in text.split("\r") if piece.strip()]
                with _LOG_LOCK:
                    run["lines"].extend(lines)
                    if len(run["lines"]) > RUN_LINE_CAP * 2:
                        _trim_lines(run)
        except Exception as exc:
            with _LOG_LOCK:
                run["lines"].append(f"[读输出异常] {type(exc).__name__}: {exc}")
        finally:
            with _LOG_LOCK:
                _trim_lines(run)


def _run_outcome(rc: int, lines: List[str], *, stopped_by_user: bool = False) -> tuple[str, str]:
    """按退出码和 CLI 的终止日志归因，不把通用失败标记当作网络故障。"""
    if stopped_by_user:
        return "stopped", "用户手动停止"

    stops = {
        "[dry-run 停止门]": "离线演练停止：任务要求人脸核验，未提供人脸源",
        "[业务拒绝]": "服务端明确拒绝了本次请求，具体原因见运行输出",
        "[人脸停止]": "人脸核验未确认，运行已停止",
        "[停止]": "运行按策略停止，具体原因见运行输出",
    }
    unknown_prefix = "[失败] 请求结果可能未定（状态未知）"
    for index in range(len(lines) - 1, -1, -1):
        line = lines[index]
        marker, bracket, detail = line.partition("]")
        marker += bracket
        detail = detail.lstrip()
        if marker in stops:
            return "stopped", stops[marker]
        if marker != "[失败]":
            continue
        if line.startswith(unknown_prefix):
            continue  # 这是处置提示，具体错误在上一行。
        if detail.startswith(("照片源预检失败", "照片源文件不存在")):
            return "failed", "人脸照片未通过本地预检，详见运行输出"
        if detail.startswith(("视频源预检失败", "视频源文件不存在")):
            return "failed", "视频未通过本地预检，详见运行输出"
        if index + 1 < len(lines) and lines[index + 1].startswith(unknown_prefix):
            if detail.startswith("HTTP -1 @ "):
                return "failed", "网络传输失败，请求结果未确认；请先查记录，勿直接重试"
            http = re.match(r"HTTP ([1-5]\d{2}) @ ", detail)
            if http:
                return "failed", f"收到 HTTP {http[1]}，请求结果未确认；请先查记录"
            if detail:
                return "failed", "响应无法解析或内容不符合预期；请先查记录，勿直接重试"
        return "failed", "运行报错，具体原因见运行输出中的 [失败] 日志"

    if rc == 0:
        if any(line.startswith("[dry-run 完成]") for line in lines):
            return "done", "离线演练完成（未验证服务端结果）"
        return "done", "正常结束"

    # 预检和导入可能在 CLI 的异常处理范围之外，查看最后一段 Traceback。
    for line in reversed(lines):
        if line == "Traceback (most recent call last):":
            return "failed", "脚本发生未处理异常，详见运行输出末尾的 Traceback"
        if line.startswith("FileNotFoundError: 没有可用的 JSON 任务表"):
            return "failed", "未找到可用的 JSON 任务表"
        if line.startswith("FileNotFoundError: 配置文件不存在"):
            return "failed", "未找到运行配置文件"
        if line.startswith("ModuleNotFoundError: "):
            return "failed", "当前 Python 环境缺少依赖，模块名见运行输出"

    if any(line.startswith(unknown_prefix) for line in lines):
        return "failed", "请求结果未确认，日志未保留具体错误；请先查记录"
    return "failed", f"进程异常退出（退出码 {rc}），日志未指出具体原因"


def _watcher(run_id: str, reader=None) -> None:
    """后台线程：等进程结束，判定结果。"""
    run = RUNS.get(run_id)
    if run is None:
        return
    proc = run["proc"]
    rc = proc.wait()
    if reader is not None:
        reader.join()
    run["returncode"] = rc
    run["ended"] = time.time()
    tail_lines = run["lines"][-40:]
    status, verdict = _run_outcome(rc, tail_lines, stopped_by_user=bool(run.get("stopped_by_user")))
    run.update(status=status, verdict=verdict)
    try:
        if run.get("mode") != "dry" and run.get("node_id"):
            if node_manager.is_http_405_error("\n".join(tail_lines)):
                node_manager.record_node_405(run["node_id"], "运行日志捕获 HTTP 405")
            elif run["status"] == "done":
                node_manager.record_node_ok(run["node_id"])
    finally:
        _save_run_status(run)
        _cleanup_task_pick(run.get("pick_dir"))


def _python_exe() -> str:
    exe = CFG.get("python") or sys.executable
    return exe


def _main_argv(opts: Dict[str, Any]) -> List[str]:
    """把前端选项翻译成 main.py 的参数。绝不产生需要交互输入的命令行。

    账号使用独立配置和共享主程序。人脸源用「学号 + 文件名」表达。
    """
    # 代码和任务表统一来自主项目，账号目录只提供 config.ini 与人脸素材。
    proj = os.path.abspath(CFG["project"])
    argv = [_python_exe(), "-X", "utf8", os.path.join(proj, "main.py")]
    argv += ["-f", os.path.abspath(opts["config"])]
    if opts.get("mode") != "real":
        argv += ["--dry-run", "--dry-home", os.path.abspath(CFG["dry_home"])]
    else:
        argv += ["-a"]
    if opts.get("task_dir"):
        argv += ["-t", os.path.abspath(opts["task_dir"])]
    if opts.get("drift"):
        argv += ["-d"]

    stu = opts.get("face_student")
    if stu:
        stu = _safe_name(stu)
        photo = photo_path(stu, opts["face_photo"])            # 已含白名单校验
        if not os.path.isfile(photo):
            raise ValueError(f"人脸照片不存在: {photo}")
        argv += ["--face-photo", photo]
        stem = _safe_name(opts.get("face_stem") or "", STEM_RE)
        det = anno_path(stu, stem)
        if not os.path.isfile(det):
            raise ValueError(f"该照片还没有标注文件: {det}（先在『人脸素材』页生成标注）")
        argv += ["--face-detection", det]

    if opts.get("mode") == "real":
        argv += ["--login-retries", "2", "--login-retry-delay", "3"]
        if opts.get("save_token", True) is True:  # Old plans predate the checkbox.
            argv.append("--reauth-save-token")
    return argv


def _task_pick_dir(run_id: str) -> str:
    """单表运行的临时目录：只放本次选中的那张任务表。"""
    return os.path.join(HERE, "out", "task_pick", str(run_id))


def _cleanup_task_pick(pick_dir: Optional[str]) -> None:
    if not pick_dir:
        return
    import shutil
    shutil.rmtree(pick_dir, ignore_errors=True)


def _task_file_group(path: str, groups_map: Optional[Dict[str, str]] = None) -> str:
    """判定指定任务表文件的手动组别（'male' 男组 / 'female' 女组 / '' 未分组）。"""
    fname = os.path.basename(path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict):
            return task_tools.get_task_group(d, filename=fname, groups_map=groups_map)
    except Exception:
        pass
    return task_tools.get_task_group({}, filename=fname, groups_map=groups_map)


def list_group_tasks(proj: str, folder: str, group: str) -> List[str]:
    """列出指定项目与任务表目录下属于目标组别（male/female）的所有任务表文件名。"""
    norm_group = task_tools.normalize_task_group(group)
    if not norm_group:
        raise ValueError(f"非法任务表组别: {group!r}")
    if not folder or not TASK_FOLDER_RE.match(folder):
        raise ValueError(f"非法任务表目录名: {folder!r}")
    tdir = os.path.abspath(os.path.join(proj, folder))
    if os.path.commonpath([tdir, proj]) != proj:
        raise ValueError(f"任务表目录越出项目范围: {folder!r}")
    if not os.path.isdir(tdir):
        raise ValueError(f"任务表目录不存在: {tdir}")
    gmap = task_tools.load_task_groups_map()
    names = sorted(f for f in os.listdir(tdir) if f.lower().endswith(".json"))
    return [f for f in names if _task_file_group(os.path.join(tdir, f), gmap) == norm_group]


def pick_random_group_task(proj: str, folder: str, group: str, rng=None) -> tuple[str, List[str]]:
    """从指定组别（男组/女组）的任务表中随机抽取一张表，返回 (chosen_file, group_files)。"""
    norm_group = task_tools.normalize_task_group(group)
    if not norm_group:
        raise ValueError(f"非法任务表组别: {group!r}")
    group_files = list_group_tasks(proj, folder, norm_group)
    if not group_files:
        label = task_tools.task_group_label(norm_group)
        raise ValueError(f"任务表目录 {folder} 中暂未手动分配属于『{label}』的任务表，请先在「跑步任务」页进行设置")
    chooser = rng if rng is not None else random
    return chooser.choice(group_files), group_files


def _prepare_task_dir(proj: str, folder: str, want: str, run_id: str, group: str = ""):
    """解析传给 -t 的任务表目录，返回 (task_dir, note, pick_dir)。

    main.py 在 -a 下会对 `-t` 目录里的 json 做 random.choice。因此**指定单表时
    不能直接把整个 tasks_* 目录传进去**，否则实际跑的可能是别的表。做法：
    把选中的表复制到一个只含它的临时目录，再把 -t 指向那里。
    若指定了组别（group='male'|'female' 或 want 为组别名），则先在该组别内随机抽取一张表再锁定。
    """
    if not folder:
        return "", "", None
    if not TASK_FOLDER_RE.match(folder):
        raise ValueError(f"非法任务表目录名: {folder!r}")
    tdir = os.path.abspath(os.path.join(proj, folder))
    if os.path.commonpath([tdir, proj]) != proj:
        raise ValueError(f"任务表目录越出项目范围: {folder!r}")
    if not os.path.isdir(tdir):
        raise ValueError(f"任务表目录不存在: {tdir}")
    names = sorted(f for f in os.listdir(tdir) if f.lower().endswith(".json"))
    if not names:
        raise ValueError(f"任务表目录里没有 json: {tdir}")

    norm_group = task_tools.normalize_task_group(group)
    if not norm_group and want and want not in names:
        norm_group = task_tools.normalize_task_group(want)
        if norm_group:
            want = ""

    group_note = ""
    if norm_group and not want:
        want, group_files = pick_random_group_task(proj, folder, norm_group)
        label = task_tools.task_group_label(norm_group)
        group_note = f"已从{label}随机抽取任务表 {want}（组内共 {len(group_files)} 张候选表）"

    if not want:
        note = f"目录内有 {len(names)} 个表，项目将随机挑选" if len(names) > 1 else ""
        return tdir, note, None
    if want not in names:
        raise ValueError(f"该目录里没有 {want}（现有: {names}）")
    if len(names) == 1 and not norm_group:
        return tdir, group_note, None

    import shutil
    pick_dir = _task_pick_dir(run_id)
    os.makedirs(pick_dir, exist_ok=True)
    for old in os.listdir(pick_dir):          # run_id 唯一，正常不会有残留
        os.remove(os.path.join(pick_dir, old))
    src = os.path.join(tdir, want)
    dst = os.path.join(pick_dir, want)

    effective_group = norm_group or _task_file_group(src)
    if effective_group in ("male", "female"):
        try:
            r = task_tools.randomize_task(src, dst, group=effective_group)
            d = r.get("data", {})
            m = d.get("recordMileage")
            p = d.get("recodePace")
            c = d.get("recodeCadence")
            grp_name = task_tools.task_group_label(effective_group)
            prefix = group_note + "；" if group_note else f"已选定{grp_name}任务表 {want}；"
            lock_note = f"{prefix}随机化后指标（里程 {m}km，配速 {p}min/km，平均步频 {c}步/min）"
            return pick_dir, lock_note, pick_dir
        except Exception:
            shutil.copyfile(src, dst)
    else:
        shutil.copyfile(src, dst)

    if os.path.getsize(src) != os.path.getsize(dst):
        _cleanup_task_pick(pick_dir)
        raise ValueError(f"任务表复制校验失败: {src} → {dst}")
    lock_note = group_note or f"已锁定任务表 {want}（单表目录，项目不会随机换表）"
    return pick_dir, lock_note, pick_dir


def start_run(opts: Dict[str, Any]) -> Dict[str, Any]:
    """启动一个 main.py 实例。

    - 仅允许受管账号配置，使用主项目共享任务表目录。
    - **指定 task_group 时从对应组别（男组/女组）中随机抽取一张表并复制到单表目录**。
    - **指定 task_file 时把该表复制到单表目录再 -t**，避免 main.py 随机换表。
    - 未指定 task_file 时按项目自身行为从目录里随机挑一张，并在 note 里如实说明。
    """
    import subprocess

    with _LOCK:
        opts = access.bind_account(opts, CFG["config_root"], _safe_name)
        opts.setdefault("mode", "dry")
        if opts["mode"] == "real" and any(
                run.get("status") == "running" and run.get("mode") == "real" and
                (run.get("student") == opts["student"] or
                 os.path.normcase(run.get("config") or "") == os.path.normcase(opts["config"]))
                for run in RUNS.values()):
            raise ValueError("该学号已有真实任务运行中，未重复启动")
        account_dir = opts["project"]
        proj = os.path.abspath(CFG["project"])
        if not os.path.isfile(os.path.join(proj, "main.py")):
            raise ValueError(f"主项目目录里没有 main.py: {proj}")
        cfgp = os.path.abspath(opts["config"])
        if not os.path.isfile(cfgp):
            raise ValueError(f"配置文件不存在: {cfgp}")
        notes = []
        store = node_manager.load_nodes_store(NODES_FILE)
        primary_proxy = node_manager.read_account_proxy(cfgp)
        active_node = node_manager.match_node_for_proxy(store, primary_proxy)
        identity = None
        proxy_override: Optional[str] = None
        failover_from = ""
        if opts.get("mode") == "real":
            renewal = ensure_real_credentials(cfgp, save_token=opts.get("save_token", True) is True)
            if renewal.get("probe_error"):
                raise ValueError("凭据预检未完成，未启动任务：" + renewal["probe_error"])
            identity = renewal.pop("identity", None)
            if renewal.get("node"):
                active_node = renewal["node"]
            if renewal.get("proxy_override"):
                proxy_override = renewal["proxy_override"]
            if renewal.get("failover_from"):
                failover_from = str(renewal["failover_from"])
                notes.append(f"节点「{failover_from}」触发 HTTP 405，已自动故障切换至「{active_node['name']}」")
            else:
                notes.append(f"出口节点：{active_node['name']}")
            if renewal.get("renewed"):
                notes.append("已自动续期凭据；" + str(renewal.get("reason", "")))
        else:
            notes.append(f"配置节点：{active_node['name']}（离线演练不发网络）")

        # 先分配 run_id（单表临时目录要用它），校验失败时只浪费一个编号。
        run_id = f"r{next(_RUN_SEQ)}"
        folder = (opts.get("task_folder") or "").strip()
        raw_file = str(opts.get("task_file") or "").strip()
        norm_group = task_tools.normalize_task_group(opts.get("task_group"))
        if not norm_group and raw_file and task_tools.normalize_task_group(raw_file):
            norm_group = task_tools.normalize_task_group(raw_file)
            raw_file = ""
        if norm_group and folder and not raw_file:
            raw_file, group_files = pick_random_group_task(proj, folder, norm_group)
            notes.append(f"已从{task_tools.task_group_label(norm_group)}随机抽取任务表 {raw_file}（组内共 {len(group_files)} 张）")
        elif norm_group and raw_file and opts.get("_picked_from_group"):
            notes.append(f"已从{task_tools.task_group_label(norm_group)}随机抽取任务表 {raw_file}")

        task_dir, task_note, pick_dir = _prepare_task_dir(
            proj, folder, raw_file, run_id, group=norm_group)
        if task_note:
            notes.append(task_note)

        effective_task_file = raw_file or opts.get("task_file")
        try:
            argv = _main_argv(dict(opts, task_dir=task_dir, task_file=effective_task_file))
        except Exception:
            _cleanup_task_pick(pick_dir)
            raise

        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"          # 否则日志会攒到进程结束才出来
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("PYTHONPATH", None)            # 用项目自己的环境，别混入本工具的 lib
        if proxy_override is not None:
            env["YUN_PROXY_OVERRIDE"] = proxy_override
        else:
            env.pop("YUN_PROXY_OVERRIDE", None)
        try:
            if identity:
                argv.append("--identity-stdin")
            proc = subprocess.Popen(
                argv, cwd=proj, env=env, stdin=subprocess.PIPE if identity else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=-1 if identity else 0)
            if identity:
                try:
                    with contextlib.closing(proc.stdin) as channel:
                        data = json.dumps(identity).encode("utf8")
                        if channel.write(data) != len(data):
                            raise OSError("临时凭据传递失败")
                except Exception:
                    proc.kill()
                    proc.wait()
                    proc.stdout.close()
                    raise
        except Exception:
            _cleanup_task_pick(pick_dir)
            raise
        note = "；".join(x for x in notes if x)
        RUNS[run_id] = {
            "id": run_id, "argv": argv, "proc": proc, "lines": [],
            "status": "running", "started": time.time(), "ended": None,
            "returncode": None, "mode": opts["mode"],
            "task_file": effective_task_file, "task_group": norm_group or None,
            "task_folder": folder,
            "config": cfgp, "project": os.path.basename(account_dir),
            "student": opts.get("student") or "",
            "face_student": opts.get("face_student") or "",
            "account_dir": account_dir,
            "node_id": active_node.get("id", "direct"),
            "node_name": active_node.get("name", "本机直连"),
            "failover_from": failover_from,
            "note": note, "verdict": "", "pick_dir": pick_dir,
        }
        run = RUNS[run_id]
        try:
            reader = threading.Thread(target=_reader, args=(run_id, proc.stdout), daemon=True)
            reader.start()
            threading.Thread(target=_watcher, args=(run_id, reader), daemon=True).start()
        except (OSError, RuntimeError):
            # Popen already succeeded. Never report a retryable launch failure.
            run["warning"] = "进程监控启动失败，已请求终止，请确认进程状态"
            app.logger.exception("启动监控线程失败")
            try:
                proc.kill()
                proc.wait(timeout=5)
                run.update(status="failed", verdict="进程监控未启动，已终止本次运行",
                           ended=time.time(), returncode=proc.returncode)
                _cleanup_task_pick(pick_dir)
            except (OSError, subprocess.TimeoutExpired):
                app.logger.exception("无法确认进程已终止")
        _save_run_status(run)
        return {"id": run_id, "argv": argv, "note": note, "warning": run.get("warning", ""),
                "task_file": effective_task_file, "task_group": norm_group or None,
                "node_id": active_node.get("id", "direct"),
                "node_name": active_node.get("name", "本机直连"),
                "failover_from": failover_from}


def run_view(run_id: str, since: int = 0) -> Dict[str, Any]:
    run = RUNS.get(run_id)
    if run is None:
        raise FileNotFoundError(f"没有这个运行: {run_id}")
    with _LOG_LOCK:
        offset = run.get("line_offset", 0)
        total = offset + len(run["lines"])
        start = max(offset, since) if since <= total else offset
        lines = run["lines"][start - offset:]
        status = run["status"]
    return {"id": run_id, "status": status, "verdict": run.get("verdict", ""),
            "returncode": run["returncode"], "mode": run["mode"],
            "task_file": run.get("task_file"), "task_group": run.get("task_group"),
            "task_folder": run.get("task_folder"),
            "project": run.get("project"), "config": run.get("config"),
            "node_id": run.get("node_id", ""), "node_name": run.get("node_name", ""),
            "failover_from": run.get("failover_from", ""),
            "started": run["started"], "ended": run["ended"],
            "elapsed": round((run["ended"] or time.time()) - run["started"], 1),
            "total_lines": total, "since": start, "warning": run.get("warning", ""),
            "lines": lines, "argv": " ".join(run["argv"])}


def stop_run(run_id: str, force: bool = False) -> Dict[str, Any]:
    run = RUNS.get(run_id)
    if run is None:
        raise FileNotFoundError(f"没有这个运行: {run_id}")
    proc = run["proc"]
    run["stopped_by_user"] = True
    if proc is None:
        run["status"] = "stopped"
        _persist_run(run)
        return {"id": run_id, "status": "stopped"}
    if proc.poll() is None:
        if force:
            proc.kill()
        else:
            proc.terminate()
        # 给 5 秒优雅退出，超时再强杀
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()
    return {"id": run_id, "status": RUNS[run_id]["status"]}


def list_runs() -> List[Dict[str, Any]]:
    out = []
    for rid, run in list(RUNS.items()):
        out.append({"id": rid, "status": run["status"], "verdict": run.get("verdict", ""),
                    "warning": run.get("warning", ""),
                    "mode": run["mode"], "task_file": run.get("task_file"),
                    "task_group": run.get("task_group"),
                    "task_folder": run.get("task_folder"),
                    "project": run.get("project"), "config": run.get("config"),
                    "node_id": run.get("node_id", ""),
                    "node_name": run.get("node_name", ""),
                    "failover_from": run.get("failover_from", ""),
                    "note": run.get("note", ""),
                    # 实例列表要显示"运行开始时间"：老记录可能没有 started 字段，
                    # 用 .get 兼容，前端把 None 显示成 "—"。
                    "started": run.get("started"), "ended": run.get("ended"),
                    # 前端用当前定时时区分组。历史记录的归档路径在首次写入后固定。
                    "day": _run_calendar_day(run.get("started")),
                    "elapsed": round((run.get("ended") or time.time()) -
                                     (run.get("started") or time.time()), 1),
                    "lines": len(run["lines"]), "returncode": run["returncode"]})
    out.sort(key=lambda r: r["id"], reverse=True)
    return out


SCHEDULES: Dict[str, Dict[str, Any]] = {}
_SCHEDULE_SEQ = itertools.count(1)
# 定时任务错过计划时间后的宽限：只有晚到 15 分钟内才补跑；更晚（服务停机/任务停用
# 期间错过的）直接跳过并顺延到下一次，避免凌晨/重启后把过期真实任务全补跑一遍。
SCHEDULE_GRACE_SEC = 15 * 60
SCHEDULE_RETRY_SEC = 5 * 60
# 同一轮有多个任务到点时，相邻启动之间留几秒，降低并发登录/建记录的冲击。
SCHEDULE_STAGGER_SEC = 3.0
# 定时任务固定按“北京时间（UTC+8）”解释，**不跟随服务器本地时区**。
# 云服务器/容器默认常常是 UTC：如果直接用服务器本地时间，设 07:10 会在北京时间
# 15:10 触发、19:20 会在次日 03:20 触发，必然被学校服务端以"不在跑步时间"拒绝。
# 需要别的时区时用环境变量 YUN_SCHEDULE_TZ_OFFSET_MIN（分钟，东八区=480）覆盖。
def _schedule_tz_offset_minutes() -> int:
    try:
        value = int(os.environ.get("YUN_SCHEDULE_TZ_OFFSET_MIN", "480"))
    except (TypeError, ValueError):
        value = 480
    return value if -12 * 60 <= value <= 14 * 60 else 480


SCHEDULE_TZ_OFFSET_MIN = _schedule_tz_offset_minutes()
SCHEDULE_TZ = timezone(timedelta(minutes=SCHEDULE_TZ_OFFSET_MIN))


def schedule_timezone_info() -> Dict[str, Any]:
    """定时时区信息（供页面显示，避免“下次时间”与服务器时区不一致的困惑）。"""
    total = SCHEDULE_TZ_OFFSET_MIN
    sign = "+" if total >= 0 else "-"
    hh, mm = divmod(abs(total), 60)
    server = datetime.now().astimezone().utcoffset() or timedelta(0)
    server_min = int(server.total_seconds() // 60)
    server_sign = "+" if server_min >= 0 else "-"
    s_hh, s_mm = divmod(abs(server_min), 60)
    return {
        "offset_minutes": total,
        "label": f"UTC{sign}{hh:02d}:{mm:02d}",
        "server_offset_minutes": server_min,
        "server_label": f"UTC{server_sign}{s_hh:02d}:{s_mm:02d}",
        "matches_server": server_min == total,
    }


def _persist_schedules(snapshot: Optional[Dict[str, Any]] = None) -> None:
    """在统一调度锁内安全落盘；同目录替换保证读者看不到半写文件。"""
    with SCHEDULE_LOCK:
        if app.config.get("SCHEDULE_STORE_ERROR"):
            raise ValueError(app.config["SCHEDULE_STORE_ERROR"])
        atomic_json(SCHEDULES_FILE, SCHEDULES if snapshot is None else snapshot)


def _load_schedules() -> None:
    global _SCHEDULE_SEQ
    with SCHEDULE_LOCK:
        if not os.path.isfile(SCHEDULES_FILE):
            return
        with open(SCHEDULES_FILE, encoding="utf-8") as fh:
            loaded = json.load(fh)
        if not isinstance(loaded, dict):
            raise ValueError("定时任务存储损坏，未加载或写入")
        now = time.time()
        changed = False
        for sid, item in loaded.items():
            if not isinstance(item, dict) or item.get("id") != sid:
                raise ValueError(f"定时任务 {sid} 结构无效")
            options = _clean_schedule_options(item.get("options"))
            options.setdefault("mode", "dry")
            if options != item.get("options"):
                item["options"] = options
                changed = True
            if not isinstance(item.get("dispatch_pending", False), bool):
                raise ValueError("定时任务预约状态无效")
            if type(item.get("skipped_count", 0)) is not int or item.get("skipped_count", 0) < 0:
                raise ValueError("定时任务跳过次数无效")
            if not isinstance(item.get("enabled", True), bool):
                raise ValueError(f"定时任务 {sid} 启用状态无效")
            if item.get("last_run") is not None and not isinstance(item["last_run"], str):
                raise ValueError("定时任务运行编号无效")
            for key in ("created", "next_run", "retry_at"):
                if key == "created" and key in item and item[key] is None:
                    raise ValueError("任务创建时间为空")
                if key in item and item[key] is not None:
                    if isinstance(item[key], bool):
                        raise ValueError("定时任务时间不能为布尔值")
                    try:
                        stamp = float(item[key])
                    except (TypeError, ValueError, OverflowError) as exc:
                        raise ValueError("定时任务时间格式无效") from exc
                    if not math.isfinite(stamp):
                        raise ValueError(f"定时任务 {sid} 的时间无效")
                    item[key] = stamp
            if "time_of_day" not in item:
                item["time_of_day"] = "07:30"
                changed = True
            if not isinstance(item["time_of_day"], str):
                raise ValueError("定时任务时间必须为字符串")
            item["time_of_day"] = _validate_time_of_day(item["time_of_day"])
            if "days_of_week" not in item:
                item["days_of_week"] = list(range(1, 8))
                changed = True
            days = _normalize_days_of_week(item["days_of_week"], strict=True)
            if days != item["days_of_week"]:
                item["days_of_week"] = days
                changed = True
            if item.pop("dispatch_pending", False):
                item["enabled"] = False
                item["last_error"] = "上次启动结果未确认，已暂停，请核对记录后再启用"
                item.pop("retry_at", None)
                changed = True
            if item.get("retry_at") is not None and (
                    not _schedule_next_run_matches(item) or
                    not item["next_run"] < item["retry_at"] <= _schedule_retry_deadline(item, item["next_run"])):
                item["enabled"] = False
                item["last_error"] = "重试时间不在原计划窗口，已暂停，请核对后再启用"
                item.pop("retry_at", None)
                changed = True
            if not _schedule_next_run_matches(item):
                _refresh_next_run(item, now)
                changed = True
        if changed:
            _persist_schedules(loaded)
        SCHEDULES.clear()
        SCHEDULES.update(loaded)
        nums = [int(k[1:]) for k in loaded if re.fullmatch(r"s[0-9]+", k)]
        _SCHEDULE_SEQ = itertools.count(max(nums, default=0) + 1)


def _schedule_for_edit(sid):
    item = SCHEDULES[str(sid)]
    if item.get("dispatch_pending"):
        raise ValueError("任务正在启动，请稍后再操作")
    return item


def _store_schedule(item):
    sid = item["id"]
    _persist_schedules({**SCHEDULES, sid: item})
    SCHEDULES[sid] = item
    return item


def list_schedules() -> List[Dict[str, Any]]:
    with SCHEDULE_LOCK:
        out = [dict(item) for item in SCHEDULES.values()]
        out.sort(key=lambda x: x.get("created", 0), reverse=True)
        return out


def _validate_time_of_day(value, default: str = "07:00-08:00") -> str:
    """校验每天运行时间或运行时间范围，返回规范化的字符串（HH:MM 或 HH:MM-HH:MM）。"""
    raw = str(default if value is None else value).strip()
    # 1. 尝试匹配时间范围格式：HH:MM-HH:MM 或 HH:MM~HH:MM
    m_range = re.fullmatch(r"(\d{1,2}):(\d{1,2})\s*[-~至到]\s*(\d{1,2}):(\d{1,2})", raw)
    if m_range:
        sh, sm, eh, em = [int(x) for x in m_range.groups()]
        if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
            raise ValueError(f"每天运行时间范围数值超出范围: {raw!r}")
        return f"{sh:02d}:{sm:02d}-{eh:02d}:{em:02d}"

    # 2. 尝试匹配单点时间格式：HH:MM
    m_single = re.fullmatch(r"(\d{1,2}):(\d{1,2})", raw)
    if m_single:
        hour, minute = int(m_single.group(1)), int(m_single.group(2))
        if hour > 23 or minute > 59:
            raise ValueError(f"每天运行时间超出范围: {raw!r}")
        return f"{hour:02d}:{minute:02d}"

    raise ValueError(f"每天运行时间格式应为 HH:MM 或 HH:MM-HH:MM，收到: {raw!r}")


def _normalize_days_of_week(raw: Any, *, strict: bool = False) -> List[int]:
    """将每周运行日规范化为 1~7 升序整数列表（1=周一, ..., 7=周日）。默认为每天 [1..7]。"""
    if strict and (raw is None or raw == "" or isinstance(raw, (list, tuple, set)) and not raw):
        raise ValueError("请至少选择一个有效运行日")
    if raw is None or raw == "":
        return [1, 2, 3, 4, 5, 6, 7]
    if isinstance(raw, str):
        raw_str = raw.strip()
        m_dash = re.fullmatch(r"([1-7])\s*[-~至到]\s*([1-7])", raw_str)
        if m_dash:
            start_d, end_d = int(m_dash.group(1)), int(m_dash.group(2))
            if start_d <= end_d:
                return list(range(start_d, end_d + 1))
            return list(range(start_d, 8)) + list(range(1, end_d + 1))
        tokens = re.split(r"[,，\s]+", raw_str)
    elif isinstance(raw, (list, tuple, set)):
        tokens = list(raw)
    else:
        tokens = [raw]

    res = set()
    for tok in tokens:
        if strict and not ((type(tok) is int and 0 <= tok <= 7) or
                           (isinstance(tok, str) and re.fullmatch("[0-7]", tok.strip()))):
            raise ValueError("运行日必须为 1 至 7，兼容 0 表示周日")
        try:
            val = int(tok)
            if 1 <= val <= 7:
                res.add(val)
            elif val == 0:
                res.add(7)
        except (ValueError, TypeError):
            pass
    return sorted(res) if res else [1, 2, 3, 4, 5, 6, 7]


def _clean_schedule_options(raw) -> Dict[str, Any]:
    """定时任务的 options 必须是对象；mode 只允许 dry/real；task_group 支持男组/女组。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("定时任务选项(options)必须是对象")
    options = dict(raw)
    if "mode" in options and options["mode"] not in ("dry", "real"):
        raise ValueError("运行模式必须是 dry 或 real")
    for field in ("save_token", "drift"):
        if field in options and not isinstance(options[field], bool):
            raise ValueError(f"{field} 必须为布尔值")
    for field in ("config", "student", "face_student", "face_photo", "face_stem",
                  "task_folder", "task_file", "task_group"):
        if options.get(field) is not None and not isinstance(options[field], str):
            raise ValueError(f"{field} 必须为字符串")
    if "task_group" in options and options.get("task_group") not in (None, ""):
        norm_group = task_tools.normalize_task_group(options.get("task_group"))
        if not norm_group:
            raise ValueError(f"未知任务表组别: {options.get('task_group')!r}")
        options["task_group"] = norm_group
    if "task_file" in options:
        tf = str(options.get("task_file") or "").strip()
        norm_tf = task_tools.normalize_task_group(tf)
        if norm_tf:
            options["task_group"] = norm_tf
            options["task_file"] = norm_tf
    return options


def _schedule_run_options(options: Dict[str, Any]) -> Dict[str, Any]:
    """构造单次定时触发的运行参数：若配置了男组/女组，每次执行都在该组内随机抽取一张表。"""
    opts = dict(options or {})
    group = task_tools.normalize_task_group(opts.get("task_group") or opts.get("task_file"))
    if group:
        opts["task_group"] = group
        folder = (opts.get("task_folder") or "tasks_fch").strip()
        proj = os.path.abspath(CFG["project"])
        if folder and TASK_FOLDER_RE.match(folder) and os.path.isdir(os.path.join(proj, folder)):
            chosen, _ = pick_random_group_task(proj, folder, group)
            opts["task_file"] = chosen
            opts["_picked_from_group"] = True
        else:
            opts["task_file"] = ""
    return opts


def _plan_enabled(value):
    if not isinstance(value, bool):
        raise ValueError("enabled 必须为布尔值")
    return value


def create_schedule(body: Dict[str, Any]) -> Dict[str, Any]:
    """新建定时任务（保存到 SCHEDULES 并落盘）。"""
    with SCHEDULE_LOCK:
        now = time.time()
        sid = f"s{next(_SCHEDULE_SEQ)}"
        tod = _validate_time_of_day(body.get("time_of_day"))
        dow = _normalize_days_of_week(body.get("days_of_week"), strict="days_of_week" in body)
        options = _clean_schedule_options(body.get("options"))
        options.setdefault("mode", "dry")
        name = str(body.get("name") or "").strip()[:80] or sid
        item = {
            "id": sid, "name": name, "time_of_day": tod, "days_of_week": dow,
            "enabled": _plan_enabled(body.get("enabled", True)), "created": now,
            "next_run": _next_daily(tod, now, days_of_week=dow),
            "options": options,
            "last_run": None, "last_started": None, "last_error": "",
        }
        return _store_schedule(item)


def update_schedule(body: Dict[str, Any]) -> Dict[str, Any]:
    """修改已保存的定时任务：名称/时间/每周运行日/模式与任务选项/启用状态。

    - 只改传入的字段，未传的字段保持原值；
    - options 做浅合并，允许一次只改其中几项；
    - 时间或每周运行日变更后立即重算 next_run，编辑后不再保留旧的 last_error。
    """
    with SCHEDULE_LOCK:
        sid = str(body.get("id") or "")
        original = _schedule_for_edit(sid)
        item = dict(original)
        now = time.time()
        if "name" in body:
            name = str(body.get("name") or "").strip()[:80]
            item["name"] = name or sid
        tod_changed = "time_of_day" in body
        dow_changed = "days_of_week" in body
        if tod_changed:
            tod = _validate_time_of_day(body.get("time_of_day"))
            item["time_of_day"] = tod
        if dow_changed:
            item["days_of_week"] = _normalize_days_of_week(body.get("days_of_week"), strict=True)

        if tod_changed or dow_changed:
            _refresh_next_run(item, now)
        else:
            current = float(item.get("next_run", 0) or 0)
            if current <= 0 or now - current > SCHEDULE_GRACE_SEC:
                _refresh_next_run(item, now)
        if "enabled" in body:
            item["enabled"] = _plan_enabled(body["enabled"])
            if item["enabled"] and not original.get("enabled", True):
                _refresh_next_run(item, now)
        if "options" in body:
            merged = dict(item.get("options") or {})
            old_student = merged.get("student")
            merged.update(_clean_schedule_options(body.get("options")))
            if old_student and merged.get("student") != old_student:
                raise ValueError("不可将已有定时任务转给其他学号，请新建任务")
            if merged.get("student") and merged.get("face_student") not in (None, "", merged["student"]):
                raise ValueError("人脸素材必须属于当前学号")
            item["options"] = merged
        item["last_error"] = ""
        item["updated"] = now
        return _store_schedule(item)


def _refresh_next_run(item: Dict[str, Any], now: float | None = None, *, advance: bool = False) -> None:
    """把 next_run 重排到下一个未来时间点（启用/修改时间时用，绝不补跑）。"""
    now = time.time() if now is None else now
    item["next_run"] = _next_daily(
        item.get("time_of_day", "07:00-08:00"), now, days_of_week=item.get("days_of_week"), advance=advance
    )
    item.pop("retry_at", None)


def set_schedule_enabled(sid: str, enabled: bool) -> Dict[str, Any]:
    """启用/停用定时任务。

    **启用时一定重算 next_run**：停用期间错过的运行不能补跑，否则在凌晨/半夜
    重新启用会把过期的真实任务立刻触发一次。
    """
    with SCHEDULE_LOCK:
        item = dict(_schedule_for_edit(sid), enabled=_plan_enabled(enabled))
        if enabled:
            _refresh_next_run(item)
            item["last_error"] = ""
        return _store_schedule(item)


def delete_schedule(sid: str) -> None:
    with SCHEDULE_LOCK:
        if str(sid) not in SCHEDULES:
            return
        _schedule_for_edit(sid)
        snapshot = SCHEDULES.copy()
        del snapshot[str(sid)]
        _persist_schedules(snapshot)
        del SCHEDULES[str(sid)]


def _running(item):
    proc = RUNS.get(item.get("last_run"), {}).get("proc")
    return proc is not None and proc.poll() is None


def _reserve_dispatch(item):
    # A crash between spawning and saving must not replay this occurrence.
    pending = dict(item, dispatch_pending=True)
    _persist_schedules({**SCHEDULES, item["id"]: pending})
    item.update(pending)


def _dispatch(item, when, clock, *, manual=False):
    # The reservation rejects concurrent edits/starts for this item only.
    result = error = None
    try:
        opts = _schedule_run_options(item.get("options") or {})
        result = start_run(opts)
    except Exception as exc:
        error = exc

    with SCHEDULE_LOCK:
        updated = item.copy()
        updated.pop("dispatch_pending", None)
        if error is None:
            updated.update(last_run=result["id"], last_started=when,
                           last_error=result.get("warning", ""))
            selected = result.get("task_file") or opts.get("task_file")
            if selected:
                updated["last_task_file"] = selected
            if not manual:
                updated["last_fired"] = when
                _refresh_next_run(updated, clock(), advance=True)
        else:
            transient = isinstance(error, OSError) and not isinstance(
                error, (FileNotFoundError, PermissionError, ConnectionError, TimeoutError))
            updated["last_error"] = ("启动失败：系统或存储异常" if transient else
                                     "启动失败：请核对账号、配置和任务状态，本次不再重试")
            app.logger.warning("定时任务 %s 启动失败 [%s]", item["id"], type(error).__name__)
            if not manual:
                failed = clock()
                retry = failed + SCHEDULE_RETRY_SEC
                if transient and retry <= _schedule_retry_deadline(item, item["next_run"]):
                    updated["retry_at"] = retry
                else:
                    _refresh_next_run(updated, failed, advance=True)
        try:
            _persist_schedules({**SCHEDULES, item["id"]: updated})
        except (OSError, ValueError, TypeError):
            # Keep the on-disk reservation. Do not repeat a possibly live run.
            item.update(enabled=False, last_error="启动结果保存失败，任务已暂停，请核对运行记录")
            item.pop("dispatch_pending", None)
            if result is not None:
                item["last_run"] = result["id"]
                result["warning"] = item["last_error"]
                app.logger.exception("定时任务启动结果保存失败")
                return result
            raise
        item.clear()
        item.update(updated)
    if manual and error is not None:
        raise error
    return result


def run_schedule_now(sid: str) -> Dict[str, Any]:
    with SCHEDULE_LOCK:
        item = _schedule_for_edit(sid)
        if _running(item):
            raise ValueError("该任务仍在运行")
        _reserve_dispatch(item)
    return _dispatch(item, time.time(), time.time, manual=True)


def _schedule_step(now: float | None = None, *, stagger: float = 0.0) -> int:
    clock = time.time if now is None else lambda: now
    changed = 0
    pause = False
    with SCHEDULE_LOCK:
        ids = list(SCHEDULES)
    for sid in ids:
        with SCHEDULE_LOCK:
            item = SCHEDULES.get(sid)
            if not item or not item.get("enabled", True) or item.get("dispatch_pending"):
                continue
            planned = float(item["next_run"])
            retry_at = float(item.get("retry_at") or 0)
            when = clock()
            if max(planned, retry_at) > when or _running(item):
                continue
            # A delayed first tick is subject to the same day/window boundary as retries.
            deadline = _schedule_retry_deadline(item, planned)
        if when <= deadline and pause and stagger > 0:
            time.sleep(stagger)
            pause = False
        with SCHEDULE_LOCK:
            if (SCHEDULES.get(sid) is not item or item.get("dispatch_pending")
                    or not item.get("enabled", True) or item["next_run"] != planned
                    or float(item.get("retry_at") or 0) != retry_at or _running(item)):
                continue
            when = clock()
            if when < max(planned, retry_at):
                continue  # The clock may have moved backwards during staggering.
            if when > deadline:
                skipped = dict(item, last_skipped=when, skipped_count=int(item.get("skipped_count") or 0) + 1)
                _refresh_next_run(skipped, when, advance=True)
                _persist_schedules({**SCHEDULES, sid: skipped})
                item.clear()
                item.update(skipped)
                changed += 1
                continue
            _reserve_dispatch(item)
        pause = _dispatch(item, when, clock) is not None or pause
        changed += 1
    return changed


def _schedule_loop() -> None:
    while True:
        try:
            _schedule_step(stagger=SCHEDULE_STAGGER_SEC)
        except Exception:  # noqa: BLE001
            # 定时线程不能因为一次异常退出，否则之后所有任务都不再触发。
            traceback.print_exc()
        time.sleep(10)


def _parse_time_range(value: str, default: tuple = (7, 0, 8, 0)) -> tuple:
    """解析运行时间范围，返回 (sh, sm, eh, em)；单点时间返回 (h, m, h, m)。"""
    try:
        raw = str(value or "").strip()
        m_range = re.fullmatch(r"(\d{1,2}):(\d{1,2})\s*[-~至到]\s*(\d{1,2}):(\d{1,2})", raw)
        if m_range:
            sh, sm, eh, em = [int(x) for x in m_range.groups()]
            if 0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59:
                return sh, sm, eh, em
        m_single = re.fullmatch(r"(\d{1,2}):(\d{1,2})", raw)
        if m_single:
            h, m = [int(x) for x in m_single.groups()]
            if 0 <= h <= 23 and 0 <= m <= 59:
                return h, m, h, m
    except Exception:
        pass
    return default


def _parse_time_of_day(value, default=(7, 30)) -> tuple:
    """HH:MM → (hour, minute)，非法值回退到默认（不抛异常，供调度/迁移使用）。"""
    try:
        sh, sm, _, _ = _parse_time_range(str(value or ""), (default[0], default[1], default[0], default[1]))
        return sh, sm
    except Exception:  # noqa: BLE001
        pass
    return default


def _schedule_window_for_day(day: datetime, hours: tuple) -> tuple[datetime, datetime]:
    sh, sm, eh, em = hours
    start = day.replace(hour=sh, minute=sm, second=0, microsecond=0)
    end = day.replace(hour=eh, minute=em, second=0, microsecond=0)
    if end < start:
        end += timedelta(days=1)
    return start, end


def _next_daily(value: str, now: float | None = None, days_of_week: Any = None,
                rng=None, advance: bool = False) -> float:
    """计算下一个 **定时时区（默认北京时间 UTC+8）** 的运行时间点。

    - days_of_week: 允许运行的星期几（1~7，1=周一, ..., 7=周日），默认全周；
    - advance: 为 True 时强制顺延至下一个运行日（防止当天同一个时间窗口内重复触发）；
    - 单点时间（HH:MM）：精确调度到下一个该点（保持完全确定性）；
    - 范围时间（HH:MM-HH:MM）：在每周允许运行日期的时间范围内随机挑选时刻触发。
    """
    now_ts = time.time() if now is None else now
    sh, sm, eh, em = _parse_time_range(value)
    now_dt = datetime.fromtimestamp(now_ts, SCHEDULE_TZ)
    allowed_days = set(_normalize_days_of_week(days_of_week))
    chooser = rng if rng is not None else random

    def _window_for_date(base_date: datetime) -> tuple[datetime, datetime]:
        return _schedule_window_for_day(base_date, (sh, sm, eh, em))

    def _random_point(w_start: datetime, w_end: datetime, min_start: datetime | None = None) -> datetime:
        if (sh, sm) == (eh, em):
            return w_start
        start_point = max(w_start, min_start) if min_start else w_start
        total_sec = int((w_end - start_point).total_seconds())
        if total_sec <= 0:
            return w_end
        offset = chooser.randint(0, total_sec)
        return start_point + timedelta(seconds=offset)

    # 1. 检查今天：未指定 advance 且今天属于允许运行的星期几
    if not advance and now_dt.isoweekday() in allowed_days:
        t_start, t_end = _window_for_date(now_dt)
        if (sh, sm) == (eh, em):
            if t_start.timestamp() > now_ts:
                return t_start.timestamp()
        else:
            if now_dt < t_start:
                return _random_point(t_start, t_end).timestamp()
            elif now_dt < t_end:
                remain_sec = int((t_end - now_dt).total_seconds())
                if remain_sec >= 10:
                    offset = chooser.randint(5, remain_sec)
                    return (now_dt + timedelta(seconds=offset)).timestamp()

    # 2. 跨日顺延：若已要求 advance、或者今天窗口已结束，寻找未来第一个符合 allowed_days 的日期
    # 若配置了跨午夜范围（如 22:00~06:00），且当前时间处于下半夜（如 01:00，此时当晚 22:00 的窗口还在未来）：
    # 从当天（delta_days=0）开始找未来窗口；否则从次日（delta_days=1）开始找。
    t_start_today, _ = _window_for_date(now_dt)
    start_delta = 0 if (advance and t_start_today.timestamp() > now_ts) else 1

    for delta_days in range(start_delta, 15):
        future_dt = now_dt + timedelta(days=delta_days)
        if future_dt.isoweekday() in allowed_days:
            f_start, f_end = _window_for_date(future_dt)
            if f_start.timestamp() > now_ts:
                return _random_point(f_start, f_end).timestamp()

    # 兜底：明天的窗口
    d_start, d_end = _window_for_date(now_dt + timedelta(days=1))
    return _random_point(d_start, d_end).timestamp()


def _schedule_occurrence(item: Dict[str, Any], planned: float) -> Optional[tuple[datetime, datetime]]:
    """找出该计划点所属的时段；跨午夜时按窗口起始日判断星期。"""
    local = datetime.fromtimestamp(planned, SCHEDULE_TZ)
    allowed_days = set(_normalize_days_of_week(item.get("days_of_week")))
    hours = _parse_time_range(item.get("time_of_day", "07:30"))
    for day in (local, local - timedelta(days=1)):
        start, end = _schedule_window_for_day(day, hours)
        if start.isoweekday() not in allowed_days:
            continue
        moment = local.replace(second=0, microsecond=0) if start == end else local
        if start <= moment <= end:
            return start, end
    return None


def _schedule_retry_deadline(item: Dict[str, Any], planned: float) -> float:
    occurrence = _schedule_occurrence(item, planned)
    if occurrence is None:
        # A stale point outside its day/window must not dispatch even on the exact tick.
        return float("-inf")
    start, end = occurrence
    if start == end:
        # 单点时间允许在当天宽限内重试；不顺延到未获授权的日期。
        end = start.replace(hour=23, minute=59, second=59, microsecond=999999)
    return min(planned + SCHEDULE_GRACE_SEC, end.timestamp())


def _schedule_next_run_matches(item: Dict[str, Any]) -> bool:
    """next_run 落在定时时区后，是否符合设定星期与时间。"""
    try:
        next_run = float(item.get("next_run") or 0)
    except (TypeError, ValueError):
        return False
    return next_run > 0 and _schedule_occurrence(item, next_run) is not None


# ---------------------------------------------------------------- 登录（真实运行的前置）
def is_auth_failure(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    status = getattr(exc, "status", None)
    return str(code).strip() == "401" or status == 401


def persist_login_result(config_name: str, result: tuple) -> None:
    """把 Login.main 返回的凭据写回指定学号配置。"""
    save_identity(config_name, result)


def _call_with_405_failover(config_path: str, fn, *, primary_client=None):
    """按账号配置执行只读 API；若遇到 HTTP 405 且开启了自动故障切换，自动改走其他健康节点。"""
    store = node_manager.load_nodes_store(NODES_FILE)
    primary_proxy = node_manager.read_account_proxy(config_path)
    primary_node = node_manager.match_node_for_proxy(store, primary_proxy)
    client0 = primary_client if primary_client is not None else AccountContext.from_config(config_path).client
    try:
        res = fn(client0)
        node_manager.record_node_ok(primary_node["id"])
        return res
    except Exception as exc:  # noqa: BLE001
        if not node_manager.is_http_405_error(exc):
            raise
        node_manager.record_node_405(primary_node["id"], str(exc)[:140])
        if not store.get("auto_failover_405", True):
            raise
        last_exc: Exception = exc
        for cand in node_manager.failover_candidate_nodes(NODES_FILE, primary_proxy):
            try:
                res = fn(AccountContext.from_config(config_path, proxy_override=cand["proxy"]).client)
                node_manager.record_node_ok(cand["id"])
                return res
            except Exception as cand_exc:  # noqa: BLE001
                last_exc = cand_exc
                if node_manager.is_http_405_error(cand_exc):
                    node_manager.record_node_405(cand["id"], str(cand_exc)[:140])
                    continue
                raise
        raise last_exc


def do_login(config_name: str,
             save_token: bool = False,
             proxy_override: Optional[str] = None) -> Dict[str, Any]:
    """Internal result only. Never serialize this dict to an API response."""
    proj = CFG["project"]
    cfgp = os.path.abspath(config_name)
    cfg = configparser.ConfigParser(interpolation=None)
    try:
        loaded = cfg.read(cfgp, encoding="utf-8")
    except (configparser.Error, UnicodeError):
        return {"ok": False, "error": "账号配置格式错误"}
    if not loaded:
        return {"ok": False, "error": "账号配置不存在"}
    missing = [key for section, key in (("Login", "username"), ("Login", "password"),
                                        ("Yun", "school_name"))
               if not cfg.get(section, key, fallback="").strip()]
    if missing:
        return {"ok": False, "error": "缺少登录配置：" + ", ".join(missing)}
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("PYTHONPATH", None)
    if proxy_override is not None:
        env["YUN_PROXY_OVERRIDE"] = proxy_override
    else:
        env.pop("YUN_PROXY_OVERRIDE", None)
    try:
        p = subprocess.run([_python_exe(), "-X", "utf8", "-m", "tools.console_login", cfgp],
                           cwd=proj, env=env, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "登录超时（300s）"}
    out = (p.stdout or b"").decode("utf-8", "replace")
    err = (p.stderr or b"").decode("utf-8", "replace")
    result = None
    if getattr(p, "returncode", 0) == 0:
        for line in out.splitlines():
            if line.startswith("LOGIN_DATA "):
                try:
                    values = json.loads(base64.b64decode(line[11:], validate=True))
                    if (isinstance(values, list) and len(values) == 5 and
                            all(isinstance(v, str) for v in values) and values[0].strip()):
                        result = tuple(values)
                except (TypeError, ValueError):
                    pass
                break
    store = node_manager.load_nodes_store(NODES_FILE)
    active_proxy = proxy_override if proxy_override is not None else node_manager.read_account_proxy(cfgp)
    active_node = node_manager.match_node_for_proxy(store, active_proxy)
    if result and save_token:
        persist_login_result(cfgp, result)
    if result is not None:
        node_manager.record_node_ok(active_node["id"])
        return {
            "ok": True,
            "saved": bool(save_token),
            "node": node_manager._public_node(active_node),
            "identity": None if save_token else result,
            "error": "",
        }
    combined_err = out + "\n" + err
    if proxy_override is None and node_manager.is_http_405_error(combined_err):
        node_manager.record_node_405(active_node["id"], "登录请求触发 HTTP 405")
        if store.get("auto_failover_405", True):
            for cand in node_manager.failover_candidate_nodes(NODES_FILE, active_proxy):
                retry_res = do_login(cfgp, save_token=save_token, proxy_override=cand["proxy"])
                if retry_res.get("ok"):
                    node_manager.record_node_ok(cand["id"])
                    retry_res["node"] = node_manager._public_node(cand)
                    retry_res["proxy_override"] = cand["proxy"]
                    retry_res["failover_from"] = active_node["name"]
                    return retry_res
    return {"ok": False, "saved": False, "error": "登录失败，请检查账号配置与服务状态"}


def _public_login(result):
    node = result.get("node") or {}
    public = {"ok": bool(result.get("ok")), "saved": bool(result.get("saved")),
              "node": {"name": node.get("name", "")}}
    if result.get("failover_from"):
        public["failover_from"] = result["failover_from"]
    if not public["ok"]:
        public["error"] = result.get("error") or "登录失败"
    return public


def _probe_credentials(client):
    response = client.post_json("/run/getHomeRunInfo", "")
    code = response.get("code") if isinstance(response, dict) else None
    if str(code).strip() != "200":
        raise BusinessException(code, "凭据预检被拒绝")


def ensure_real_credentials(config_path: str, *, save_token: bool = True) -> dict:
    """Preflight requires business success; a decoded response alone is not sufficient."""
    conf = configparser.ConfigParser()
    conf.read(config_path, encoding="utf-8")
    token = (conf.get("User", "token", fallback="") or "").strip()
    store = node_manager.load_nodes_store(NODES_FILE)
    primary_proxy = node_manager.read_account_proxy(config_path)
    primary_node = node_manager.match_node_for_proxy(store, primary_proxy)

    def renew(reason, node, override=None):
        result = do_login(config_path, save_token=save_token, proxy_override=override)
        if not result.get("ok"):
            raise ValueError(result.get("error") or "登录失败")
        renewed = {"renewed": True, "reason": reason, "node": result.get("node") or node}
        if not save_token:
            if not result.get("identity"):
                raise ValueError("未获得临时登录凭据")
            renewed["identity"] = result["identity"]
        proxy = result.get("proxy_override") or override
        if proxy:
            renewed.update(proxy_override=proxy, failover_from=primary_node["name"])
        return renewed

    if not token:
        return renew("token为空", primary_node)
    try:
        _probe_credentials(AccountContext.from_config(config_path).client)
        node_manager.record_node_ok(primary_node["id"])
        return {"renewed": False, "node": primary_node}
    except Exception as exc:  # noqa: BLE001
        if node_manager.is_http_405_error(exc):
            node_manager.record_node_405(primary_node["id"], str(exc)[:140])
            if store.get("auto_failover_405", True):
                for cand in node_manager.failover_candidate_nodes(NODES_FILE, primary_proxy):
                    try:
                        _probe_credentials(AccountContext.from_config(
                            config_path, proxy_override=cand["proxy"]).client)
                        node_manager.record_node_ok(cand["id"])
                        return {
                            "renewed": False,
                            "node": cand,
                            "proxy_override": cand["proxy"],
                            "failover_from": primary_node["name"],
                        }
                    except Exception as cand_exc:  # noqa: BLE001
                        if is_auth_failure(cand_exc):
                            return renew("凭据已过期", cand, cand["proxy"])
                        if isinstance(cand_exc, BusinessException):
                            raise ValueError("凭据预检被拒绝，未启动任务") from cand_exc
                        if node_manager.is_http_405_error(cand_exc):
                            node_manager.record_node_405(cand["id"], str(cand_exc)[:140])
                            continue
            return {"renewed": False, "node": primary_node, "probe_error": "HTTP 405"}
        if is_auth_failure(exc):
            return renew("凭据已过期", primary_node)
        if isinstance(exc, BusinessException):
            raise ValueError("凭据预检被拒绝，未启动任务") from exc
        return {"renewed": False, "node": primary_node, "probe_error": "网络或配置错误"}


def discover_projects() -> List[Dict[str, Any]]:
    """扫描受管账号目录，以目录名作为稳定 ID，任务表由各账号共享。"""
    root = CFG["config_root"]
    out: List[Dict[str, Any]] = []
    seen = set()
    node_store = node_manager.load_nodes_store(NODES_FILE)
    # 云端布局：students_cofig/<学号>/config.ini
    cands = []
    if os.path.isdir(root):
        for d in sorted(glob.glob(os.path.join(root, "*"))):
            name = os.path.basename(d)
            if not NAME_RE.fullmatch(name) or not access.allowed(name):
                continue
            try:
                path = access.account_path(root, name, _safe_name)
            except ValueError:
                continue
            if os.path.isdir(d) and os.path.isfile(path):
                cands.append((d, ""))
    for d, school in cands:
        d = os.path.abspath(d)
        if d in seen or not os.path.isdir(d):
            continue
        # 账号目录是轻量资料包，不再要求复制 main.py / tasks_*。
        ini = os.path.join(d, "config.ini")
        if not os.path.isfile(ini):
            continue
        seen.add(d)
        name = os.path.basename(d)
        rec: Dict[str, Any] = {
            "name": name, "path": d, "school_dir": school,
            # 学号目录是权限与资源归属依据。
            "student": "", "school": "", "host": "", "device": "",
            "token": False, "proxy": "direct",
            "node_id": "direct", "node_name": "本机直连", "node_enabled": True,
            "task_dirs": [], "error": "",
        }
        # Account identity is the managed directory, never a mutable login field.
        rec["student"] = name
        if os.path.isfile(ini):
            try:
                conf = configparser.ConfigParser()
                conf.read(ini, encoding="utf-8")
                rec["school"] = conf.get("Yun", "school_name", fallback="")
                rec["host"] = conf.get("Yun", "school_host", fallback="")
                rec["device"] = conf.get("User", "device_name", fallback="")
                rec["token"] = bool((conf.get("User", "token", fallback="") or "").strip())
                rec["config"] = ini
                raw_proxy = (conf.get("Yun", "proxy", fallback="") or "").strip()
                matched_node = node_manager.match_node_for_proxy(node_store, raw_proxy)
                rec["proxy"] = mask_proxy_url(matched_node["proxy"])
                rec["node_id"] = matched_node["id"]
                rec["node_name"] = matched_node["name"]
                rec["node_enabled"] = bool(matched_node.get("enabled", True))
            except Exception as exc:  # noqa: BLE001
                rec["error"] = f"config 读取失败: {type(exc).__name__}"
        else:
            rec["error"] = "该目录下没有 config.ini"
        # 所有账号共享主项目的任务表目录。
        for sub in sorted(os.listdir(CFG["project"])):
            if TASK_FOLDER_RE.match(sub) and os.path.isdir(os.path.join(CFG["project"], sub)):
                n = len([f for f in os.listdir(os.path.join(CFG["project"], sub))
                         if f.lower().endswith(".json")])
                rec["task_dirs"].append({"name": sub, "files": n})
        out.append(rec)
    # 默认项目排最前（即本项目自身）
    def key(r):
        return (r["path"] != os.path.abspath(CFG["project"]), r["student"], r["name"])
    return sorted(out, key=key)


def list_configs() -> List[Dict[str, Any]]:
    """可用的配置文件（含 token 是否有值，避免点了真实运行才失败）。

    来源 = 每个已发现项目自己的 config.ini（一个项目=一个账号）。
    另外兼容：项目根下额外的 *.ini（多实例同一份代码的情况）。
    """
    out: List[Dict[str, Any]] = []
    seen = set()
    for proj in discover_projects():
        ini = proj.get("config")
        if ini and os.path.isfile(ini):
            seen.add(os.path.abspath(ini))
            out.append({
                "name": f"{proj['student'] or proj['name']} / config.ini",
                "path": ini, "project": proj["path"], "student": proj["student"],
                "task_dirs": proj["task_dirs"],
                "token": proj["token"], "username": proj["student"],
                "school": proj["school"], "host": proj["host"],
            })
    if not access.unrestricted():
        return out
    # 兜底：当前 --project 下其它 *.ini（比如手写的 config_2.ini）
    proj = CFG["project"]
    if os.path.isdir(proj):
        for name in sorted(os.listdir(proj)):
            if not name.lower().endswith(".ini") or name.endswith(".example.ini"):
                continue
            p = os.path.abspath(os.path.join(proj, name))
            if p in seen:
                continue
            rec = {"name": name, "path": p, "project": proj, "student": "",
                   "task_dirs": []}
            try:
                conf = configparser.ConfigParser()
                conf.read(p, encoding="utf-8")
                rec.update({
                    "token": bool((conf.get("User", "token", fallback="") or "").strip()),
                    "username": conf.get("Login", "username", fallback=""),
                    "school": conf.get("Yun", "school_name", fallback=""),
                    "host": conf.get("Yun", "school_host", fallback=""),
                })
            except Exception as exc:  # noqa: BLE001
                rec["error"] = type(exc).__name__
            out.append(rec)
    return out


# ---------------------------------------------------------------- 工具
def _safe_name(name: str, pat=NAME_RE) -> str:
    """校验单段路径名，拒绝空/穿越/非法字符。"""
    name = (name or "").strip()
    if not name or not pat.match(name):
        raise ValueError(f"非法名称: {name!r}")
    if name in (".", "..") or "/" in name or "\\" in name or ".." in name:
        raise ValueError(f"非法名称: {name!r}")
    return name


def _account_dir(stu: str) -> str | None:
    stu = _safe_name(stu)
    for project in discover_projects():
        if project.get("student") == stu:
            return project.get("path")
    return None


def _account_config(stu: str) -> str:
    """返回 students_cofig/<学号>/config.ini。"""
    account = os.path.join(CFG["config_root"], _safe_name(stu))
    path = os.path.join(account, "config.ini")
    if not os.path.isfile(path):
        raise ValueError(f"学号配置不存在: {path}")
    return path


def _config_account_path(stu: str) -> str:
    account = _account_dir(stu)
    if not account:
        raise ValueError(f"没有找到学号项目: {stu}")
    path = os.path.join(account, "config.ini")
    if not os.path.isfile(path):
        raise ValueError(f"学号目录缺少 config.ini: {stu}")
    return path


def _legacy_photo_path(stu: str, name: str) -> str:
    return os.path.join(CFG["photos"], _safe_name(stu), name)


def photo_path(stu: str, name: str) -> str:
    """照片绝对路径。文件名必须是单段、白名单字符、且扩展名是图片。"""
    fname = _safe_name(name, FILE_RE)
    if not fname.lower().endswith(PHOTO_EXT):
        raise ValueError(f"不是受支持的图片扩展名: {fname!r}（{PHOTO_EXT}）")
    return os.path.join(CFG["photos"], _safe_name(stu), fname)


def anno_path(stu: str, stem: str) -> str:
    stem = _safe_name(stem, STEM_RE) + ".json"
    return os.path.join(CFG["annos"], _safe_name(stu), stem)


def list_students() -> list:
    out = []
    seen = set()
    for root in (CFG["photos"], CFG["annos"]):
        if not os.path.isdir(root):
            continue
        for d in sorted(os.listdir(root)):
            if os.path.isdir(os.path.join(root, d)) and NAME_RE.match(d):
                seen.add(d)
    # 项目目录本身也作为学号来源，即使该学号还没有照片/标注目录，
    # 也可以先在网页里选中它再上传人脸素材。
    for project in discover_projects():
        student = (project.get("student") or "").strip()
        if student and NAME_RE.match(student):
            seen.add(student)
    for d in sorted(seen):
        if not access.allowed(d):
            continue
        images = _list_images(d)
        out.append({
            "student": d,
            "photos": len(images),
            "annos": len([im for im in images if im.get("annotation", {}).get("exists")]),
        })
    return out


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _annotation_status(ap: str, photo_sha: str | None) -> dict:
    """标注文件状态：缺 / 坏 / 哈希不符 / 含过期路径 / 正常。"""
    if not os.path.isfile(ap):
        return {"exists": False, "state": "missing"}
    try:
        with open(ap, "r", encoding="utf-8") as fh:
            d = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        return {"exists": True, "state": "broken", "detail": str(exc)[:120]}
    want = d.get("source_sha256")
    state = "ok"
    detail = ""
    if not want:
        state, detail = "unbound", "缺 source_sha256"
    elif photo_sha and want != photo_sha:
        state, detail = "mismatch", f"内容不符（{want[:10]}…）"
    stale = d.get("source_path")
    if stale:
        state = state if state != "ok" else "stale_path"
        detail = (detail + " " if detail else "") + f"含路径记录 {stale}"
    return {"exists": True, "state": state, "detail": detail.strip(),
            "has_source_path": bool(stale),
            "source_sha256": want, "bind_apply": d.get("bind_apply")}


def _list_images(stu: str) -> list:
    roots = [os.path.join(CFG["photos"], _safe_name(stu))]
    items = []
    seen_names = set()
    for pdir in roots:
      if not os.path.isdir(pdir):
        continue
      for name in sorted(os.listdir(pdir)):
        if name in seen_names:
            continue
        seen_names.add(name)
        if not name.lower().endswith(PHOTO_EXT):
          continue
        stem = os.path.splitext(name)[0]
        if not STEM_RE.match(stem):
          continue
        p = os.path.join(pdir, name)
        rec = {"name": name, "stem": stem, "bytes": os.path.getsize(p)}
        try:
            with Image.open(p) as im:
                rec["size"] = list(im.size)
                rec["exif_orientation"] = im.getexif().get(274, None)
        except Exception as exc:  # noqa: BLE001
            rec["size"] = None
            rec["error"] = f"无法解码: {exc}"[:120]
        sha = None
        if rec.get("size"):
            sha = _sha256_file(p)
            rec["sha256"] = sha
        rec["annotation"] = _annotation_status(anno_path(stu, stem), sha)
        items.append(rec)
    return items


def _thumb(stu: str, name: str, max_side: int = 420) -> bytes:
    """生成缩略图（带磁盘缓存；原图很大，直接发给浏览器会卡）。"""
    p = photo_path(stu, name)
    st = os.stat(p)
    key = f"{stu}__{name}__{st.st_mtime_ns}__{st.st_size}__{max_side}.jpg"
    cache = os.path.join(CACHE_DIR, key)
    if os.path.isfile(cache):
        with open(cache, "rb") as fh:
            return fh.read()
    os.makedirs(CACHE_DIR, exist_ok=True)
    with Image.open(p) as im:
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=82)
    data = buf.getvalue()
    atomic_write(cache, data)
    return data


# ---------------------------------------------------------------- 业务动作
def do_check(stu: str, name: str, fix_paths: bool = False) -> dict:
    p = photo_path(stu, name)
    stem = os.path.splitext(name)[0]
    ap = anno_path(stu, stem)
    det = ap if os.path.isfile(ap) else None
    with _LOCK:
        try:
            res = face_check.check_photo(p, det, auto_detect=(det is None),
                                         want_upload=False, fix_paths=fix_paths)
        except core.FaceInputError as exc:
            return {"ok": False, "photo": name, "stage": "input",
                    "errors": [str(exc)], "metrics": None}
    res.pop("_upload_bytes_data", None)
    return res


def do_autodetect(stu: str, name: str, save: bool = True) -> dict:
    """重新用 YuNet 检测并写标注（会覆盖已有标注，调用方需确认）。"""
    p = photo_path(stu, name)
    stem = os.path.splitext(name)[0]
    ap = anno_path(stu, stem)
    with _LOCK:
        det = face_check.detect_face(p)
    if det is None:
        return {"ok": False, "errors": ["自动检测未找到人脸"]}
    ann = face_check.detection_to_json(p, det)
    if save:
        atomic_json(ap, ann)
    return {"ok": True, "annotation": ann, "saved": save}


def do_preview(stu: str, name: str) -> bytes:
    """带门限参考线的预览图（复用 face_check.render_show 的绘制约定）。"""
    p = photo_path(stu, name)
    stem = os.path.splitext(name)[0]
    ap = anno_path(stu, stem)
    with _LOCK:
        if os.path.isfile(ap):
            bundle = core.load_detection_bundle(ap)
        else:
            det = face_check.detect_face(p)
            if det is None:
                raise core.FaceInputError("未检出人脸，无法生成预览")
            bundle = core.DetectionBundle(static=core.FaceDetection(
                box=tuple(det["box"]), points=[tuple(q) for q in det["points"]],
                score=det["score"], space="image"))
        out = os.path.join(CACHE_DIR, f"preview__{stu}__{stem}.jpg")
        os.makedirs(CACHE_DIR, exist_ok=True)
        face_check.render_show(p, bundle, out)
        with open(out, "rb") as fh:
            return fh.read()


# ---------------------------------------------------------------- 任务表
TASK_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff. ]{1,120}\.json$", re.IGNORECASE)


def task_path(name: str) -> str:
    """任务表绝对路径（全局库，用 --tasks 指定的那个目录）。"""
    n = (name or "").strip()
    if not n or "/" in n or "\\" in n or ".." in n or not TASK_RE.match(n):
        raise ValueError(f"非法任务表名: {name!r}")
    return os.path.join(CFG["tasks"], n)


def task_path_in(project_dir: str, folder: str, name: str) -> str:
    """某个项目、某个 tasks_* 目录下的任务表路径（每个学号用自己那份）。"""
    proj = os.path.abspath(project_dir or CFG["project"])
    fd = (folder or "").strip()
    if not TASK_FOLDER_RE.match(fd or ""):
        raise ValueError(f"非法任务表目录名: {folder!r}")
    base = os.path.abspath(os.path.join(proj, fd))
    # 目录必须在项目内，防穿越
    if os.path.commonpath([base, proj]) != proj:
        raise ValueError(f"任务表目录越出项目范围: {folder!r}")
    n = (name or "").strip()
    if not n or "/" in n or "\\" in n or ".." in n or not TASK_RE.match(n):
        raise ValueError(f"非法任务表名: {name!r}")
    return os.path.join(base, n)


def _group_tasks_summary(tasks: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """把任务表摘要列表按男组/女组归类。"""
    return {
        "male": [t["file"] for t in tasks if not t.get("error") and t.get("group") == "male"],
        "female": [t["file"] for t in tasks if not t.get("error") and t.get("group") == "female"],
    }


def list_tasks_for(project_dir: str, folder: str) -> List[Dict[str, Any]]:
    """列出主项目共享 tasks_* 目录下的任务表。"""
    proj = os.path.abspath(CFG["project"])
    fd = (folder or "").strip()
    if not TASK_FOLDER_RE.match(fd or ""):
        raise ValueError(f"非法任务表目录名: {folder!r}")
    d = os.path.join(proj, fd)
    if not os.path.isdir(d):
        return []
    gmap = task_tools.load_task_groups_map()
    out = []
    for name in sorted(os.listdir(d)):
        if not name.lower().endswith(".json"):
            continue
        try:
            out.append(task_tools.task_summary(os.path.join(d, name), groups_map=gmap))
        except Exception as exc:  # noqa: BLE001
            out.append({"file": name, "path": os.path.join(d, name),
                        "error": f"{type(exc).__name__}: {exc}"[:140]})
    return out


def list_tasks() -> list:
    d = CFG["tasks"]
    if not os.path.isdir(d):
        return []
    gmap = task_tools.load_task_groups_map()
    out = []
    for name in sorted(os.listdir(d)):
        if not name.lower().endswith(".json"):
            continue
        try:
            out.append(task_tools.task_summary(os.path.join(d, name), groups_map=gmap))
        except Exception as exc:  # noqa: BLE001
            out.append({"file": name, "path": os.path.join(d, name),
                        "error": f"{type(exc).__name__}: {exc}"[:140]})
    return out


def task_detail(name: str, with_validation: bool = True) -> dict:
    p = task_path(name)
    if not os.path.isfile(p):
        raise FileNotFoundError(p)
    out = {"summary": task_tools.task_summary(p), "curves": task_tools.curves(p)}
    if with_validation:
        out["validation"] = task_tools.validate_task(
            p, split_count=CFG["split_count"], strides_m=CFG["strides"])
    # 管理字段（供编辑面板）
    d = task_tools.load_task(p)
    data = d["data"]
    out["manageList"] = data.get("manageList") or []
    out["header"] = {k: data.get(k) for k in
                     ("recordMileage", "duration", "recodePace", "recodeCadence",
                      "raType", "raId", "studentId", "studentName", "schoolId")}
    return out


def history_filename(record: dict) -> str:
    rid = _safe_name(str(record.get("id") or "record"), FILE_RE)
    return f"history_{rid}.json"


def history_save_path(root: str, filename: str):
    filename = _safe_name(filename, TASK_RE)
    path = os.path.abspath(os.path.join(root, filename))
    base = os.path.abspath(root)
    if os.path.commonpath([path, base]) != base:
        raise ValueError("历史记录保存路径越界")
    return __import__("pathlib").Path(path)


def _history_client(student: str):
    cfg_path = _control_config_path(student)
    return AccountContext.from_config(cfg_path).client


def history_terms(student: str) -> list:
    cfg_path = _control_config_path(student)
    response = _call_with_405_failover(
        cfg_path, lambda c: c.post_json("/run/listXnYearXqByStudentId", "")
    )
    if response.get("code") != 200:
        raise ValueError(response.get("msg") or "获取学期失败")
    return response.get("data") or []


def history_runs(student: str, table_name: str) -> list:
    cfg_path = _control_config_path(student)
    response = _call_with_405_failover(
        cfg_path,
        lambda c: c.post_json("/run/crsReocordInfoList", json.dumps({"tableName": table_name})),
    )
    if response.get("code") != 200:
        raise ValueError(response.get("msg") or "获取跑步记录失败")
    rows = []
    for month in (response.get("data") or {}).get("rank", []) or []:
        rows.extend(month.get("rankList") or [])
    return rows


def history_detail(student: str, table_name: str, record_id: str) -> dict:
    cfg_path = _control_config_path(student)
    text = _call_with_405_failover(
        cfg_path,
        lambda c: c.post("/run/crsReocordInfo", json.dumps({"id": str(record_id), "tableName": table_name})),
    )
    result = json.loads(text)
    if result.get("code") != 200:
        raise ValueError(result.get("msg") or "获取历史详情失败")
    return result


def save_history_record(student: str, record: dict, filename: str = "") -> dict:
    path = task_tools.save_history_task(CFG["tasks"], record)
    data = record["data"]
    return {"path": str(path), "filename": path.name,
            "points": len(data["pointsList"]), "mileage": data.get("recordMileage")}


# ---------------------------------------------------------------- 当前项目路线 / 配置桥接
def route_meta() -> dict:
    """返回当前项目的校区任务表与可供形变的底图清单。"""
    return {"campuses": route_web.list_campuses(),
            "sources": route_web.list_sources()}


def route_preview(query: dict) -> dict:
    """调用 yunForNewVersion 原有路线引擎，网页层不重复实现算法。"""
    return route_web.build_preview(query)


def _term_dates(term: dict):
    match = re.search(r"(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})\s*-\s*"
                      r"(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})",
                      str(term.get("sjd") or ""))
    if not match:
        return None
    values = [int(x) for x in match.groups()]
    return date(values[0], values[1], values[2]), date(values[3], values[4], values[5])


def select_current_term(terms: list, today: date | None = None) -> dict:
    """选择当前学期；不在日期范围内时回退服务端返回的第一项。"""
    if not terms:
        raise ValueError("服务端没有返回学期")
    today = today or date.today()
    for term in terms:
        bounds = _term_dates(term)
        if bounds and bounds[0] <= today <= bounds[1]:
            return term
    return terms[0]


def _run_is_morning(run: dict) -> bool:
    flag = str(run.get("isMorning") or "").strip().upper()
    if flag in {"Y", "YES", "1", "TRUE"}:
        return True
    if flag in {"N", "NO", "0", "FALSE"}:
        return False
    raw = str(run.get("recordEndTime") or run.get("recordStartTime") or "")
    match = re.search(r"\s(\d{1,2}):\d{2}", raw)
    return bool(match and int(match.group(1)) < 12)


def _run_is_qualified(run: dict) -> bool:
    qualified_values = {"1", "Y", "YES", "TRUE", "QUALIFIED"}
    return str(run.get("isQualified") or "").strip().upper() in qualified_values


def _run_is_effective(run: dict, *, has_effective_field: bool) -> bool:
    """判断单次跑步是否计入学期有效次数（服务端有 effectiveNum 字段时以 >0 为准，否则回退 isQualified）。"""
    if has_effective_field:
        raw = run.get("effectiveNum")
        if raw is None or raw == "":
            return False
        try:
            return float(raw) > 0
        except (TypeError, ValueError):
            return str(raw).strip().upper() in {"Y", "YES", "TRUE"}
    return _run_is_qualified(run)


def summarize_semester_runs(term: dict, runs_response: dict, today: date | None = None) -> dict:
    """把 crsReocordInfoList 回包汇总为网页统计口径（含早晚总次数与早晚有效次数）。"""
    rows = []
    for month in (runs_response.get("data") or {}).get("rank", []) or []:
        rows.extend(month.get("rankList") or [])
    has_effective_field = any("effectiveNum" in run for run in rows)
    morning = 0
    evening = 0
    morning_effective = 0
    evening_effective = 0
    qualified = 0
    for run in rows:
        is_m = _run_is_morning(run)
        is_q = _run_is_qualified(run)
        is_eff = _run_is_effective(run, has_effective_field=has_effective_field)
        if is_q:
            qualified += 1
        if is_m:
            morning += 1
            if is_eff:
                morning_effective += 1
        else:
            evening += 1
            if is_eff:
                evening_effective += 1
    return {
        "semester": term.get("key") or term.get("sjd") or "当前学期",
        "total": len(rows),
        "morning": morning,
        "evening": evening,
        "morning_effective": morning_effective,
        "evening_effective": evening_effective,
        "effective": morning_effective + evening_effective,
        "qualified": qualified,
        "unqualified": len(rows) - qualified,
    }


def fetch_student_statistics(student: str) -> dict:
    cfg_path = _control_config_path(student)
    primary_client = AccountContext.from_config(cfg_path).client

    def _query(client):
        terms_response = client.post_json("/run/listXnYearXqByStudentId", "")
        if terms_response.get("code") != 200:
            raise ValueError(terms_response.get("msg") or "获取学期失败")
        term = select_current_term(terms_response.get("data") or [])
        runs_response = client.post_json(
            "/run/crsReocordInfoList", json.dumps({"tableName": term.get("value") or ""}))
        if runs_response.get("code") != 200:
            raise ValueError(runs_response.get("msg") or "获取跑步记录失败")
        return term, runs_response

    term, runs_response = _call_with_405_failover(
        cfg_path, _query, primary_client=primary_client
    )
    result = summarize_semester_runs(term, runs_response)
    result["student"] = student
    result["table_name"] = term.get("value") or ""
    return result


def _control_config_path(student: str = "") -> str:
    """当前配置页使用的配置文件：学号配置优先，空学号回退主配置。"""
    if student:
        student = _safe_name(student)
        path = access.account_path(CFG["config_root"], student, _safe_name)
    else:
        path = os.path.join(CFG["project"], "config.ini")
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    return path


def control_config(student: str = "") -> dict:
    return route_web.read_config_masked(_control_config_path(student))


def _validate_config_patch(payload):
    if not isinstance(payload, dict):
        raise ValueError("config 必须是对象")
    for section, fields in payload.items():
        if not isinstance(section, str) or not re.fullmatch(r"[\w.-]+", section) or section.lower() == "default":
            raise ValueError("配置节名称无效")
        if not isinstance(fields, dict):
            raise ValueError("配置节必须是对象")
        names = set()
        for key, value in fields.items():
            if not isinstance(key, str) or not re.fullmatch(r"[\w.-]+", key) or key.lower() in names:
                raise ValueError("配置键无效或重复")
            names.add(key.lower())
            if value is not None and not isinstance(value, (str, int, float, bool)):
                raise ValueError("配置值必须为标量")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("配置数值无效")


def save_control_config(payload: dict, student: str = "", *, expected_version=None) -> str:
    _validate_config_patch(payload)
    path = _control_config_path(student)
    result = {}
    with edit_config(path, expected_version=expected_version, version_out=result) as cp:
        for sec, kv in payload.items():
            if not cp.has_section(sec):
                cp.add_section(sec)
            for key, value in kv.items():
                if value in (route_web.KEEP, route_web.MASK):
                    continue
                k_str = existing_key(cp, sec, str(key).strip())
                v_str = "" if value is None else str(value)
                if sec == "Login" and k_str.lower() == "password":
                    v_str = protect_password(v_str)
                if k_str.lower() == "proxy":
                    existing_val = cp.get(sec, k_str, fallback="")
                    if existing_val and v_str == mask_proxy_url(existing_val):
                        continue
                    if v_str.strip():
                        v_str = node_manager.normalize_proxy(v_str)
                try:
                    cp[sec][k_str] = v_str
                except ValueError as exc:
                    raise ValueError("配置值格式无效，未保存") from exc
    return result["version"]


# ---------------------------------------------------------------- HTTP
DEFAULT_FRONTEND_ORIGINS = ("http://127.0.0.1:8000", "http://localhost:8000")

app = Flask(__name__, static_folder=None)
app.url_map.merge_slashes = False
app.json.ensure_ascii = False
app.json.sort_keys = False
app.config["FRONTEND_ORIGINS"] = DEFAULT_FRONTEND_ORIGINS


@app.before_request
def _authorize_operator():
    return access.authorize(RUNS)


def _err(message, code=400):
    return jsonify(ok=False, error=str(message)), code


@app.errorhandler(HTTPException)
def _http_error(exc):
    response = exc.get_response()
    response.set_data(app.json.dumps({"ok": False, "error": exc.description}))
    response.mimetype = "application/json"
    return response


@app.errorhandler(ConfigConflict)
def _stale_config(exc):
    return _err(exc, 409)


@app.errorhandler(ConfigDataError)
def _broken_config(exc):
    return _err(exc, 500)


@app.errorhandler(ValueError)
def _invalid_value(exc):
    return _err(exc)


@app.errorhandler(FileNotFoundError)
def _missing_file(exc):
    return _err(f"文件不存在: {exc}", 404)


@app.errorhandler(OSError)
def _storage_error(exc):
    app.logger.error("文件操作失败: %s", exc)
    return _err("文件操作失败，请检查存储空间、文件权限和服务日志", 500)


@app.after_request
def _api_headers(response):
    response.cache_control.no_store = True
    response.vary.add("Origin")
    allowed_methods = response.headers.get("Allow")
    if request.method == "OPTIONS" and allowed_methods and response.status_code == 200:
        response.status_code = 204
        response.headers.pop("Content-Type", None)
    origin = request.headers.get("Origin")
    if app.config.get("OPERATORS") is None and origin in app.config["FRONTEND_ORIGINS"]:
        response.access_control_allow_origin = origin
        if request.method == "OPTIONS" and allowed_methods:
            response.headers["Access-Control-Allow-Methods"] = allowed_methods
            response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return response


def _request_json():
    body = request.get_json()
    if not isinstance(body, dict):
        raise BadRequest("请求体必须是 JSON 对象")
    return body


def _query_error(message, exc):
    app.logger.warning("%s [%s]", message, type(exc).__name__)
    return _err(message + "，请检查账号配置和服务状态", 502)


@app.get("/api/history/terms")
def api_get_history_terms():
    student = request.args.get("student", "")
    try:
        return jsonify({"ok": True, "student": student, "terms": history_terms(student)})
    except Exception as exc:
        return _query_error("获取学期失败", exc)


@app.get("/api/history/runs")
def api_get_history_runs():
    student = request.args.get("student", "")
    table = request.args.get("table", "")
    try:
        return jsonify(ok=True, student=student, table=table, runs=history_runs(student, table))
    except Exception as exc:
        return _query_error("获取历史记录失败", exc)


@app.get("/api/history/detail")
def api_get_history_detail():
    student = request.args.get("student", "")
    table = request.args.get("table", "")
    record_id = request.args.get("id", "")
    try:
        return jsonify({"ok": True, **history_detail(student, table, record_id)})
    except Exception as exc:
        return _query_error("获取历史详情失败", exc)


@app.get("/api/statistics")
def api_get_statistics():
    student = request.args.get("student", "")
    if not student:
        return _err("请先选择学号", 400)
    try:
        return jsonify({"ok": True, **fetch_student_statistics(student)})
    except Exception as exc:  # noqa: BLE001
        return _query_error("统计获取失败", exc)


@app.get("/api/control-config")
def api_get_control_config():
    student = request.args.get("student", "")
    path = _control_config_path(student)
    config, version = route_web.read_config_snapshot(path)
    return jsonify(ok=True, student=student, path=path, config=config, version=version)


def _account_schedule_counts() -> Dict[str, int]:
    """统计每个学号当前已启用的定时任务数量（用于节点负载均衡权重）。"""
    counts: Dict[str, int] = {}
    with SCHEDULE_LOCK:
        for item in SCHEDULES.values():
            if not item.get("enabled"):
                continue
            opts = item.get("options") or {}
            stu = (opts.get("student") or os.path.basename(opts.get("project") or "") or "").strip()
            if stu:
                counts[stu] = counts.get(stu, 0) + 1
    return counts


def _all_node_accounts() -> List[Dict[str, Any]]:
    counts = _account_schedule_counts()
    accounts: List[Dict[str, Any]] = []
    for proj in discover_projects():
        stu = (proj.get("student") or proj.get("name") or "").strip()
        item = dict(proj)
        item["schedule_count"] = counts.get(stu, 0)
        accounts.append(item)
    return accounts


def _default_probe_host() -> str:
    for proj in discover_projects():
        h = (proj.get("host") or "").strip()
        if h:
            return h
    main_ini = os.path.join(CFG["project"], "config.ini")
    if os.path.isfile(main_ini):
        cp = configparser.ConfigParser()
        cp.read(main_ini, encoding="utf-8")
        return (cp.get("Yun", "school_host", fallback="") or "").strip()
    return ""


@app.get("/api/map-config")
def api_get_map_config():
    config = route_web.get_map_config(HERE)
    student = request.args.get("student")
    if student and not config.get("amap_key"):
        # Only the browser SDK key belongs here, not the rest of the INI.
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(_control_config_path(student), encoding="utf-8")
        config["amap_key"] = cp.get("User", "map_key", fallback="")
    return jsonify({"ok": True, "config": config})


@app.get("/api/nodes")
def api_get_nodes():
    return jsonify({"ok": True, **node_manager.build_nodes_overview(NODES_FILE, _all_node_accounts())})


@app.get("/api/route-meta")
def api_get_route_meta():
    return jsonify({"ok": True, **route_meta()})


@app.get("/api/routes")
def api_get_routes():
    try:
        query = {key: [value for value in values if value]
                 for key, values in request.args.lists()}
        out = route_preview(query)
    except Exception as exc:  # noqa: BLE001
        out = {"error": f"{type(exc).__name__}: {exc}"}
    if out.get("error"):
        route_web._set_plan({})
    else:
        route_web._set_plan(out.get("command") or {})
    return jsonify(out)


@app.get("/api/config")
def api_get_config():
    return jsonify(ok=True, photos=CFG["photos"], annos=CFG["annos"],
                   tasks=CFG["tasks"], project_tasks=CFG.get("project_tasks"),
                   split_count=CFG["split_count"], strides=CFG["strides"],
                   detect_available=face_check.detect_available(), thresholds=core.THRESHOLDS,
                   max_bytes=core.MAX_BYTES, max_width=core.MAX_WIDTH)


@app.get("/api/students")
def api_get_students():
    return jsonify({"ok": True, "students": list_students()})


@app.get("/api/tasks")
def api_get_tasks():
    # 兼容两种用法：
    #   不带 project → 旧的全局任务表库（--tasks）
    #   带 project [+folder] → 某个学号项目自己的 tasks_* 目录
    proj = request.args.get("project", "")
    folder = request.args.get("folder", "")
    if proj:
        tasks = list_tasks_for(proj, folder)
        return jsonify(ok=True, project=proj, folder=folder, tasks=tasks,
                       groups=_group_tasks_summary(tasks),
                       split_count=CFG["split_count"], strides=CFG["strides"])
    tasks = list_tasks()
    return jsonify(ok=True, dir=CFG["tasks"], tasks=tasks, groups=_group_tasks_summary(tasks),
                   split_count=CFG["split_count"], strides=CFG["strides"])


@app.get("/api/projects")
def api_get_projects():
    return jsonify(ok=True, root=CFG["projects_root"], projects=discover_projects())


@app.get("/api/runs")
def api_get_runs():
    runs = [row for row in list_runs() if access.record_allowed(RUNS.get(row["id"], {}))]
    return jsonify({"ok": True, "runs": runs, "time_zone": schedule_timezone_info()})


@app.get("/api/schedules")
def api_get_schedules():
    if app.config.get("SCHEDULE_STORE_ERROR"):
        return _err(app.config["SCHEDULE_STORE_ERROR"], 503)
    schedules = [item for item in list_schedules() if access.record_allowed(item.get("options") or {})]
    return jsonify(ok=True, schedules=schedules, time_zone=schedule_timezone_info())


@app.get("/api/run")
def api_get_run():
    rid = request.args.get("id", "")
    since = int(request.args.get("since") or "0")
    return jsonify({"ok": True, **run_view(rid, since)})


@app.get("/api/configs")
def api_get_configs():
    return jsonify(ok=True, configs=list_configs(), project=CFG["project"],
                   python=_python_exe(), dry_home=CFG["dry_home"],
                   dry_home_exists=os.path.isfile(CFG["dry_home"]))


@app.get("/api/task")
def api_get_task():
    name = request.args.get("name", "")
    return jsonify({"ok": True, **task_detail(name)})


@app.get("/api/images")
def api_get_images():
    stu = request.args.get("student", "")
    return jsonify({"ok": True, "student": stu, "images": _list_images(stu)})


@app.get("/api/annotation")
def api_get_annotation():
    stu, stem = request.args.get("student", ""), request.args.get("stem", "")
    ap = anno_path(stu, stem)
    if not os.path.isfile(ap):
        return jsonify({"ok": True, "exists": False})
    with open(ap, "r", encoding="utf-8") as fh:
        d = json.load(fh)
    p = None
    for ext in PHOTO_EXT:
        cand = os.path.join(CFG["photos"], _safe_name(stu), stem + ext)
        if os.path.isfile(cand):
            p = cand
            break
    size = None
    if p:
        with Image.open(p) as im:
            size = list(im.size)
    return jsonify(ok=True, exists=True, annotation=d, path=ap, photo_size=size)


@app.post("/api/control-config")
def api_post_control_config():
    body = _request_json()
    student = body.get("student", "")
    if not isinstance(student, str):
        raise ValueError("学号必须为字符串")
    if "version" in body and not isinstance(body["version"], str):
        raise ValueError("配置版本无效")
    version = save_control_config(body.get("config"), student, expected_version=body.get("version"))
    return jsonify(ok=True, student=student, path=_control_config_path(student), version=version)


@app.post("/api/map-config")
def api_post_map_config():
    body = _request_json()
    payload = body.get("config", body)
    if not isinstance(payload, dict):
        raise ValueError("地图配置必须是对象")
    return jsonify(ok=True, config=route_web.save_map_config(payload, HERE))


@app.post("/api/nodes")
def api_post_nodes():
    body = _request_json()
    act = str(body.get("action") or "").strip()
    accounts = _all_node_accounts()
    config_paths = [a["config"] for a in accounts if a.get("config")]
    try:
        if act == "save_node":
            payload = body.get("node") if isinstance(body.get("node"), dict) else body
            res = node_manager.upsert_node(NODES_FILE, payload, config_paths=config_paths)
            return jsonify({"ok": True, **res,
                            **node_manager.build_nodes_overview(NODES_FILE, _all_node_accounts())})
        if act == "delete_node":
            res = node_manager.delete_node(NODES_FILE, str(body.get("id") or ""), config_paths=config_paths)
            return jsonify({"ok": True, **res,
                            **node_manager.build_nodes_overview(NODES_FILE, _all_node_accounts())})
        if act == "toggle_node":
            node = node_manager.toggle_node(NODES_FILE, str(body.get("id") or ""), bool(body.get("enabled")))
            return jsonify({"ok": True, "node": node,
                            **node_manager.build_nodes_overview(NODES_FILE, _all_node_accounts())})
        if act == "set_settings":
            res = node_manager.set_node_settings(
                NODES_FILE, auto_failover_405=bool(body.get("auto_failover_405", True)))
            return jsonify({"ok": True, **res,
                            **node_manager.build_nodes_overview(NODES_FILE, _all_node_accounts())})
        if act == "assign":
            stu = str(body.get("student") or "").strip()
            cfgp = str(body.get("config") or "").strip()
            if not cfgp and stu:
                cfgp = _control_config_path(stu)
            if not cfgp or not os.path.isfile(cfgp):
                return _err("找不到对应账号的 config.ini", 404)
            # 安全检查：只能修改已发现账号目录或主目录下的 config.ini
            resolved = os.path.abspath(cfgp)
            allowed_paths = {os.path.abspath(p) for p in config_paths}
            if resolved not in allowed_paths:
                return _err("不允许修改非受管配置文件", 403)
            node = node_manager.assign_account_node(NODES_FILE, resolved, str(body.get("node_id") or ""))
            return jsonify({"ok": True, "student": stu, "node": node,
                            **node_manager.build_nodes_overview(NODES_FILE, _all_node_accounts())})
        if act == "migrate":
            res = node_manager.migrate_accounts(
                NODES_FILE, accounts,
                from_node_id=str(body.get("from_node_id") or "*"),
                to_node_id=str(body.get("to_node_id") or ""),
            )
            return jsonify({"ok": True, **res,
                            **node_manager.build_nodes_overview(NODES_FILE, _all_node_accounts())})
        if act == "balance":
            node_ids = body.get("node_ids") if isinstance(body.get("node_ids"), list) else None
            res = node_manager.balance_accounts(
                NODES_FILE, accounts,
                node_ids=node_ids,
                healthy_only=bool(body.get("healthy_only", False)),
            )
            return jsonify({"ok": True, **res,
                            **node_manager.build_nodes_overview(NODES_FILE, _all_node_accounts())})
        if act == "probe":
            target_host = str(body.get("target_host") or "").strip() or _default_probe_host()
            probes = node_manager.probe_nodes(
                NODES_FILE,
                node_id=str(body.get("id") or "*"),
                target_host=target_host,
            )
            return jsonify({"ok": True, "probes": probes,
                            **node_manager.build_nodes_overview(NODES_FILE, _all_node_accounts())})
        return _err("未知 nodes 动作", 400)
    except KeyError as exc:
        return _err(str(exc), 404)
    except (ValueError, FileNotFoundError) as exc:
        return _err(str(exc), 400)


@app.post("/api/history/save")
def api_post_history_save():
    body = _request_json()
    try:
        result = save_history_record(
            str(body.get("student") or ""), body.get("record") or {}, str(body.get("filename") or "")
        )
        return jsonify({"ok": True, **result})
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/runs")
def api_post_runs():
    body = _request_json()
    act = body.get("action")
    if act == "start":
        body = _clean_schedule_options(body)
        body.setdefault("mode", "dry")
    if act in ("start", "login"):
        body = access.bind_account(body, CFG["config_root"], _safe_name)
        body.setdefault("save_token", False)
    if act == "start":
        try:
            return jsonify({"ok": True, **start_run(body)})
        except ValueError as exc:
            return _err(str(exc))
    if act == "stop":
        result = stop_run(body.get("id", ""), force=bool(body.get("force")))
        return jsonify({"ok": True, **result})
    if act == "clear":
        clear_finished_runs()
        return jsonify({"ok": True, "runs": list_runs()})
    if act == "login":
        result = do_login(body["config"], save_token=body.get("save_token") is True)
        return jsonify(_public_login(result))
    return _err("未知 runs 动作")


@app.post("/api/schedules")
def api_post_schedules():
    if app.config.get("SCHEDULE_STORE_ERROR"):
        return _err(app.config["SCHEDULE_STORE_ERROR"], 503)
    body = _request_json()
    act = body.get("action")
    if act in ("create", "update"):
        # Serialize binding + durable publication with account rename/delete.
        # Never hold either lock while dispatching a run.
        with SCHEDULE_LOCK:
            if "time_of_day" in body and not isinstance(body["time_of_day"], str):
                raise ValueError("运行时间必须为字符串")
            if act == "create" or "options" in body:
                if not isinstance(body.get("options"), dict):
                    raise ValueError("定时任务需要账号选项")
                options = _clean_schedule_options(body["options"])
                if act == "create" or "config" in options or "student" in options:
                    options = access.bind_account(options, CFG["config_root"], _safe_name)
                if act == "create":
                    options.setdefault("save_token", False)
                body["options"] = options
            if act == "create":
                item = create_schedule(body)
            else:
                if str(body.get("id") or "") not in SCHEDULES:
                    return _err("定时任务不存在", 404)
                item = update_schedule(body)
            return jsonify(ok=True, schedule=item)
    if act == "toggle":
        sid = str(body.get("id") or "")
        try:
            item = set_schedule_enabled(sid, body.get("enabled"))
        except KeyError:
            return _err("定时任务不存在", 404)
        return jsonify({"ok": True, "schedule": item})
    if act == "delete":
        sid = str(body.get("id") or "")
        delete_schedule(sid)
        return jsonify({"ok": True})
    if act == "run_now":
        sid = str(body.get("id") or "")
        try:
            result = run_schedule_now(sid)
        except KeyError:
            return _err("定时任务不存在", 404)
        return jsonify({"ok": True, **result})
    return _err("未知 schedules 动作")


def _rename_bundle(pairs):
    moves = [(old, new) for old, new in pairs if os.path.exists(old)]
    if not moves:
        raise FileNotFoundError("找不到源文件或目录")
    if any(os.path.lexists(new) for _, new in pairs):
        raise ValueError("目标已存在，未执行改名")
    done = []
    try:
        for old, new in moves:
            os.makedirs(os.path.dirname(new), exist_ok=True)
            os.rename(old, new)
            done.append((old, new))
    except OSError:
        for old, new in reversed(done):
            os.rename(new, old)
        raise


def _account_in_use(student):
    account = os.path.normcase(os.path.abspath(os.path.join(CFG["config_root"], student)))

    def references(options):
        cfg = options.get("config")
        return (student in (options.get("student"), options.get("face_student")) or
                bool(cfg and os.path.normcase(os.path.dirname(os.path.abspath(cfg))) == account))

    return (any(references(item.get("options") or {}) for item in SCHEDULES.values())
            or any(run.get("status") == "running" and references(run) for run in RUNS.values()))


def _serialized_write(fn):
    @wraps(fn)
    def handler(*args, **kwargs):
        with _LOCK:
            return fn(*args, **kwargs)
    return handler


@app.post("/api/students")
@_serialized_write
def api_post_students():
    with SCHEDULE_LOCK:
        return _student_action()


def _student_action():
    body = _request_json()
    act = body.get("action")
    if app.config.get("SCHEDULE_STORE_ERROR"):
        return _err(app.config["SCHEDULE_STORE_ERROR"], 503)
    if act == "create":
        d = _safe_name(body.get("student", ""))
        account_dir = os.path.join(CFG["config_root"], d)
        config_path = os.path.join(account_dir, "config.ini")
        if os.path.isfile(config_path):
            return _err(f"学号已存在: {d}")
        with open(ACCOUNT_CONFIG_TEMPLATE, encoding="utf-8") as template:
            defaults = template.read()
        try:
            with staged_file(account_dir, defaults.encode("utf-8")) as staged:
                publish(staged, config_path, overwrite=False)
        except FileExistsError:
            return _err(f"学号已存在: {d}")
        for root in (CFG["photos"], CFG["annos"]):
            os.makedirs(os.path.join(root, d), exist_ok=True)
        return jsonify({"ok": True, "student": d, "config": config_path})
    if act in ("rename", "delete"):
        old = _safe_name(body.get("student", ""))
        if _account_in_use(old):
            return _err("账号仍关联定时任务或运行中的实例，请先解除关联并等待运行结束")
    if act == "rename":
        new = _safe_name(body.get("new_student", ""))
        if _account_in_use(new):
            return _err("目标账号仍有关联任务，请先解除关联")
        roots = (CFG["config_root"], CFG["photos"], CFG["annos"])
        _rename_bundle([(os.path.join(root, old), os.path.join(root, new)) for root in roots])
        return jsonify({"ok": True, "student": new})
    if act == "delete":
        d = _safe_name(body.get("student", ""))
        removed = []
        for root in (CFG["config_root"], CFG["photos"], CFG["annos"]):
            t = os.path.join(root, d)
            if os.path.isdir(t):
                import shutil
                shutil.rmtree(t)
                removed.append(t)
        return jsonify({"ok": True, "removed": removed})
    return _err("未知 students 动作")


def _other_photo(stu, stem, exclude):
    root = os.path.join(CFG["photos"], _safe_name(stu))
    return os.path.isdir(root) and any(
        name.lower().endswith(PHOTO_EXT) and os.path.normcase(name) != os.path.normcase(exclude)
        and os.path.splitext(name)[0].casefold() == stem.casefold()
        for name in os.listdir(root)
    )


@app.post("/api/upload")
@_serialized_write
def api_post_upload():
    body = _request_json()
    stu = _safe_name(body.get("student", ""))
    fname = _safe_name(body.get("name", ""), FILE_RE)
    dst = photo_path(stu, fname)
    stem = _safe_name(os.path.splitext(fname)[0], STEM_RE)
    if _other_photo(stu, stem, fname):
        return _err("其他扩展名的同名照片会共用标注，请先改名")
    data_url = body.get("data")
    if not isinstance(data_url, str):
        return _err("需要图片数据")
    try:
        payload = data_url.partition(",")[2] if data_url.startswith("data:") else data_url
        raw = base64.b64decode(payload, validate=True)
        with Image.open(io.BytesIO(raw)) as image:
            if Image.registered_extensions().get(os.path.splitext(fname)[1].lower()) != image.format:
                return _err("图片格式与扩展名不符")
            image.verify()
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        return _err("图片无法解码，未写入文件")
    try:
        with staged_file(os.path.dirname(dst), raw) as staged:
            publish(staged, dst, overwrite=body.get("overwrite") is True)
    except FileExistsError:
        return _err(f"已存在: {fname}（勾选覆盖或改名）")
    return jsonify(ok=True, path=dst, bytes=len(raw))


@app.post("/api/annotation")
@_serialized_write
def api_post_annotation():
    body = _request_json()
    act = body.get("action")
    stu = body.get("student", "")
    name = body.get("name", "")
    stem = body.get("stem") or (os.path.splitext(name)[0] if name else "")
    ap = anno_path(stu, stem)
    if act == "save":
        ann = body.get("annotation")
        if not isinstance(ann, dict):
            return _err("annotation 必须是对象")
        # 内容绑定：缺 source_sha256 或与照片不符时拒绝保存（不允许无主标注）
        p = photo_path(stu, name or (stem + ".jpg"))
        if not os.path.isfile(p):
            raise FileNotFoundError(p)
        if os.path.splitext(os.path.basename(p))[0] != stem:
            return _err("照片和标注文件名不一致")
        sha = _sha256_file(p)
        if not ann.get("source_sha256"):
            ann["source_sha256"] = sha
        elif ann["source_sha256"] != sha:
            return _err("source_sha256 与当前照片不符，拒绝保存（请先重新检测生成标注）")
        ann.setdefault("space", "image")
        ann.setdefault("bind_apply", {"after_exif": True, "mirrored": False})
        atomic_json(ap, ann)
        return jsonify({"ok": True, "path": ap})
    if act == "delete":
        if os.path.isfile(ap):
            os.remove(ap)
            return jsonify({"ok": True, "removed": ap})
        return jsonify({"ok": True, "removed": None})
    if act == "drop_source_path":
        if not os.path.isfile(ap):
            return _err("标注不存在")
        with open(ap, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        removed = d.pop("source_path", None)
        atomic_json(ap, d)
        return jsonify({"ok": True, "removed": removed})
    return _err("未知 annotation 动作")


@app.post("/api/photo")
@_serialized_write
def api_post_photo():
    body = _request_json()
    act = body.get("action")
    stu = body.get("student", "")
    name = body.get("name", "")
    stem = os.path.splitext(name)[0]
    if act == "delete":
        p = photo_path(stu, name)
        if os.path.isfile(p):
            os.remove(p)
        ap = anno_path(stu, stem)
        gone = os.path.isfile(ap) and not _other_photo(stu, stem, name)
        if gone:
            os.remove(ap)
        return jsonify({"ok": True, "photo_removed": p,
                           "annotation_removed": gone})
    if act == "rename":
        new_name = _safe_name(body.get("new_name", ""), FILE_RE)
        if not new_name.lower().endswith(PHOTO_EXT):
            return _err(f"新文件名必须是图片: {PHOTO_EXT}")
        p = photo_path(stu, name)
        dst = os.path.join(CFG["photos"], _safe_name(stu), new_name)
        if not os.path.isfile(p):
            raise FileNotFoundError(p)
        new_stem = os.path.splitext(new_name)[0]
        if _other_photo(stu, new_stem, name) or _other_photo(stu, stem, name):
            return _err("同名照片会共用标注，请先处理同名文件")
        moves = [(p, dst)]
        if stem != new_stem:
            moves.append((anno_path(stu, stem), anno_path(stu, new_stem)))
        _rename_bundle(moves)
        return jsonify({"ok": True, "name": new_name})
    return _err("未知 photo 动作")


@app.post("/api/task")
def api_post_task():
    body = _request_json()
    try:
        with TASK_LOCK:
            return _task_action(body)
    except FileExistsError as exc:
        return _err(f"已存在: {os.path.basename(exc.filename)}" if exc.filename else str(exc))
    except FileNotFoundError:
        raise
    except OSError as exc:
        return _err(f"任务文件操作失败：{exc}", 500)


def _task_action(body):
    act = body.get("action")
    name = body.get("name", "")
    if not isinstance(name, str):
        return _err("任务表名称必须是字符串")
    p = task_path(name)
    if act == "set_group":
        summary = task_tools.set_task_group(p, str(body.get("group") or ""))
        return jsonify({"ok": True, "path": p, "group": summary["group"],
                           "group_label": summary["group_label"],
                           "summary": summary})
    if act == "validate":
        return jsonify({"ok": True, **task_tools.validate_task(
            p, split_count=CFG["split_count"], strides_m=CFG["strides"])})
    if act in ("copy", "rename"):
        new_name = str(body.get("new_name") or "").strip()
        if not new_name:
            return _err("需要 new_name（新任务表文件名）")
        if act == "copy" and not new_name.lower().endswith(".json"):
            new_name += ".json"
        dst = task_path(new_name)
        summary = task_tools.edit_task_file(act, p, dst)
        if act == "copy":
            return jsonify(ok=True, path=dst, summary=summary)
        return jsonify(ok=True, path=dst)
    if act == "delete":
        task_tools.edit_task_file(act, p)
        return jsonify(ok=True, removed=p)
    if act == "generate":
        # 由源表派生新表：配速缩放 + 坐标漂移 + 里程重算
        new_name = body.get("new_name") or ""
        if not new_name:
            return _err("需要 new_name（新任务表文件名）")
        if not str(new_name).lower().endswith(".json"):
            new_name = str(new_name) + ".json"
        dst = task_path(str(new_name))
        if os.path.exists(dst) and not body.get("overwrite"):
            return _err(f"已存在: {new_name}（勾选覆盖或改名）")
        try:
            r = task_tools.generate_variant(
                p, dst, seed=body.get("seed"),
                target_pace=body.get("target_pace"),
                drift_deg=body.get("drift_deg"),
                rebuild_mileage=bool(body.get("rebuild_mileage", True)))
        except ValueError as exc:
            return _err(str(exc))
        r["validation"] = task_tools.validate_task(
            dst, split_count=CFG["split_count"], strides_m=CFG["strides"])
        return jsonify(r)
    if act == "randomize":
        # 按男女组刚性约束随机化任务表
        new_name = body.get("new_name") or ""
        if not new_name:
            return _err("需要 new_name（新任务表文件名）")
        if not str(new_name).lower().endswith(".json"):
            new_name = str(new_name) + ".json"
        dst = task_path(str(new_name))
        if os.path.exists(dst) and not body.get("overwrite"):
            return _err(f"已存在: {new_name}（勾选覆盖或改名）")
        try:
            out = task_tools.randomize_task(
                p, dst, group=body.get("group", ""),
                seed=body.get("seed"),
                target_pace=body.get("target_pace"),
                target_cadence=body.get("target_cadence"),
                target_distance=body.get("target_distance"),
                drift_deg=body.get("drift_deg"))
        except Exception as exc:
            return _err(str(exc))
        return jsonify({
            "ok": True, "path": dst,
            "summary": task_tools.task_summary(dst),
            "validation": task_tools.validate_task(dst, split_count=CFG["split_count"], strides_m=CFG["strides"])
        })
    if act == "upload":
        data_url = body.get("data")
        if not isinstance(data_url, str):
            return _err("需要 Base64 字符串")
        if data_url.startswith("data:"):
            header, _, data_url = data_url.partition(",")
            if not header.lower().endswith(";base64"):
                return _err("需要 Base64 格式的任务文件")
        try:
            raw = base64.b64decode(data_url, validate=True)
            obj = json.loads(raw.decode("utf-8-sig"))
        except ValueError as exc:
            return _err(f"不是合法的 Base64 或 JSON: {exc}")
        summary = task_tools.import_task(p, obj, overwrite=body.get("overwrite") is True)
        return jsonify(ok=True, path=p, summary=summary)
    if act == "to_project":
        # 复制到项目打表目录，供 main.py -t 直接使用
        dst_dir = CFG.get("project_tasks") or ""
        if not dst_dir:
            return _err("未配置项目任务目录（启动时用 --project-tasks 指定）")
        os.makedirs(dst_dir, exist_ok=True)
        target = os.path.join(dst_dir, os.path.basename(p))
        if os.path.exists(target) and os.path.samefile(p, target):
            return jsonify(ok=True, path=target, unchanged=True)
        with open(p, "rb") as source, staged_file(dst_dir, source.read()) as staged:
            try:
                publish(staged, target, overwrite=body.get("overwrite") is True)
            except FileExistsError:
                return _err(f"项目目录已存在同名文件: {target}")
        return jsonify({"ok": True, "path": target})
    return _err("未知 task 动作")


@app.post("/api/check")
def api_post_check():
    body = _request_json()
    stu = body.get("student", "")
    name = body.get("name", "")
    fix = bool(body.get("fix_paths"))
    return jsonify(do_check(stu, name, fix_paths=fix))


@app.post("/api/autodetect")
@_serialized_write
def api_post_autodetect():
    body = _request_json()
    stu = body.get("student", "")
    name = body.get("name", "")
    return jsonify(do_autodetect(stu, name, save=body.get("save", True)))


@app.post("/api/batch")
@_serialized_write
def api_post_batch():
    body = _request_json()
    stu = body.get("student", "")
    kind = body.get("kind")            # "autodetect" | "check"
    images = body.get("images") or []
    results = []
    for it in images:
        nm = it.get("name") if isinstance(it, dict) else str(it)
        try:
            if kind == "autodetect":
                r = do_autodetect(stu, nm, save=True)
                results.append({"name": nm, "ok": r.get("ok", False),
                                "errors": r.get("errors", [])})
            else:
                r = do_check(stu, nm, fix_paths=bool(body.get("fix_paths")))
                results.append({"name": nm, "ok": r.get("ok", False),
                                "reason": (r.get("errors") or [""])[0],
                                "upload_bytes": r.get("upload_bytes"),
                                "metrics": r.get("metrics")})
        except Exception as exc:  # noqa: BLE001
            results.append({"name": nm, "ok": False,
                            "errors": [f"{type(exc).__name__}: {exc}"]})
    return jsonify({"ok": True, "kind": kind, "results": results})


@app.get("/api/media/<any(thumb,file,preview):kind>/<student>/<name>")
def api_get_media(kind, student, name):
    mime_type = "image/jpeg"
    if kind == "thumb":
        data = _thumb(student, name)
    elif kind == "preview":
        data = do_preview(student, name)
    else:
        path = photo_path(student, name)
        with open(path, "rb") as fh:
            data = fh.read()
        mime_type = mimetypes.guess_type(path)[0] or mime_type
    return jsonify(ok=True, mime_type=mime_type, data=base64.b64encode(data).decode("ascii"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Yun2Face JSON API 与定时调度器")
    ap.add_argument("--host", default="127.0.0.1", help="仅允许回环地址；远程访问请使用 HTTPS 鉴权反向代理")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--operators", default=os.environ.get("YUN_OPERATORS_FILE"),
                    help="可选的操作员 JSON；指定后 API 强制 Basic 认证及学号权限")
    ap.add_argument("--config-root", default=CFG["config_root"], help="学号配置目录，默认项目根/students_cofig")
    ap.add_argument("--photos", default=CFG["photos"], help="照片根目录")
    ap.add_argument("--annos", default=CFG["annos"], help="标注根目录")
    ap.add_argument("--tasks", default=CFG["tasks"], help="任务表库目录（默认项目的打表目录）")
    ap.add_argument("--project-tasks", default=os.path.join(HERE, "tasks_fch"),
                    help="「送入项目」的目标目录（main.py -t 用的那个）")
    ap.add_argument("--project", default=CFG["project"],
                    help="默认项目根（yunForNewVersion 的一份检出）")
    ap.add_argument("--projects-root", default=CFG["projects_root"],
                    help="项目扫描目录：约定 <root>/yunForNewVersion-<学号>/ 为各账号的独立项目，"
                         "也兼容 <root>/<学校>/yunForNewVersion-<学号>/")
    ap.add_argument("--python", default="", help="跑 main.py 用的 python（默认当前解释器）")
    ap.add_argument("--dry-home", dest="dry_home", default=CFG["dry_home"],
                    help="离线演练用的 getHomeRunInfo fixture")
    ap.add_argument("--frontend-origin", action="append", default=None,
                    help="允许跨源访问 API 的前端来源，如 http://localhost:9000，可重复指定")
    ap.add_argument("--no-browser", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    host = "127.0.0.1" if args.host.lower() == "localhost" else args.host
    try:
        is_loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_loopback = False
    if not is_loopback:
        ap.error("--host 仅允许回环地址（如 127.0.0.1 或 ::1）；远程访问请配置鉴权反向代理")
    args.host = host
    try:
        app.config["OPERATORS"] = access.load_operators(args.operators, NAME_RE)
    except (OSError, ValueError) as exc:
        ap.error(f"无法加载操作员配置：{exc}")

    from waitress import create_server

    if args.frontend_origin is not None:
        app.config["FRONTEND_ORIGINS"] = tuple(args.frontend_origin)

    CFG["photos"] = os.path.abspath(args.photos)
    CFG["annos"] = os.path.abspath(args.annos)
    CFG["tasks"] = os.path.abspath(args.tasks)
    CFG["project_tasks"] = os.path.abspath(args.project_tasks)
    CFG["project"] = os.path.abspath(args.project)
    runtime_config(os.path.join(CFG["project"], "config.ini"))
    CFG["projects_root"] = os.path.abspath(args.projects_root)
    CFG["python"] = args.python
    CFG["dry_home"] = os.path.abspath(args.dry_home)
    CFG["config_root"] = os.path.abspath(args.config_root)
    for k in ("config_root", "photos", "annos", "tasks"):
        if not os.path.isdir(CFG[k]):
            os.makedirs(CFG[k], exist_ok=True)
    server = create_server(app, host=args.host, port=args.port)
    try:
        _load_persisted_runs()
        # 上次异常退出可能留下单表临时目录；启动时按已落盘的运行记录清理。
        for _run in list(RUNS.values()):
            _cleanup_task_pick(_run.get("pick_dir"))
        app.config.pop("SCHEDULE_STORE_ERROR", None)
        try:
            _load_schedules()
        except (OSError, ValueError, TypeError, OverflowError):
            app.config["SCHEDULE_STORE_ERROR"] = "调度已暂停，请检查并恢复 schedules.json 后重启服务"
            app.logger.exception("定时任务加载失败，已阻止计划和账号目录变更")
        else:
            threading.Thread(target=_schedule_loop, daemon=True).start()

        ok, why = face_check.detect_available()
        print("=" * 74)
        print("  Yun2Face JSON API 与定时调度器")
        print(f"  API 监听: {args.host}:{getattr(server, 'effective_port', args.port)}")
        print(f"  照片根  : {CFG['photos']}")
        print(f"  标注根  : {CFG['annos']}")
        print(f"  配置根  : {CFG['config_root']}")
        print(f"  任务表库: {CFG['tasks']}")
        print(f"  送入项目: {CFG['project_tasks']}")
        print(f"  默认项目: {CFG['project']}")
        tz = schedule_timezone_info()
        print(f"  定时时区: {tz['label']}（定时任务 HH:MM 按此时区解释）；"
              f"服务器本地: {tz['server_label']}"
              + ("" if tz["matches_server"] else "  ⚠ 与定时时区不同，已按定时时区计算"))
        projs = discover_projects()
        print(f"  项目扫描: {CFG['projects_root']}  →  发现 {len(projs)} 个账号项目")
        for p in projs:
            mark = "✔token" if p["token"] else "⚠无token"
            tds = ",".join(f"{d['name']}({d['files']})" for d in p["task_dirs"]) or "无任务表目录"
            print(f"      {p['student'] or p['name']:<12} {mark:<9} {p['school'] or '':<14} {tds}")
        print(f"  运行用  : {_python_exe()}")
        if not os.path.isfile(os.path.join(CFG["project"], "main.py")):
            print("  ⚠ 项目根下没有 main.py：运行控制台会不可用（用 --project 指定正确路径）")
        print(f"  自动检测: {'可用' if ok else '不可用 — ' + why}")
        print("  停止    : 在本窗口按 Ctrl+C")
        print("=" * 74)
        server.run()
    finally:
        server.task_dispatcher.shutdown()
        server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
