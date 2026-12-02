from datetime import date

import web_app

from web_app import summarize_semester_runs


def test_summarize_semester_runs_counts_morning_evening_qualified_and_total():
    runs = {
        "data": {
            "rank": [{
                "rankList": [
                    {"isMorning": "Y", "isQualified": "1"},
                    {"isMorning": "N", "isQualified": "1"},
                    {"recordEndTime": "2026-10-13 22:10:00", "isQualified": "0"},
                ]
            }]
        }
    }
    result = summarize_semester_runs(
        {"key": "2026-2027 学年 第一学期", "sjd": "2026.09.01-2027.01.31"},
        runs,
        today=date(2026, 10, 14),
    )
    assert result == {
        "semester": "2026-2027 学年 第一学期",
        "total": 3,
        "morning": 1,
        "evening": 2,
        "morning_effective": 1,
        "evening_effective": 1,
        "effective": 2,
        "qualified": 2,
        "unqualified": 1,
    }


def test_summarize_semester_runs_prefers_effective_num_for_morning_and_evening():
    """服务端返回 effectiveNum 字段时，早/晚有效次数严格按 effectiveNum > 0 口径统计。"""
    runs = {
        "data": {
            "rank": [{
                "rankList": [
                    {"recordEndTime": "2026-12-01 07:15:00", "isQualified": "1", "effectiveNum": 1},
                    {"recordEndTime": "2026-12-01 07:45:00", "isQualified": "2", "effectiveNum": 0},
                    {"recordEndTime": "2026-12-01 19:20:00", "isQualified": "1", "effectiveNum": None},
                    {"recordEndTime": "2026-12-02 19:30:00", "isQualified": "1", "effectiveNum": 1},
                    {"recordEndTime": "2026-12-02 20:10:00", "isQualified": "2", "effectiveNum": None},
                ]
            }]
        }
    }
    result = summarize_semester_runs(
        {"key": "2026-2027 学年 第一学期"},
        runs,
        today=date(2026, 12, 2),
    )
    assert result == {
        "semester": "2026-2027 学年 第一学期",
        "total": 5,
        "morning": 2,
        "evening": 3,
        "morning_effective": 1,
        "evening_effective": 1,
        "effective": 2,
        "qualified": 3,
        "unqualified": 2,
    }


def test_statistics_client_uses_isolated_account_context():
    source = web_app.fetch_student_statistics.__code__
    names = set(source.co_names)
    assert "AccountContext" in names
    assert "from_config" in names
    assert "set_args" not in names
    assert "default_client" not in names
    assert "_load_main_module" not in names
