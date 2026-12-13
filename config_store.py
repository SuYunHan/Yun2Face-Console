"""Read-modify-write INI transactions shared by the console and CLI."""
import configparser
import hmac
import io
import os
import threading
from contextlib import contextmanager
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from task_storage import atomic_write, publish, staged_file

# A restart deliberately invalidates open forms; no raw hash of credentials is exposed.
_VERSION_KEY = os.urandom(32)


class ConfigConflict(ValueError):
    """The file changed since this console form was loaded."""


class ConfigDataError(Exception):
    """A persisted config cannot be safely read."""


def config_version(path, data):
    name = os.fsencode(os.path.normcase(str(Path(path).resolve())))
    return hmac.digest(_VERSION_KEY, name + b"\0" + data, "sha256").hex()


_PASSWORD_PREFIX = "fernet:v1:"
_KEY_PATH = Path(__file__).resolve().parent / "web_data" / "private" / "login.key"


def runtime_config(path, *, dry_run=False):
    """Keep the checked-in example read-only; never overwrite a local configuration."""
    path = Path(path)
    sample = path.with_name("config.example.ini")
    if not path.exists() and sample.is_file():
        if dry_run:
            return str(sample)
        with staged_file(path.parent, sample.read_bytes()) as staged:
            try:
                publish(staged, path, overwrite=False)
            except FileExistsError:
                pass
    return str(path)


def _cipher(create=False):
    # An externally managed key takes precedence. Never replace a lost key on read.
    try:
        if "YUN_CREDENTIAL_KEY" in os.environ:
            return Fernet(os.environ["YUN_CREDENTIAL_KEY"].encode("ascii"))
        if create and not _KEY_PATH.exists():
            _KEY_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with staged_file(_KEY_PATH.parent, Fernet.generate_key()) as staged:
                try:
                    publish(staged, _KEY_PATH, overwrite=False)
                except FileExistsError:
                    pass  # Another writer won the exclusive publication.
        if os.name != "nt" and _KEY_PATH.stat().st_mode & 0o077:
            raise ValueError("unsafe key permissions")
        return Fernet(_KEY_PATH.read_bytes())
    except (ValueError, OSError) as exc:
        raise ValueError("凭据密钥缺失、无效或权限不安全，未使用明文回退") from exc


def protect_password(value):
    if not value:
        return ""
    return _PASSWORD_PREFIX + _cipher(create=True).encrypt(value.encode("utf8")).decode("ascii")


def login_password(cp):
    value = cp.get("Login", "password", raw=True, fallback="")
    if not value.startswith(_PASSWORD_PREFIX):
        return value  # Legacy, migrated on the next config save.
    try:
        return _cipher().decrypt(value[len(_PASSWORD_PREFIX):].encode("ascii")).decode("utf8")
    except (InvalidToken, UnicodeError) as exc:
        raise ValueError("无法解密登录密码，请检查原凭据密钥") from exc


def _protect_legacy(cp):
    if not cp.has_section("Login"):
        return False
    key = existing_key(cp, "Login", "password")
    value = cp.get("Login", key, raw=True, fallback="")
    if not value or value.startswith(_PASSWORD_PREFIX):
        return False
    cp["Login"][key] = protect_password(value)
    return True


def _serialize(cp):
    buf = io.StringIO()
    cp.write(buf)
    return buf.getvalue().encode("utf-8")


_LOCAL_LOCKS = [threading.Lock() for _ in range(32)]


@contextmanager
def file_lock(path):
    # Lock a stable sibling: the destination inode changes on replacement.
    lock_path = os.path.normcase(os.path.abspath(path)) + ".lock"
    local = _LOCAL_LOCKS[hash(lock_path) % len(_LOCAL_LOCKS)]
    with local, open(lock_path, "a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


@contextmanager
def edit_config(path, *, expected_version=None, version_out=None):
    path = Path(path).resolve(strict=True)
    if path.name.lower().endswith(".example.ini"):
        raise ValueError("示例配置只读，请使用本地 config.ini")
    with file_lock(path):
        original = path.read_bytes()
        version = config_version(path, original)
        if expected_version is not None and expected_version != version:
            raise ConfigConflict("配置已变更，请重新读取后再保存")
        cp = configparser.ConfigParser()
        cp.optionxform = str
        try:
            cp.read_string(original.decode("utf-8-sig"))
        except (UnicodeError, configparser.Error) as exc:
            raise ConfigDataError("原配置格式异常，未覆盖") from exc
        try:
            if not cp.sections():
                raise ValueError("配置文件为空，未覆盖")
            before = {s: dict(cp.items(s, raw=True)) for s in cp.sections()}
            if _protect_legacy(cp):
                original = _serialize(cp)
            yield cp
            _protect_legacy(cp)
            if before == {s: dict(cp.items(s, raw=True)) for s in cp.sections()}:
                if version_out is not None:
                    version_out["version"] = version
                return
            data = _serialize(cp)
            # Readers are case-insensitive. Reject ambiguous duplicate keys.
            configparser.ConfigParser().read_string(data.decode("utf-8"))
        except configparser.Error as exc:
            raise ValueError("配置格式无效，未覆盖原文件") from exc
        atomic_write(str(path) + ".bak", original)
        atomic_write(path, data)
        if version_out is not None:
            version_out["version"] = config_version(path, data)


def existing_key(cp, section, name):
    return next((k for k in cp[section] if k.lower() == name.lower()), name)


def update_section(path, section, values):
    with edit_config(path) as cp:
        if not cp.has_section(section):
            cp.add_section(section)
        for key, value in values.items():
            text = str(value)
            if section == "Login" and key.lower() == "password":
                text = protect_password(text)
            cp.set(section, existing_key(cp, section, key), text)


def save_identity(path, result):
    keys = ("token", "device_id", "device_name", "uuid", "sys_edition")
    update_section(path, "User", {k: v or "" for k, v in zip(keys, result)})
