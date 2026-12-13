"""Optional per-operator console access. No trust in browser-supplied identity headers."""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from flask import current_app, g, has_request_context, jsonify, request
from werkzeug.security import check_password_hash


def load_operators(path, name_pattern):
    if path is None:
        return None  # Explicitly local, single-operator mode.
    with open(path, encoding="utf-8") as stream:
        users = json.load(stream)
    if not isinstance(users, dict) or not users:
        raise ValueError("操作员配置不能为空")
    for name, user in users.items():
        if not name or ":" in name or not isinstance(user, dict):
            raise ValueError("操作员配置无效")
        digest = user.get("password_hash")
        if not isinstance(digest, str) or not digest.startswith(("scrypt:", "pbkdf2:")):
            raise ValueError("必须提供 Werkzeug 密码哈希")
        if user.get("admin") is True:
            continue
        students = user.get("students")
        if not isinstance(students, list) or not all(
                isinstance(s, str) and name_pattern.fullmatch(s) for s in students):
            raise ValueError("操作员必须指定学号列表")
    return users


def unrestricted():
    return not has_request_context() or getattr(g, "students", None) is None


def allowed(student):
    return unrestricted() or (isinstance(student, str) and student in g.students)


def record_allowed(record):
    if unrestricted():
        return True
    return (allowed(record.get("student")) and
            (not record.get("face_student") or allowed(record["face_student"])))


# Listing endpoints apply their own per-record filter. All other global controls,
# security-sensitive configuration writes and scheduling changes are admin-only.
_LISTS = {"api_get_students", "api_get_projects", "api_get_configs", "api_get_runs",
          "api_get_schedules", "api_get_config", "api_get_tasks", "api_get_task"}
_ACCOUNT_GET = {"api_get_images", "api_get_annotation", "api_get_history_terms",
                "api_get_history_runs", "api_get_history_detail", "api_get_statistics",
                "api_get_control_config"}
_ACCOUNT_POST = {"api_post_upload", "api_post_annotation", "api_post_photo",
                 "api_post_check", "api_post_autodetect", "api_post_batch"}


def authorize(runs):
    users = current_app.config.get("OPERATORS")
    if users is None or request.method == "OPTIONS":
        return None
    auth = request.authorization
    user = users.get(auth.username) if auth and auth.type == "basic" else None
    if not user or not check_password_hash(user["password_hash"], auth.password or ""):
        return (jsonify(ok=False, error="请先登录控制台"), 401,
                {"WWW-Authenticate": 'Basic realm="Yun console", charset="UTF-8"'})
    g.operator = auth.username
    if request.method == "POST" and request.origin and urlsplit(request.origin).netloc != request.host:
        return jsonify(ok=False, error="仅允许同源写入"), 403
    if user.get("admin") is True:
        return None
    g.students = frozenset(user["students"])
    endpoint = request.endpoint
    permitted = endpoint in _LISTS
    if endpoint in _ACCOUNT_GET:
        permitted = allowed(request.args.get("student"))
    elif endpoint == "api_get_media":
        permitted = allowed(request.view_args["student"])
    elif endpoint == "api_get_run":
        permitted = record_allowed(runs.get(request.args.get("id"), {}))
    elif endpoint in _ACCOUNT_POST or endpoint == "api_post_runs":
        body = request.get_json(silent=True)
        if isinstance(body, dict):
            if endpoint in _ACCOUNT_POST:
                permitted = allowed(body.get("student"))
            elif body.get("action") in ("login", "start"):
                permitted = record_allowed(body)
            elif body.get("action") == "stop":
                permitted = record_allowed(runs.get(str(body.get("id")), {}))
    if not permitted:
        return jsonify(ok=False, error="无权访问该账号或操作"), 403
    return None


def account_path(root, student, safe_name):
    """Bind a directory ID to one non-redirected configuration under the managed root."""
    base = Path(root).resolve()
    path = base / safe_name(student) / "config.ini"
    if path.resolve() != path:
        raise ValueError("账号配置不能重定向")
    return str(path)


def bind_account(options, root, safe_name):
    # Older clients send a path. Treat it only as a consistency check.
    supplied = options.get("config")
    if supplied is not None and not isinstance(supplied, str):
        raise ValueError("账号配置无效")
    student = options.get("student") or (Path(supplied).parent.name if supplied else "")
    if not isinstance(student, str) or not allowed(student) or student.strip() != student:
        raise ValueError("账号无效")
    if options.get("face_student") not in (None, "", student):
        raise ValueError("人脸素材必须属于当前学号")
    face_fields = [options.get(key) for key in ("face_student", "face_photo", "face_stem")]
    if any(face_fields) and not all(isinstance(v, str) and v.strip() for v in face_fields):
        raise ValueError("人脸素材信息不完整")
    if options.get("mode", "dry") not in ("dry", "real"):
        raise ValueError("运行模式必须是 dry 或 real")
    path = account_path(root, student, safe_name)
    if supplied and os.path.normcase(os.path.abspath(supplied)) != os.path.normcase(path):
        raise ValueError("账号与配置不匹配")
    if not os.path.isfile(path):
        raise ValueError("账号配置不存在")
    if "save_token" in options and type(options["save_token"]) is not bool:
        raise ValueError("save_token 必须为布尔值")
    return dict(options, student=student, config=path, project=os.path.dirname(path))
