import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo('Europe/Moscow')
MONTHS = 'jan feb mar apr may jun jul aug sep oct nov dec'.split()


class SourceError(ValueError):
    pass


def normalize(value: object) -> str:
    return ' '.join(str(value).split()) if value is not None else ''


def https_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return parsed.scheme == 'https' and bool(parsed.hostname) and not parsed.username and not parsed.password
    except ValueError:
        return False


def now_moscow() -> datetime:
    return datetime.now(MOSCOW)


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def parse_deadline(value: str, academic_year: int = 2026) -> str | None:
    value = normalize(value).strip('() ')
    if not value or value.casefold() in ('-', '–', '—', 'tba', 'tbd', 'срок уточняется'):
        return None
    if re.fullmatch(r'(?:\d{1,4}|\?+|x+)(?:[./-](?:\d{1,4}|\?+|x+)){1,2}(?: \d{1,2}:\d{2})?', value, re.I) and re.search(r'[?x]', value, re.I):
        return None
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            return date.fromisoformat(value).isoformat()
        if re.match(r'^\d{4}-\d{2}-\d{2}[ T]', value):
            dt = datetime.fromisoformat(value)
            return (dt.astimezone(MOSCOW) if dt.tzinfo else dt.replace(tzinfo=MOSCOW)).isoformat(timespec='minutes')
        match = re.fullmatch(r'(\d{1,2})[./](\d{1,2})(?:[./](\d{2}|\d{4}))?(?:\s+(\d{1,2}):(\d{2}))?', value)
        if match:
            day, month, year, hour, minute = match.groups()
            year = int(year) if year else academic_year + (int(month) < 9)
            year = year + 2000 if year < 100 else year
            if hour is not None:
                return datetime(year, int(month), int(day), int(hour), int(minute), tzinfo=MOSCOW).isoformat(timespec='minutes')
            return date(year, int(month), int(day)).isoformat()
        match = re.fullmatch(r'([A-Za-z]+)\.? (\d{1,2})(?:,? (\d{4}))?', value)
        if match:
            month_name, day, year = match.groups()
            month = MONTHS.index(month_name[:3].lower()) + 1
            return date(int(year) if year else academic_year + (month < 9), month, int(day)).isoformat()
    except ValueError as exc:
        raise SourceError('Некорректная дата') from exc
    raise SourceError('Неизвестный формат даты')


def deadline_label(value: str | None) -> str:
    if value is None:
        return 'срок уточняется'
    if len(value) == 10:
        return date.fromisoformat(value).strftime('%d.%m.%Y')
    return datetime.fromisoformat(value).strftime('%d.%m.%Y, %H:%M МСК')


def upcoming(value: str | None, now: datetime) -> bool:
    if value is None:
        return True
    if len(value) == 10:
        return date.fromisoformat(value) >= now.date()
    return datetime.fromisoformat(value) >= now


@dataclass(frozen=True)
class Assignment:
    course: str
    key: str
    audience: str
    title: str
    deadline: str | None
    url: str


@dataclass(frozen=True)
class Grade:
    key: str
    title: str
    value: str | None
    maximum: str | None = None
    status: str | None = None
    ranking: dict | None = None


@dataclass(frozen=True)
class PersonalTask:
    key: str
    title: str
    deadline: str | None
    url: str
