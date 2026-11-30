from datetime import datetime

from ..http import get_json
from ..parser import Announcement
from .common import fetch_website


def fetch(*, now: datetime, get=get_json) -> list[Announcement]:
    return fetch_website(
        now=now,
        get=get,
        code="endfield_web",
        tab="notices",
        website="https://endfield.hypergryph.com",
    )
