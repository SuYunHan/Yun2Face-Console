# -*- coding: utf-8 -*-
"""跑步任务表（打表数据）的校验与生成。

依据（与项目 `main.py` 的实际行为一一对应，不自行发明）
------------------------------------------------------
项目把任务表交给 `_build_split_body` 时按"批"派生汇总，因此表内必须自洽：

| 派生量 | 公式（main.py:600-626） | 对任务表的要求 |
|---|---|---|
| `mileage` | 批内 末点−首点 的 `runMileage`（米） | 全表 **非递减** |
| `times` | 批内 末点−首点 的 `runTime`（秒） | 全表 **非递减** |
| `StepNumber` | 末点−首点 的 `runStep`；为负 → **直接报错停止** | 全表 **非递减** |
| `speeds` | `times/60 ÷ (mileage/1000)`，仅当 times>0 且 mileage>10m | 需要真实位移与时间 |
| `runSteps` | `StepNumber ÷ (times/60)` | — |
| `strides` | `mileage ÷ StepNumber` | `runStep` 不能全为 0（否则要靠 config strides 合成） |

点字段还必须能过 `_project_card_point` 的投影：9 个字段（isFence/isMock/point/
runMileage/runStatus/runStep/runTime/speed/ts）里，**runMileage/runTime/runStep 必须
是有限数值**（非数值会被拒绝，不会静默按 0 处理）。

生成手法沿用项目两个工具的口径：
- `tools/pace_changer.change_pace`：配速缩放 factor（**只允许 factor ≤ 1，即不能变快**，
  超出会打印"已经超越目标时间，停止放缩"），同步缩 duration / 步频 / 每点 speed、
  runTime，并把 runStep 除以 factor（步数随配速变快而减少）。
- `tools/drift.add_drift`：基于一阶高斯-马尔可夫模型（FOGM）的真实 GPS 连续定位漂移与步态抖动模拟，并按新坐标重算里程。
"""
from __future__ import annotations

import copy
import json
import math
import os
import random
from contextlib import contextmanager
from pathlib import Path

from typing import Any, Dict, List, Optional, Tuple

from task_storage import TASK_LOCK, append_history, atomic_write, move_exclusive, publish, staged_file

EARTH_RADIUS = 6371000.0
HERE = os.path.dirname(os.path.abspath(__file__))
TASK_GROUPS_FILE = os.path.join(HERE, "web_data", "task_groups.json")

TASK_GROUPS: Dict[str, str] = {
    "male": "男组",
    "female": "女组",
}
FEMALE_MILEAGE_MAX_KM = 1.5

# 跑步任务指标刚性约束
CADENCE_MIN = 60.0
CADENCE_MAX = 280.0
PACE_MIN = 3.0
PACE_MAX = 13.0
MALE_DISTANCE_MIN = 1.6
FEMALE_DISTANCE_MIN = 1.2
FEMALE_DISTANCE_MAX = 1.6


def normalize_task_group(value: Any, default: str = "") -> str:
    """将组别标识规范化为 'male'（男组）或 'female'（女组）。"""
    raw = str(value or "").strip().lower()
    if raw in ("male", "m", "boy", "boys", "男", "男组", "男生", "1"):
        return "male"
    if raw in ("female", "f", "girl", "girls", "女", "女组", "女生", "2"):
        return "female"
    return default


def task_group_label(group: Any) -> str:
    """返回组别的中文显示名称（男组 / 女组 / 未分组）。"""
    norm = normalize_task_group(group)
    if norm == "female":
        return "女组"
    if norm == "male":
        return "男组"
    return "未分组"


def load_task_groups_map(groups_file: Optional[str] = None, *, strict=False) -> Dict[str, str]:
    """Read-only listings tolerate a broken sidecar; mutations must not discard it."""
    target = Path(groups_file or TASK_GROUPS_FILE)
    try:
        with TASK_LOCK:
            raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("需要 JSON 对象")
        out = {}
        for key, value in raw.items():
            group = normalize_task_group(value)
            if group:
                out[key] = group
            elif strict:
                raise ValueError(f"{key} 的组别无效")
        return out
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        if strict:
            raise ValueError(f"分组映射读取失败，未修改文件：{exc}") from exc
        return {}


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")


def save_task_groups_map(mapping: Dict[str, str], groups_file: Optional[str] = None) -> None:
    target = groups_file or TASK_GROUPS_FILE
    clean = {str(k): normalize_task_group(v) for k, v in mapping.items()
             if normalize_task_group(v)}
    atomic_write(target, _json_bytes(clean))


