from datetime import datetime, timedelta
from urllib.parse import urlencode

from ..models import CST
from ..parser import Announcement, is_candidate

API_ROOT = "https://web-news.hypergryph.com/api/bulletin"
LOOKBACK = timedelta(days=45)
MAX_PAGES = 10


def data(payload: object) -> dict:
    if (
        not isinstance(payload, dict)
        or type(payload.get("code")) is not int
        or payload["code"] != 0
    ):
        raise ValueError("official API returned an error or an unknown envelope")
    if "status" in payload and payload["status"] != 0:
        raise ValueError("official API returned an error status")
    value = payload.get("data")
    if not isinstance(value, dict):
        raise ValueError("official API data is not an object")
    return value


def items(payload: object) -> list[dict]:
    value = data(payload).get("list")
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError("official API announcement list has an unknown shape")
    return value


def text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing or empty official field: {field}")
    return value


def identifier(value: object) -> str:
    value = text(value, "cid")
    if not value.isascii() or not value.isdigit():
        raise ValueError("invalid announcement identifier")
    return value


def epoch(value: object) -> datetime:
    if type(value) not in (int, float):
        raise ValueError("invalid official displayTime")
    return datetime.fromtimestamp(value, CST)


def fetch_website(*, now: datetime, get, code: str, tab: str, website: str) -> list[Announcement]:
    """Read recent official notices, respecting the server's actual page size."""
    params = {"lang": "zh-cn", "code": code}
    notices = []
    seen = set()
    for page in range(1, MAX_PAGES + 1):
        query = urlencode({**params, "page": page, "pageSize": 20, "tabs[]": tab})
        payload = get(f"{API_ROOT}?{query}")
        rows = items(payload)
        meta = data(payload)
        if not rows:
            raise ValueError("official feed returned an unexpected empty announcement page")
        if (
            meta.get("current") != page
            or type(meta.get("total")) is not int
            or type(meta.get("pageSize")) is not int
            or meta["pageSize"] <= 0
        ):
            raise ValueError("invalid official announcement pagination metadata")
        regular_dates = []
        fresh_ids = 0
        for row in rows:
            cid = identifier(row.get("cid"))
            published = epoch(row.get("displayTime"))
            if not row.get("sticky", False):
                regular_dates.append(published)
            if cid in seen:
                continue
            seen.add(cid)
            fresh_ids += 1
            title = text(row.get("title"), "title")
            if published < now - LOOKBACK or not is_candidate(title):
                continue
            detail = data(get(f"{API_ROOT}/{cid}?{urlencode(params)}"))
            if detail.get("cid") != cid:
                raise ValueError("official announcement detail ID differs from requested ID")
            notices.append(
                Announcement(
                    text(detail.get("title"), "title"),
                    text(detail.get("data"), "data"),
                    epoch(detail.get("displayTime")),
                    f"{website}/news/{cid}",
                )
            )
        if not fresh_ids:
            raise ValueError("official announcement pagination did not advance")
        if page * meta["pageSize"] >= meta["total"]:
            return notices
        if regular_dates and min(regular_dates) < now - LOOKBACK:
            return notices
    raise ValueError("official announcement pagination exceeded the limit; feed may be incomplete")
