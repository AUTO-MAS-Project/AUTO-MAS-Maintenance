"""Conservative parsing of Chinese mainland maintenance announcements.

Uncertain maintenance notices raise ParseError; callers publish fail-open state
and surface the error for an operator to supply an override.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from html.parser import HTMLParser

from .models import CST, Maintenance, aware


@dataclass(frozen=True)
class Announcement:
    title: str
    content: str
    published_at: datetime
    url: str
    updated_at: datetime | None = None


class ParseError(ValueError):
    def __init__(self, message: str, *, notice: Announcement | None = None):
        super().__init__(f"{notice.url}: {message}" if notice else message)
        self.notice = notice


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        if tag in {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)
        if tag in {"p", "div", "li", "h1", "h2", "h3", "h4", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain_text(html: str, *, normalize: bool = True) -> str:
    parser = _Text()
    parser.feed(html)
    text = "".join(parser.parts).replace("\\n", "\n")
    if normalize:
        text = unicodedata.normalize("NFKC", text)
    return "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())


def is_candidate(title: str) -> bool:
    return bool(
        re.search(
            r"维护|停机|停服|闪断|热更新|版本.*更新|更新预告|提前开服|恢复(?:正常)?登录|开服时间"
            r"|服务器.{0,8}(?:提前|延迟|延期|推迟)开启",
            title,
        )
    )


DATE = r"(?:(?:\d{4})\s*[年/.-]\s*)?\d{1,2}\s*[月/.-]\s*\d{1,2}\s*日?"
CLOCK = r"\d{1,2}:\d{2}(?::\d{2})?"
RANGE = re.compile(
    rf"(?P<start_date>{DATE})\s*(?P<start_time>{CLOCK})\s*"
    rf"(?:[-~～—–至到])+\s*(?:(?P<end_date>{DATE})\s*)?(?P<end_time>{CLOCK})"
)
END = re.compile(
    rf"(?:延长至|延迟至|延期至|推迟至|提前至|预计(?:将)?于|已于|将于)\s*"
    rf"(?:(?P<date>{DATE})\s*)?(?P<time>{CLOCK})"
)
DELAY = re.compile(r"延长|延期|延迟|推迟")
AMENDMENT = re.compile(
    rf"{DELAY.pattern}|提前(?:开服|开启)|维护(?:已|现已)?(?:结束|完成)|恢复(?:正常)?登录|开服时间调整"
)
OPENING = re.compile(r"维护(?:已|现已)?(?:结束|完成)|开服|服务器.{0,10}开启|恢复(?:正常)?登录")
CONFIRMED_OPEN = re.compile(
    r"维护.{0,10}(?:现已|已经|已)(?:结束|完成)|玩家(?:现已?|已)?可正常.{0,4}登录"
    r"|已恢复(?:正常)?登录"
)
REFERENCED_START = re.compile(
    rf"(?P<date>{DATE})\s*(?P<time>{CLOCK})\s*(?:开启|开始)的.{0, 12}维护"
)
NO_DOWNTIME = re.compile(r"不停[服机]|无需停[服机]|不影响.{0,8}(?:登录|正常游戏)")
DISRUPTION = re.compile(r"停机|停服|闪断|掉线|无法.{0,4}登录")
CONTEXT = re.compile(r"停机|停服|闪断|维护时间|更新维护|临时维护|紧急维护|服务器.{0,12}维护")
HEADER = re.compile(r"(?:维护|停机|停服|闪断|更新)(?:更新|维护)?时间\s*[:：]?$")
MAX_WINDOW = timedelta(hours=48)


def _date(value: str, anchor: datetime) -> datetime:
    parts = [int(x) for x in re.findall(r"\d+", value)]
    if len(parts) == 3:
        return datetime(*parts, tzinfo=CST)
    # An omitted year is anchored to the publication date, never the polling year.
    choices = []
    for year in (anchor.year - 1, anchor.year, anchor.year + 1):
        try:
            choices.append(datetime(year, *parts, tzinfo=CST))
        except ValueError:
            continue
    if not choices:
        raise ParseError("invalid month/day")
    return min(choices, key=lambda d: abs(d - anchor))


def _time(day: datetime, value: str) -> datetime:
    parts = [int(x) for x in value.split(":")]
    return day.replace(hour=parts[0], minute=parts[1], second=parts[2] if len(parts) > 2 else 0)


def _range(match: re.Match, published: datetime) -> tuple[datetime, datetime]:
    start = _time(_date(match["start_date"], published), match["start_time"])
    end_day = _date(match["end_date"], start) if match["end_date"] else start
    end = _time(end_day, match["end_time"])
    if not match["end_date"] and end < start:
        end += timedelta(days=1)
    if not timedelta(0) < end - start <= MAX_WINDOW:
        raise ParseError("automatic maintenance interval must be between 0 and 48 hours")
    return start, end


def _maintenance_ranges(text: str, title: str, published: datetime):
    lines = text.splitlines()
    found = set()
    for index, line in enumerate(lines):
        previous = lines[index - 1] if index else ""
        has_context = CONTEXT.search(line) or (HEADER.search(previous) and is_candidate(title))
        if "热更新" in title and DISRUPTION.search(text):
            has_context = has_context or "热更新" in line
        if not has_context:
            continue
        # These paragraphs contain reward/event windows, not server downtime.
        if re.search(r"补偿范围|发放时间|领取时间|活动时间|兑换时间", line + previous):
            continue
        for match in RANGE.finditer(line):
            found.add(_range(match, published))
    return found


def _revised_end(text: str, published: datetime) -> datetime | None:
    values = {
        _time(_date(match["date"], published) if match["date"] else published, match["time"])
        for clause in re.split(r"[。;，,\n]", text)
        if OPENING.search(clause) or re.search(r"延长至|延迟至|延期至|推迟至|提前至", clause)
        for match in END.finditer(clause)
    }
    if len(values) > 1:
        raise ParseError("ambiguous revised opening time")
    return values.pop() if values else None


def detect(
    announcements: list[Announcement], now: datetime, *, opened_at: datetime | None = None
) -> Maintenance | None:
    """Apply notices chronologically, then expose an active or earliest future window."""
    aware(now)
    if opened_at is not None and aware(opened_at) > now:
        raise ValueError("opened_at cannot be in the future")
    windows: list[Maintenance] = []
    pending_delays: dict[datetime, Announcement] = {}
    ordered = sorted(
        announcements,
        key=lambda item: (
            item.updated_at or item.published_at,
            bool(AMENDMENT.search(item.title)),
            item.url,
        ),
    )
    for notice in ordered:
        if notice.published_at > now or not is_candidate(notice.title):
            continue
        try:
            text = plain_text(notice.content)
            title = plain_text(notice.title)
            published = aware(notice.published_at).astimezone(CST)
            # Non-disruptive hot updates do not constitute maintenance.
            description = title + "\n" + text
            disruptive = DISRUPTION.search(NO_DOWNTIME.sub("", description))
            if NO_DOWNTIME.search(description) and not disruptive:
                continue
            if "热更新" in title and not disruptive:
                continue
            spans = _maintenance_ranges(text, title, published)
            amendment = AMENDMENT.search(title)
            if amendment:
                confirmed_open = CONFIRMED_OPEN.search(text)
                end = _revised_end(text, published)
                referenced = REFERENCED_START.search(text)
                starts = {start for start, _ in spans}
                if referenced:
                    starts = {_time(_date(referenced["date"], published), referenced["time"])}
                bases = [
                    w
                    for w in windows
                    if (w.start in starts if starts else w.start <= published)
                    and timedelta(0) < (end or published) - w.start <= MAX_WINDOW
                ]
                if confirmed_open and not bases:
                    # The notice may outlive its original maintenance announcement.
                    continue
                if len(bases) == 1:
                    base = bases[0]
                    if confirmed_open:
                        end = min(end or published, published)
                    if end is None and not DELAY.search(title) and len(spans) == 1:
                        _, end = next(iter(spans))
                    if end is None and not DELAY.search(title):
                        raise ParseError("amendment has no explicit opening time")
                    if end is None:
                        pending_delays[base.start] = notice
                        continue
                    pending_delays.pop(base.start, None)
                    windows.remove(base)
                    windows.append(Maintenance(base.start, end, "extension", notice.url))
                    continue
                if end is not None or len(bases) > 1:
                    raise ParseError("cannot uniquely associate amendment with maintenance")
                if not spans:
                    raise ParseError("amendment has no explicit opening time")
                if DELAY.search(title):
                    if len(spans) != 1:
                        raise ParseError("cannot uniquely associate amendment with maintenance")
                    start, original_end = next(iter(spans))
                    windows.append(Maintenance(start, original_end, "version_update", notice.url))
                    pending_delays[start] = notice
                    continue
            if not spans:
                if CONTEXT.search(text) or disruptive or "维护" in title:
                    raise ParseError("maintenance notice has no unambiguous time interval")
                continue
            if len(spans) != 1:
                raise ParseError("maintenance notice contains conflicting time intervals")
            start, end = spans.pop()
            kind = (
                "extension"
                if amendment
                else (
                    "hotfix"
                    if re.search(r"闪断|热更新", title) or "闪断" in text
                    else ("emergency" if re.search(r"临时|紧急", title) else "version_update")
                )
            )
            # Later notices for the same start supersede pre-announcements.
            windows = [w for w in windows if w.start != start]
            pending_delays.pop(start, None)
            windows.append(Maintenance(start, end, kind, notice.url))
        except ValueError as exc:
            raise ParseError(str(exc), notice=notice) from exc
    for window in windows:
        if (
            window.start in pending_delays
            and window.end <= now < window.start + MAX_WINDOW
            and (opened_at is None or window.start > opened_at)
        ):
            raise ParseError(
                "opening delayed without a revised time", notice=pending_delays[window.start]
            )
    relevant = sorted(
        (w for w in windows if w.end > now and (opened_at is None or w.start > opened_at)),
        key=lambda w: w.start,
    )
    if not relevant:
        return None
    selected = relevant[0]
    # Fold touching/overlapping windows so the minimal single-window protocol
    # cannot resume tasks in the middle of a second known maintenance.
    for window in relevant[1:]:
        if window.start > selected.end:
            break
        if window.end > selected.end:
            selected = Maintenance(selected.start, window.end, window.kind, window.url)
    return selected