@contextmanager
def _publish_groups(previous, updated, groups_file=None):
    """Caller holds TASK_LOCK. Restore the exact sidecar if file publication fails."""
    if previous == updated:
        yield
        return
    target = Path(groups_file or TASK_GROUPS_FILE)
    backup = target.read_bytes() if target.exists() else None
    save_task_groups_map(updated, groups_file)
    try:
        yield
    except Exception:
        try:
            if backup is None:
                target.unlink(missing_ok=True)
            else:
                atomic_write(target, backup)
        except OSError as exc:
            raise OSError(f"分组映射回滚失败，请检查 {target.name}：{exc}") from exc
        raise


def _write_grouped_task(path, payload, previous, groups, *, overwrite, groups_file=None):
    with staged_file(Path(path).parent, payload) as staging:
        with _publish_groups(previous, groups, groups_file):
            publish(staging, path, overwrite=overwrite)


def get_task_group(
    d: Any = None,
    filename: str = "",
    groups_map: Optional[Dict[str, str]] = None,
    default: str = "",
) -> str:
    """获取单张任务表所属组别（'male' 男组 / 'female' 女组 / '' 未分组）。

    纯手动分组模式：
    1. 任务表 JSON 内显式声明的 group / data.group 字段；
    2. web_data/task_groups.json 中按文件名记录的手动分组映射；
    取消任何基于里程阈值或文件名猜测的自动推断。
    """
    if isinstance(d, dict):
        data = d.get("data") if isinstance(d.get("data"), dict) else d
        explicit = normalize_task_group(d.get("group") or data.get("group"))
        if explicit:
            return explicit
    fname_source = filename or (d if isinstance(d, str) else (d.get("file") if isinstance(d, dict) else ""))
    fname = os.path.basename(str(fname_source or ""))
    if fname:
        gmap = groups_map if groups_map is not None else load_task_groups_map()
        if fname in gmap:
            return gmap[fname]
    return default


def infer_task_group(
    d: Any = None,
    filename: str = "",
    groups_map: Optional[Dict[str, str]] = None,
    mileage: Any = None,
    mileage_km: Any = None,
    default: str = "",
) -> str:
    """兼容旧接口：手动分组模式下直接返回手动分组结果，不进行任何自动推断。"""
    return get_task_group(d=d, filename=filename, groups_map=groups_map, default=default)


def _update_group(record, groups, name, group):
    record.pop("group", None)
    if group:
        record["data"]["group"] = groups[name] = group
    else:
        record["data"].pop("group", None)
        groups.pop(name, None)


def set_task_group(path: str, group: str, groups_file: Optional[str] = None) -> Dict[str, Any]:
    raw_grp = str(group or "").strip()
    norm = normalize_task_group(raw_grp)
    if raw_grp and not norm:
        raise ValueError(f"非法任务表组别: {group!r}（仅支持 male/男组、female/女组 或留空取消分组）")
    fname = os.path.basename(path)
    with TASK_LOCK:
        record = load_task(path)
        previous = load_task_groups_map(groups_file, strict=True)
        groups = previous.copy()
        _update_group(record, groups, fname, norm)
        payload = _json_bytes(record)
        _write_grouped_task(path, payload, previous, groups, overwrite=True, groups_file=groups_file)
    return {"file": fname, "group": norm, "group_label": task_group_label(norm)}



# ---------------------------------------------------------------- 基础
def haversine(lat1, lon1, lat2, lon2) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, [lat1, lon1, lat2, lon2])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return EARTH_RADIUS * 2 * math.asin(math.sqrt(a))


def parse_point(s: str) -> Tuple[float, float]:
    lon, lat = str(s).split(",")[:2]
    return float(lon), float(lat)


def _num(v, what: str, idx: int) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"第 {idx} 点的 {what} 不是数值：{v!r}（项目会拒绝，不会按 0 处理）")
    if not math.isfinite(f):
        raise ValueError(f"第 {idx} 点的 {what} 不是有限数：{v!r}")
    return f


