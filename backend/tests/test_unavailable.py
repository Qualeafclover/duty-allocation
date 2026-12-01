"""非番の日程の入力チェック。API を通さず、受け付ける形式とエラーを直接確かめる"""
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.main import UnavailableCreate, check_unavailable

# 日時はタイムゾーンなしの日本時間
START = datetime(2030, 6, 3, 9, 0)


def entry(start=START, end=START + timedelta(hours=3), details=""):
    return UnavailableCreate(start_dt=start, end_dt=end, details=details)


def test_valid_entry_passes():
    check_unavailable(entry())


def test_entry_keeps_the_time_as_written():
    body = UnavailableCreate(start_dt="2030-06-03T09:00:00", end_dt="2030-06-03T12:00:00")
    assert (body.start_dt, body.end_dt) == (datetime(2030, 6, 3, 9, 0), datetime(2030, 6, 3, 12, 0))


@pytest.mark.parametrize("start", ["2030-06-03T09:00:00+09:00", "2030-06-03T00:00:00Z"])
def test_datetime_with_timezone_is_rejected(start):
    # タイムゾーン付きだと、どちらの時刻で保存すべきか混乱するので受け付けない
    with pytest.raises(ValidationError):
        UnavailableCreate(start_dt=start, end_dt="2030-06-03T12:00:00")


@pytest.mark.parametrize("end", [START, START - timedelta(minutes=1)])
def test_end_must_be_after_start(end):
    with pytest.raises(HTTPException) as error:
        check_unavailable(entry(end=end))
    assert error.value.status_code == 422
    assert "終了日時は開始日時より後" in error.value.detail


def test_memo_up_to_500_characters():
    entry(details="あ" * 500)
    with pytest.raises(ValidationError):
        entry(details="あ" * 501)
