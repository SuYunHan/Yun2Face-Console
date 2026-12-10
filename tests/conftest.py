# -*- coding: utf-8 -*-
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

FIXTURES = os.path.join(ROOT, "tests", "fixtures")


def offline_task(*, count=12, step_m=100, group=None):
    """几何与字段均为测试造值，不读取或复用用户任务表。"""
    points = [
        {"point": f"{i * step_m / 111320:.8f},0", "runStatus": "1", "speed": "10.0",
         "isFence": "Y", "isMock": False, "runMileage": i * step_m,
         "runTime": round(i * step_m * 0.36), "runStep": round(i * step_m * 0.96),
         "ts": str(1700000000 + round(i * step_m * 0.36))}
        for i in range(count)
    ]
    data = {"pointsList": points, "duration": points[-1]["runTime"],
            "recordMileage": points[-1]["runMileage"] / 1000, "recodePace": 6.0,
            "recodeCadence": 160, "recodeDislikes": 1,
            "manageList": [{"point": points[0]["point"], "marked": "Y", "index": "0"}]}
    if group is not None:
        data["group"] = group
    return {"ok": True, "code": 200, "data": data}


@pytest.fixture
def offline_task_dir(tmp_path):
    folder = tmp_path / "tasks_fixture"
    folder.mkdir()
    (folder / "offline.json").write_text(json.dumps(offline_task()), encoding="utf-8")
    return str(folder)


@pytest.fixture(autouse=True)
def _restore_cwd():
    """main.py 导入时有 chdir 副作用（保留），测试之间恢复目录。"""
    cwd = os.getcwd()
    yield
    os.chdir(cwd)
