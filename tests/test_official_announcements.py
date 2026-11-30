import json
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from automas_api.client import evaluate_status
from automas_api.models import CST, Maintenance, parse_timestamp
from automas_api.parser import Announcement, ParseError, detect
from automas_api.providers import arknights
from automas_api.update import build_status

FIXTURES = Path(__file__).parent / "fixtures" / "announcements"


@pytest.mark.parametrize(
    ("game", "cid", "start", "end", "kind"),
    [
        (
            "arknights",
            "5102",
            "2026-09-04T06:00:00+08:00",
            "2026-09-04T12:00:00+08:00",
            "version_update",
        ),
        (
            "arknights",
            "3032",
            "2026-06-11T18:00:00+08:00",
            "2026-06-11T18:10:00+08:00",
            "hotfix",
        ),
        (
            "endfield",
            "1164",
            "2026-09-02T06:00:00+08:00",
            "2026-09-02T12:00:00+08:00",
            "version_update",
        ),
        (
            "endfield",
            "0424",
            "2026-07-16T06:00:00+08:00",
            "2026-07-16T12:00:00+08:00",
            "version_update",
        ),
    ],
)
def test_official_announcement_window_and_opening(game, cid, start, end, kind):
    payload = json.loads((FIXTURES / f"{game}-{cid}.json").read_text())
    detail = payload["data"]
    host = "ak" if game == "arknights" else "endfield"
    url = f"https://{host}.hypergryph.com/news/{cid}"
    notice = Announcement(
        title=detail["title"],
        content=detail["data"],
        published_at=datetime.fromtimestamp(detail["displayTime"], CST),
        url=url,
    )
    start_at, end_at = parse_timestamp(start), parse_timestamp(end)
    expected = Maintenance(start_at, end_at, kind, url)

    assert detect([notice], start_at - timedelta(seconds=1)) == expected
    assert detect([notice], start_at) == expected
    assert detect([notice], end_at - timedelta(seconds=1)) == expected
    assert detect([notice], end_at) is None

    opened_at = start_at + timedelta(minutes=5)
    assert detect([notice], opened_at, opened_at=opened_at) is None
    assert detect([notice], opened_at + timedelta(minutes=1), opened_at=opened_at) is None


def test_arknights_official_feed_delivers_flash_window_to_client():
    detail = json.loads((FIXTURES / "arknights-3032.json").read_text())
    row = detail["data"]
    start = parse_timestamp("2026-06-11T18:00:00+08:00")
    end = start + timedelta(minutes=10)

    def get(url):
        parts = urlsplit(url)
        params = parse_qs(parts.query)
        assert params["code"] == ["arknights"]
        assert params["lang"] == ["zh-cn"]
        if parts.path == "/api/bulletin":
            assert params["tabs[]"] == ["0"]
            return {
                "code": 0,
                "data": {"list": [row], "current": 1, "pageSize": 20, "total": 1},
            }
        assert parts.path == "/api/bulletin/3032"
        return detail

    notices = arknights.fetch(now=start, get=get)
    status, report = build_status(
        {"schema_version": 1, "games": {}},
        now=start - timedelta(hours=1),
        providers={"arknights": lambda **kwargs: notices, "endfield": lambda **kwargs: []},
    )
    assert report["errors"] == {}
    assert status["games"]["arknights"]["maintenance"]["type"] == "hotfix"
    assert not evaluate_status(status, "arknights", now=start - timedelta(seconds=1)).skip
    assert evaluate_status(status, "arknights", now=start).skip
    assert not evaluate_status(status, "arknights", now=end).skip


def test_opening_notice_resolves_delay_without_confusing_start_and_end():
    def at(hour, minute=0):
        return datetime(2026, 11, 8, hour, minute, tzinfo=CST)

    base = Announcement(
        "11月8日停机维护公告",
        "维护时间：11月8日16:00至17:00",
        at(11),
        "https://ak.hypergryph.com/news/4915",
    )
    delay = Announcement(
        "11月8日服务器延迟开启公告",
        "原计划于11月8日16:00至17:00停机维护，服务器将延迟开启，结束时间另行通知。",
        at(16, 45),
        "https://ak.hypergryph.com/news/0786",
    )
    reopened = Announcement(
        "11月8日停机维护结束公告",
        "11月8日16:00开始的停机维护已完成，玩家可正常登录。",
        at(17, 45),
        "https://ak.hypergryph.com/news/5197",
    )
    assert detect([base, delay, reopened], at(16, 50)).end == at(17)
    assert detect([delay, reopened], at(16, 50)).end == at(17)
    with pytest.raises(ParseError, match="opening delayed without a revised time") as error:
        detect([base, delay, reopened], at(17, 5))
    assert error.value.notice == delay
    assert detect([base, delay, reopened], at(17, 45)) is None


def test_delay_with_explicit_opening_extends_the_window():
    now = parse_timestamp("2026-11-08T17:30:00+08:00")
    base = Announcement(
        "停机维护公告",
        "维护时间：11月8日16:00至17:00",
        now - timedelta(hours=6),
        "https://ak.hypergryph.com/news/1",
    )
    delay = Announcement(
        "服务器延迟开启公告",
        "开服时间延迟至18:00。",
        now - timedelta(hours=1),
        "https://ak.hypergryph.com/news/2",
    )
    expected = Maintenance(
        parse_timestamp("2026-11-08T16:00:00+08:00"),
        parse_timestamp("2026-11-08T18:00:00+08:00"),
        "extension",
        delay.url,
    )
    assert detect([delay, base], now) == expected


@pytest.mark.parametrize(
    ("title", "content", "kind"),
    [
        ("客户端热更新", "更新时间：11月8日16:00至16:10，本次更新不停服。", None),
        ("客户端热更新", "热更新于11月8日16:00至16:10进行，期间玩家会掉线。", "hotfix"),
        ("临时维护公告", "维护时间：11月8日16:00至16:10", "emergency"),
    ],
)
def test_disruptive_updates_only(title, content, kind):
    now = parse_timestamp("2026-11-08T15:00:00+08:00")
    notice = Announcement(title, content, now, "https://endfield.hypergryph.com/news/1")
    maintenance = detect([notice], now)
    assert (maintenance.kind if maintenance else None) == kind


def test_failed_parse_reports_the_original_announcement():
    now = parse_timestamp("2026-11-08T15:00:00+08:00")
    notice = Announcement(
        "停机维护公告",
        "<p>维护时间：另行通知</p><p>请留意后续公告。</p>",
        now,
        "https://ak.hypergryph.com/news/1",
    )
    status, report = build_status(
        {"schema_version": 1, "games": {}},
        now=now,
        providers={"arknights": lambda **kwargs: [notice], "endfield": lambda **kwargs: []},
    )
    assert "maintenance notice has no unambiguous time interval" in report["errors"]["arknights"]
    assert report["failed_announcements"]["arknights"] == {
        "title": notice.title,
        "url": notice.url,
        "text": "维护时间：另行通知\n请留意后续公告。",
    }
    assert status["games"]["arknights"]["maintenance"] is None
    assert "failed_announcements" not in status
