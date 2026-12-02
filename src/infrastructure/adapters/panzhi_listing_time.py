"""Parse an explicit publication time displayed on a Panzhi product detail page."""

import re
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone


_CHINA_TIME = timezone(timedelta(hours=8))
_LABEL = r"(?:商品)?(?:上架|发布)(?:时间|日期)"
_LISTING_TIME = re.compile(
    rf"(?:^|[，；;|｜])[ \t]*(?:【{_LABEL}】|{_LABEL})\s*[:：]?\s*"
    r"(?P<text>(?P<date>[0-9]{4}(?:-[0-9]{1,2}-[0-9]{1,2}|/[0-9]{1,2}/[0-9]{1,2}|年[0-9]{1,2}月[0-9]{1,2}日))"
    r"(?:T|\s+)(?P<hour>[0-9]{1,2})[:：](?P<minute>[0-9]{2})"
    r"(?:[:：](?P<second>[0-9]{2})(?:\.(?P<fraction>[0-9]{1,6}))?)?"
    r"(?:[ \t]*(?P<offset>Z|[+-][0-9]{2}:?[0-9]{2}))?)"
    r"(?=[ \t]*(?:$|[，。；;|｜]))",
    re.MULTILINE,
)


def _parse_match(match: re.Match[str]) -> datetime:
    year, month, day = (int(value) for value in re.findall(r"[0-9]+", match["date"]))
    offset_text = match["offset"]
    tz = _CHINA_TIME
    if offset_text == "Z":
        tz = timezone.utc
    elif offset_text:
        offset_digits = offset_text[1:].replace(":", "")
        hours, minutes = int(offset_digits[:2]), int(offset_digits[2:])
        if hours > 23 or minutes > 59:
            raise ValueError("Invalid listing time offset")
        offset = timedelta(hours=hours, minutes=minutes)
        tz = timezone(-offset if offset_text[0] == "-" else offset)
    return datetime(
        year, month, day, int(match["hour"]), int(match["minute"]), int(match["second"] or 0),
        int((match["fraction"] or "").ljust(6, "0")), tzinfo=tz,
    )


def extract_listing_time(fragments: Iterable[str]) -> tuple[datetime | None, str | None]:
    evidence = {}
    for match in _LISTING_TIME.finditer("\n".join(fragments)):
        try:
            value = _parse_match(match)
        except ValueError:
            continue
        evidence.setdefault(value, " ".join(match["text"].split()))
    if len(evidence) != 1:
        return None, None
    return next(iter(evidence.items()))