def load_task(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        d = json.load(fh)
    if not isinstance(d, dict) or not isinstance(d.get("data"), dict):
        raise ValueError("任务表结构不对：需要顶层 {code,data}，data 为对象")
    if not isinstance(d["data"].get("pointsList"), list):
        raise ValueError("任务表缺少 data.pointsList")
    return d


def task_summary(path: str, groups_file: Optional[str] = None,
                 groups_map: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """列表用摘要（不做重校验，快）。"""
    d = load_task(path)
    gmap = groups_map if groups_map is not None else load_task_groups_map(groups_file)
    return _summary(d, path, os.path.getsize(path), gmap)


def _summary(d, path, size, groups):
    data = d["data"]
    pts = data["pointsList"]
    fname = os.path.basename(path)
    group = get_task_group(d, filename=fname, groups_map=groups)
    out = {
        "file": fname,
        "path": path,
        "bytes": size,
        "points": len(pts),
        "mileage": data.get("recordMileage"),
        "duration": data.get("duration"),
        "pace": data.get("recodePace"),
        "cadence": data.get("recodeCadence"),
        "raType": data.get("raType"),
        "raId": data.get("raId"),
        "studentId": data.get("studentId"),
        "studentName": data.get("studentName"),
        "fence": len(data.get("manageList") or []),
        "start": (pts[0] or {}).get("point") if pts else None,
        "end": (pts[-1] or {}).get("point") if pts else None,
        "group": group,
        "group_label": task_group_label(group),
    }
    if out["duration"] and out["mileage"] and float(out["duration"]) > 0:
        # recordMileage 单位是公里，duration 是秒
        speed = float(out["mileage"]) * 3600 / float(out["duration"])
        if not math.isfinite(speed):
            raise ValueError("平均速度超出数值范围")
        out["avg_speed_kmh"] = round(speed, 2)
    return out


def _validate_import(record):
    data = record.get("data") if isinstance(record, dict) else None
    pts = data.get("pointsList") if isinstance(data, dict) else None
    if not isinstance(pts, list) or not pts:
        raise ValueError("任务表需要非空 data.pointsList 数组")
    for i, point in enumerate(pts, 1):
        if not isinstance(point, dict) or not isinstance(point.get("point"), str):
            raise ValueError(f"第 {i} 点缺少 point 坐标")
        try:
            lon, lat = parse_point(point["point"])
            if not (math.isfinite(lon) and math.isfinite(lat)):
                raise ValueError
        except ValueError as exc:
            raise ValueError(f"第 {i} 点坐标无效") from exc
    if data.get("manageList") is not None and not isinstance(data["manageList"], list):
        raise ValueError("manageList 必须是数组")
    for key in ("recordMileage", "duration"):
        if data.get(key) is not None:
            try:
                if not math.isfinite(float(data[key])):
                    raise ValueError
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValueError(f"{key} 必须是有限数值") from exc


def _explicit_group(record):
    raw = record.get("group") or record["data"].get("group")
    group = normalize_task_group(raw)
    if raw and not group:
        raise ValueError(f"非法任务表组别: {raw!r}")
    return group


def save_history_task(root, record):
    _validate_import(record)
    if "group" in record:
        group = _explicit_group(record)
        record = dict(record, data=dict(record["data"]))
        record.pop("group")
        if group:
            record["data"]["group"] = group
    payload = _json_bytes(record)
    _summary(record, "", len(payload), {})
    return append_history(root, payload)


def import_task(path: str, record: dict, *, overwrite=False) -> dict:
    """Validate and compute the response before publishing either file."""
    _validate_import(record)
    name = os.path.basename(path)
    with TASK_LOCK:
        exists = os.path.exists(path)
        if exists and not overwrite:
            raise FileExistsError(f"已存在: {name}")
        previous = load_task_groups_map(strict=True)
        groups = previous.copy()
        if "group" in record or "group" in record["data"]:
            group = _explicit_group(record)
        elif exists:
            try:
                old = load_task(path)
            except ValueError:
                old = {}  # Explicit overwrite may repair a previously damaged file.
            group = get_task_group(old, name, previous)
        else:
            group = ""
        record = dict(record, data=dict(record["data"]))
        _update_group(record, groups, name, group)
        payload = _json_bytes(record)
        summary = _summary(record, path, len(payload), groups)
        _write_grouped_task(path, payload, previous, groups, overwrite=exists and overwrite)
        return summary


def edit_task_file(action: str, path: str, dst: Optional[str] = None):
    """Keep filename-based group assignments in sync with library file changes."""
    with TASK_LOCK:
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        previous = load_task_groups_map(strict=True)
        groups = previous.copy()
        name = os.path.basename(path)
        if action == "delete":
            groups.pop(name, None)
            with _publish_groups(previous, groups):
                os.remove(path)
            return
        if action not in ("copy", "rename") or not dst:
            raise ValueError("需要操作类型和目标名称")
        target = os.path.basename(dst)
        if os.path.exists(dst):
            raise FileExistsError(f"已存在: {target}")
        if name in previous:
            groups[target] = previous[name]
        else:
            groups.pop(target, None)
        if action == "copy":
            payload = Path(path).read_bytes()
            record = json.loads(payload.decode("utf-8"))
            _validate_import(record)
            summary = _summary(record, dst, len(payload), groups)
            _write_grouped_task(dst, payload, previous, groups, overwrite=False)
            return summary
        groups.pop(name, None)
        with _publish_groups(previous, groups):
            move_exclusive(path, dst)


def curves(path: str, max_points: int = 400) -> Dict[str, Any]:
    """给前端画曲线用的降采样序列。"""
    d = load_task(path)
    pts = d["data"]["pointsList"]
    n = len(pts)
    step = max(1, n // max_points)
    sample = pts[::step]
    def col(key, cast=float, default=0.0):
        out = []
        for p in sample:
            try:
                out.append(cast(p.get(key, default)))
            except (TypeError, ValueError):
                out.append(None)
        return out
    return {
        "t": col("runTime"),
        "mileage": col("runMileage"),
        "speed": col("speed"),
        "step": col("runStep"),
        "points_used": len(sample),
        "points_total": n,
    }


# ---------------------------------------------------------------- 校验
def validate_task(path: str, split_count: int = 10, strides_m: float = 0.8,
                  speed_range: Tuple[float, float] = (3.0, 12.0),
                  group: Optional[str] = None) -> Dict[str, Any]:
    """按项目实际消费方式做一致性校验。返回 {ok, errors[], warnings[], stats}。

    只报错、不改数据：任何一项 error 都会让项目在派生汇总时失败或产生矛盾数据。
    """
    errors: List[str] = []
    warnings: List[str] = []
    stats: Dict[str, Any] = {}
    try:
        d = load_task(path)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "errors": [str(exc)], "warnings": [], "stats": {}}
    data = d["data"]
    pts = data["pointsList"]
    stats["points"] = len(pts)

    if len(pts) < split_count:
        warnings.append(f"点数 {len(pts)} 少于一批（split_count={split_count}），"
                        "将全部作为尾批发送")

    # --- 逐点字段（收集，不提前返回：一张表可能同时有格式错和单调性错）---
    KEYS = ("isFence", "isMock", "point", "runMileage", "runStatus",
            "runStep", "runTime", "speed", "ts")
    bad_field = []
    field_errors: List[str] = []
    for i, p in enumerate(pts):
        if not isinstance(p, dict):
            field_errors.append(f"第 {i} 点不是对象")
            continue
        extra = [k for k in p if k not in KEYS]
        if extra and len(bad_field) < 2:
            bad_field.append(f"第 {i} 点多出字段 {extra}（项目会裁剪，仅提示）")
        if not p.get("point"):
            field_errors.append(f"第 {i} 点缺少 point")
        for key in ("runMileage", "runTime", "runStep", "speed"):
            try:
                _num(p.get(key, 0), key, i)
            except ValueError as exc:
                if len(field_errors) < 8:
                    field_errors.append(str(exc))
        try:
            lon, lat = parse_point(p.get("point", ""))
            if not (60.0 < lon < 150.0 and 3.0 < lat < 55.0):
                warnings.append(f"第 {i} 点坐标不在中国境内范围：{p.get('point')!r}")
        except Exception:  # noqa: BLE001
            field_errors.append(f"第 {i} 点坐标格式不是 '经度,纬度'：{p.get('point')!r}")
        if len(field_errors) >= 8:
            field_errors.append("……更多同类字段问题已省略")
            break
    errors.extend(field_errors)
    warnings.extend(bad_field)

    # --- 单调性（项目按批取差值，非单调会让 mileage/times/StepNumber 变负或倒退）---
    # 即使上面有字段错也继续算：能算的项都要报出来，便于一次改完。
    def series(key):
        vals = []
        for i, p in enumerate(pts):
            try:
                vals.append(_num(p.get(key, 0), key, i))
            except ValueError:
                vals.append(None)
        return vals

    for key, label in (("runMileage", "里程"), ("runTime", "时间"), ("runStep", "步数")):
        s = series(key)
        if any(v is None for v in s):
            continue                      # 有非数值，单调性无意义
        drops = [(i, s[i - 1], s[i]) for i in range(1, len(s)) if s[i] < s[i - 1]]
        if drops:
            i, a, b = drops[0]
            errors.append(f"{label}({key}) 在第 {i} 点回退：{a} → {b}"
                          f"（全表必须非递减，共 {len(drops)} 处）")
        stats[f"{key}_range"] = [s[0], s[-1]]

    m, t, st, sp = (series("runMileage"), series("runTime"),
                    series("runStep"), series("speed"))
    if all(v is not None for v in m):
        stats["mileage_delta"] = round(m[-1] - m[0], 2)
    stats["duration"] = data.get("duration")
    stats["recodePace"] = data.get("recodePace")
    stats["recodeCadence"] = data.get("recodeCadence")
    stats["recordMileage"] = data.get("recordMileage")
    if errors:
        return {"ok": False, "errors": errors, "warnings": warnings, "stats": stats}

    # --- 与表头字段的一致性 ---
    # 单位说明：recordMileage 是**公里**，点列 runMileage 是**米**（实测同一张表
    # recordMileage=1.78 而点列末值 1778.8）——比较前必须换算，否则会误报。
    try:
        rec_m = float(data.get("recordMileage")) * 1000.0
        delta_m = m[-1] - m[0]
        if abs(delta_m - rec_m) > max(10.0, rec_m * 0.02):
            warnings.append(f"表头 recordMileage={data.get('recordMileage')} km "
                            f"({rec_m:.0f} m) 与点列里程差 {delta_m:.0f} m 不一致"
                            "（项目按点列差值算 mileage，表头仅供参考）")
    except (TypeError, ValueError):
        warnings.append("表头缺少/非法 recordMileage")
    try:
        dur = float(data.get("duration"))
        if abs(dur - t[-1]) > max(2.0, dur * 0.02):
            warnings.append(f"表头 duration={dur:g} 与末点 runTime={t[-1]:g} 不一致；"
                            "脚本按 duration/点数 计算每批等待时间，建议对齐")
    except (TypeError, ValueError):
        warnings.append("表头缺少/非法 duration（脚本用它算等待节奏）")

    # --- 批内派生量的合理性（真正发给服务器的东西）---
    if st[-1] - st[0] <= 0:
        warnings.append("runStep 全为 0：项目将用 config 的 strides（步幅）合成累计步数；"
                        "若 strides 也未配置会直接报错停止")
    elif strides_m > 0:
        derived = (m[-1] - m[0]) / (st[-1] - st[0])
        stats["derived_stride_m"] = round(derived, 3)
        if not (0.4 <= derived <= 1.6):
            warnings.append(f"由点列推出的步幅 {derived:.2f} m/步 不常见"
                            f"（config strides={strides_m}）；step 与里程可能不匹配")
    zero_mileage_batches = 0
    for i in range(0, len(pts), split_count):
        chunk = pts[i:i + split_count]
        if len(chunk) < 2:
            continue
        dm = _num(chunk[-1]["runMileage"], "runMileage", 0) - _num(chunk[0]["runMileage"], "runMileage", 0)
        dt = _num(chunk[-1]["runTime"], "runTime", 0) - _num(chunk[0]["runTime"], "runTime", 0)
        if dm <= 10.0 or dt <= 0:
            zero_mileage_batches += 1
    if zero_mileage_batches:
        warnings.append(f"有 {zero_mileage_batches} 个批次的里程差 ≤10m 或时间差 ≤0，"
                        "该批 speeds 会被算成 0（项目公式如此）")

    sp_lo, sp_hi = min(sp), max(sp)
    stats["speed_range"] = [sp_lo, sp_hi]
    stats["speed_over_12"] = sum(1 for v in sp if v > 12.0)
    if sp_lo <= 0:
        errors.append(f"存在 speed ≤ 0 的点（最小 {sp_lo}）：配速必须为正")
    elif not (speed_range[0] <= sp_lo and sp_hi <= speed_range[1]):
        warnings.append(f"速度范围 {sp_lo}~{sp_hi} 落在常见区间 {speed_range[0]}~"
                        f"{speed_range[1]} 之外（仅提示，服务端阈值未知）")
    # speed 是**瞬时速度 km/h**（GPS 原始抖动，非配速，也非表头 recodePace）。
    # 项目发的报文体里含 speeds 汇总字段，所以个别尖峰本身不致命，只提示。
    if stats["speed_over_12"] > max(3, len(sp) * 0.02):
        warnings.append(f"有 {stats['speed_over_12']} 个点 speed > 12 km/h"
                        "（GPS 尖峰；脚本自身不改这些值，只影响观感与 speeds 汇总）")
    if len(set(round(v, 3) for v in sp)) == 1:
        warnings.append("所有点速度完全相同（缺少自然波动，可能被判异常）")

    # --- 围栏打卡点 ---
    ml = data.get("manageList")
    if not isinstance(ml, list) or not ml:
        errors.append("manageList 为空/缺失：打表任务需要围栏打卡点")
    else:
        stats["fence"] = len(ml)
        for j, item in enumerate(ml):
            if not isinstance(item, dict) or "point" not in item or "index" not in item:
                errors.append(f"manageList[{j}] 缺少 point/index 字段")
                break
        else:
            idxs = [item.get("index") for item in ml]
            if len(set(map(str, idxs))) != len(idxs):
                warnings.append("manageList 的 index 有重复")
            if str(data.get("isMorning", "")).upper() not in ("R0",):
                pass  # isMorning 与打卡无关，不判

    # --- 组别规则校验（男组 >1.6km，女组 1.2~1.6km，步频 60~280 步/min，配速 3~13 min/km）---
    norm_grp = normalize_task_group(group or data.get("group"))
    if norm_grp:
        stats["group"] = norm_grp
        stats["group_label"] = task_group_label(norm_grp)
        # 1. 步频检查
        try:
            cad_val = float(data.get("recodeCadence") or 0.0)
            if not (CADENCE_MIN <= cad_val <= CADENCE_MAX):
                errors.append(f"任务表平均步频 {cad_val:g} 步/min 必须在 {CADENCE_MIN:.0f}~{CADENCE_MAX:.0f} 步/min 之间")
        except (TypeError, ValueError):
            pass
        # 2. 配速检查
        try:
            pace_val = float(data.get("recodePace") or 0.0)
            if not (PACE_MIN <= pace_val <= PACE_MAX):
                errors.append(f"任务表配速 {pace_val:g} min/km 必须在 {PACE_MIN:.0f}~{PACE_MAX:.0f} min/km 之间")
        except (TypeError, ValueError):
            pass
        # 3. 距离检查
        try:
            dist_val = float(data.get("recordMileage") or 0.0)
            if norm_grp == "male":
                if dist_val <= MALE_DISTANCE_MIN:
                    errors.append(f"男组任务表距离必须 > {MALE_DISTANCE_MIN:.1f}km（当前为 {dist_val:.2f}km）")
            elif norm_grp == "female":
                if not (FEMALE_DISTANCE_MIN < dist_val < FEMALE_DISTANCE_MAX):
                    errors.append(f"女组任务表距离必须在 {FEMALE_DISTANCE_MIN:.1f}km 至 {FEMALE_DISTANCE_MAX:.1f}km 之间（当前为 {dist_val:.2f}km）")
        except (TypeError, ValueError):
            pass

    return {"ok": not errors, "errors": errors, "warnings": warnings, "stats": stats}


# ---------------------------------------------------------------- 生成
def generate_variant(src: str, dst: str, seed: Optional[int] = None,
                     target_pace: Optional[float] = None,
                     drift_deg: Optional[float] = None,
                     rebuild_mileage: bool = True) -> Dict[str, Any]:
    """由源表生成一个新表：可选配速缩放 + 坐标微小漂移 + 里程按新坐标重算。

    - 配速缩放沿用 `tools/pace_changer.change_pace` 的口径：factor = 目标/当前，
      **factor > 1 直接拒绝**（与项目一样不允许"改快"）。
    - 漂移：全表加微小偏移（历史单表派生工具）。
    - rebuild_mileage：把每点 runMileage 按新坐标累积重算，使表内自洽。
    """
    d = load_task(src)
    out = copy.deepcopy(d)
    data = out["data"]
    pts = data["pointsList"]
    rng = random.Random(seed)
    notes: List[str] = []
    stats: Dict[str, Any] = {}

    # 1) 坐标漂移
    if drift_deg is None:
        drift = rng.uniform(-1e-9, 1e-9)
    else:
        drift = float(drift_deg) * rng.choice((-1, 1)) if drift_deg < 0 else float(drift_deg)
    if drift:
        coords = []
        for p in pts:
            lon, lat = parse_point(p["point"])
            coords.append((lon + drift, lat + drift))
            p["point"] = f"{lon + drift},{lat + drift}"
        notes.append(f"坐标整体漂移 {drift:+.3e} 度（≈{abs(drift) * 111000:.2f} 米）")
        stats["drift_deg"] = drift

    # 2) 配速缩放（口径同 pace_changer）
    if target_pace:
        cur = float(data.get("recodePace") or 0)
        if cur <= 0:
            raise ValueError("源表 recodePace 非法，无法按配速缩放")
        factor = float(target_pace) / cur
        if factor > 1:
            raise ValueError(
                f"目标配速 {target_pace} 比当前 {cur} 更快"
                f"（配速数字越小越快；factor={factor:.3f} > 1）。项目 pace_changer 的口径是"
                "只允许变慢，超出会直接停止放缩。请把目标配速设得更大（例如 9.0），"
                "或直接沿用原表")
        data["recodePace"] = round(float(target_pace), 2)
        data["duration"] = int(factor * float(data["duration"]))
        data["recodeCadence"] = int(float(data["recodeCadence"]) / factor)
        for p in pts:
            p["speed"] = round(float(p["speed"]) * factor, 2)
            p["runTime"] = str(int(float(p["runTime"]) * factor))
            p["runStep"] = str(int(float(p["runStep"]) / factor))
        notes.append(f"配速 {cur} → {target_pace}（factor={factor:.4f}）："
                     f"时长 {data['duration']}s、步频 {data['recodeCadence']}")
        stats["pace_factor"] = factor

    # 3) 里程按新坐标重算（表内自洽）
    if rebuild_mileage and (drift or target_pace):
        prev = None
        cum = 0.0
        for i, p in enumerate(pts):
            lon, lat = parse_point(p["point"])
            if prev is not None:
                cum += haversine(prev[1], prev[0], lat, lon)
            prev = (lon, lat)
            p["runMileage"] = str(cum)
        data["recordMileage"] = round(cum / 10) / 100
        notes.append(f"每点 runMileage 与表头 recordMileage 已按新坐标重算"
                     f"（{data['recordMileage']} km）")
        stats["recordMileage"] = data["recordMileage"]

    with open(dst, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
    return {"ok": True, "path": dst, "notes": notes, "stats": stats,
            "summary": task_summary(dst)}


# ---------------------------------------------------------------- 男女组指标刚性约束随机化
def randomize_task_data(task_dict: Dict[str, Any], group: str = "",
                        seed: Optional[int] = None,
                        target_pace: Optional[float] = None,
                        target_cadence: Optional[float] = None,
                        target_distance: Optional[float] = None,
                        drift_deg: Optional[float] = None) -> Dict[str, Any]:
    """对任务表数据进行随机化处理，并严格确保男女组指标约束：
    1. 男组：平均步频在 60 步/min 至 280 步/min 之间，配速在 3 min/km 至 13 min/km 之间，距离 > 1.6km；
    2. 女组：平均步频在 60 步/min 至 280 步/min 之间，配速在 3 min/km 至 13 min/km 之间，距离 > 1.2km 且 < 1.6km；
    并对坐标施加微漂移与每点微小抖动，同时保持时间、步数、里程与表头完全自洽。
    """
    out = copy.deepcopy(task_dict)
    data = out.get("data", {})
    pts = data.get("pointsList", [])
    if not pts:
        return out
    rng = random.Random(seed)
    norm_grp = normalize_task_group(group or data.get("group"))

    # 1. 确定目标距离 D (km)
    cur_dist = float(data.get("recordMileage") or 0.0)
    try:
        pts_last_m = float(pts[-1].get("runMileage", 0.0)) / 1000.0
    except (TypeError, ValueError):
        pts_last_m = 0.0
    if cur_dist <= 0:
        cur_dist = pts_last_m if pts_last_m > 0 else (1.70 if norm_grp == "male" else 1.35)

    if target_distance is not None:
        D = float(target_distance)
    else:
        if norm_grp == "male":
            if cur_dist > MALE_DISTANCE_MIN:
                D = max(MALE_DISTANCE_MIN + 0.01, round(cur_dist * rng.uniform(0.985, 1.015), 3))
            else:
                D = round(rng.uniform(1.65, 1.80), 3)
        elif norm_grp == "female":
            if FEMALE_DISTANCE_MIN < cur_dist < FEMALE_DISTANCE_MAX:
                D = min(FEMALE_DISTANCE_MAX - 0.02, max(FEMALE_DISTANCE_MIN + 0.02, round(cur_dist * rng.uniform(0.99, 1.02), 3)))
            else:
                D = round(rng.uniform(1.25, 1.45), 3)
        else:
            D = max(0.1, round(cur_dist * rng.uniform(0.99, 1.01), 3))

    # 刚性距离边界保障
    if norm_grp == "male":
        if D <= MALE_DISTANCE_MIN:
            D = MALE_DISTANCE_MIN + 0.02
    elif norm_grp == "female":
        if D <= FEMALE_DISTANCE_MIN:
            D = FEMALE_DISTANCE_MIN + 0.02
        elif D >= FEMALE_DISTANCE_MAX:
            D = FEMALE_DISTANCE_MAX - 0.02

    # 2. 目标配速 P (min/km)
    cur_pace = float(data.get("recodePace") or 0.0)
    if target_pace is not None:
        P = float(target_pace)
    else:
        if cur_pace > 0:
            P = round(cur_pace * rng.uniform(0.94, 1.06), 2)
        else:
            P = round(rng.uniform(6.5, 9.5), 2)
    P = max(PACE_MIN + 0.05, min(PACE_MAX - 0.05, round(P, 2)))

    # 3. 目标步频 C (步/min)
    cur_cadence = float(data.get("recodeCadence") or 0.0)
    if target_cadence is not None:
        C = float(target_cadence)
    else:
        if cur_cadence > 0:
            C = round(cur_cadence * rng.uniform(0.95, 1.05), 1)
        else:
            C = round(rng.uniform(120.0, 160.0), 1)
    C = max(CADENCE_MIN + 5.0, min(CADENCE_MAX - 5.0, round(C, 1)))

    # 4. 计算并微调总时长与总步数
    T = int(round(P * 60.0 * D))
    P_actual = round((T / 60.0) / D, 2)
    if P_actual < PACE_MIN:
        T = int(math.ceil((PACE_MIN + 0.05) * 60.0 * D))
        P_actual = round((T / 60.0) / D, 2)
    elif P_actual > PACE_MAX:
        T = int(math.floor((PACE_MAX - 0.05) * 60.0 * D))
        P_actual = round((T / 60.0) / D, 2)

    S_total = int(round(C * (T / 60.0)))
    C_actual = int(round(S_total * 60.0 / T))
    if C_actual < CADENCE_MIN:
        S_total = int(math.ceil((CADENCE_MIN + 5.0) * T / 60.0))
        C_actual = int(round(S_total * 60.0 / T))
    elif C_actual > CADENCE_MAX:
        S_total = int(math.floor((CADENCE_MAX - 5.0) * T / 60.0))
        C_actual = int(round(S_total * 60.0 / T))

    # 5. 坐标微漂移
    if drift_deg is None:
        drift_lon = rng.uniform(-0.00002, 0.00002)
        drift_lat = rng.uniform(-0.00002, 0.00002)
    else:
        drift_lon = float(drift_deg) * rng.choice((-1, 1))
        drift_lat = float(drift_deg) * rng.choice((-1, 1))

    N = len(pts)
    orig_m = []
    for p in pts:
        try:
            orig_m.append(float(p.get("runMileage", 0.0)))
        except (TypeError, ValueError):
            orig_m.append(0.0)
    if orig_m[-1] <= 0:
        orig_m = [i * (D * 1000.0 / max(1, N - 1)) for i in range(N)]

    orig_t = []
    for p in pts:
        try:
            orig_t.append(float(p.get("runTime", 0.0)))
        except (TypeError, ValueError):
            orig_t.append(0.0)
    if orig_t[-1] <= 0:
        orig_t = [i * (T / max(1, N - 1)) for i in range(N)]

    total_m = round(D * 1000.0, 1)
    scale_m = total_m / orig_m[-1] if orig_m[-1] > 0 else 1.0
    scale_t = T / orig_t[-1] if orig_t[-1] > 0 else 1.0

    last_m_val = 0.0
    last_t_val = 0
    last_s_val = 0

    for i in range(N):
        p = pts[i]
        lon, lat = parse_point(p["point"])
        jx = rng.gauss(0, 1e-7)
        jy = rng.gauss(0, 1e-7)
        p["point"] = f"{lon + drift_lon + jx:.8f},{lat + drift_lat + jy:.8f}"

        if i == 0:
            m_val = 0.0
            t_val = 0
            s_val = 0
        elif i == N - 1:
            m_val = total_m
            t_val = T
            s_val = S_total
        else:
            m_val = round(orig_m[i] * scale_m, 1)
            if m_val < last_m_val:
                m_val = last_m_val
            t_val = int(round(orig_t[i] * scale_t))
            if t_val < last_t_val:
                t_val = last_t_val
            s_val = int(round((m_val / total_m) * S_total)) if total_m > 0 else 0
            if s_val < last_s_val:
                s_val = last_s_val

        p["runMileage"] = str(m_val)
        p["runTime"] = str(t_val)
        p["runStep"] = str(s_val)

        if i == 0:
            p["speed"] = round(float(p.get("speed") or 6.0), 2)
        else:
            dm = m_val - last_m_val
            dt = t_val - last_t_val
            if dt > 0 and dm > 0:
                v = round((dm / dt) * 3.6, 2)
            else:
                v = round(float(p.get("speed") or 6.0), 2)
            p["speed"] = max(0.5, min(25.0, v))

        last_m_val = m_val
        last_t_val = t_val
        last_s_val = s_val

    data["recordMileage"] = round(D, 2)
    data["duration"] = T
    data["recodePace"] = P_actual
    data["recodeCadence"] = C_actual
    if norm_grp:
        data["group"] = norm_grp

    return out


def randomize_task(src: str, dst: str, group: str = "",
                   seed: Optional[int] = None,
                   target_pace: Optional[float] = None,
                   target_cadence: Optional[float] = None,
                   target_distance: Optional[float] = None,
                   drift_deg: Optional[float] = None) -> Dict[str, Any]:
    """读取任务表文件，执行符合男女组约束的随机化，并写出到目标路径。"""
    d = load_task(src)
    norm_grp = normalize_task_group(group) or get_task_group(d, filename=os.path.basename(src))
    out = randomize_task_data(d, group=norm_grp, seed=seed,
                              target_pace=target_pace,
                              target_cadence=target_cadence,
                              target_distance=target_distance,
                              drift_deg=drift_deg)
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    tmp = dst + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, dst)
    return out
