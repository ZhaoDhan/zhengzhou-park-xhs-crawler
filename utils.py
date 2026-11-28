"""Formatting, parsing and network helpers that are shared across collectors."""

from __future__ import annotations

import html
import random
import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence

from models import Comment, Note

COUNT_PATTERN = re.compile(r"(\d+(?:\.\d+)?)\s*([万千kKwW]?)")
URL_ID_PATTERN = re.compile(
    r"/(?:explore|discovery/item|note|search_result)/([0-9a-fA-F]{16,})"
)
TOKEN_PATTERN = re.compile(r"xsec_token=([^&#]+)")
DIGITS_PATTERN = re.compile(r"\d+")


def get_by_path(data: Any, path: str) -> Any:
    """Read a nested value with dotted paths, dict keys or list indexes."""
    if not path:
        return data
    current = data
    for part in path.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, (list, tuple)) and part.isdigit():
            index = int(part)
            current = current[index] if index < len(current) else None
        else:
            return None
        if current is None:
            return None
    return current


def pick(data: Any, *paths: str, default: Any = "") -> Any:
    """Return the first non-empty value found at any of the given paths."""
    for path in paths:
        value = get_by_path(data, path)
        if value not in (None, "", [], {}):
            return value
    return default


def clean_text(value: Any) -> str:
    """Strip markup and collapse whitespace without destroying line breaks."""
    if value is None:
        return ""
    text = str(value)
    text = html.unescape(text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("\u200b", "").replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def parse_count(value: Any) -> int:
    """Normalise values such as '1.2万', '3.4k', '1,234' and '赞'."""
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().replace(",", "")
    if text in {"赞", "点赞", "收藏", "评论", "-"}:
        return 0
    match = COUNT_PATTERN.search(text)
    if not match:
        digits = DIGITS_PATTERN.search(text)
        return int(digits.group()) if digits else 0
    number = float(match.group(1))
    suffix = match.group(2).lower()
    if suffix == "万" or suffix == "w":
        number *= 10000
    elif suffix == "k":
        number *= 1000
    return int(number)


def parse_time(value: Any, now: Optional[datetime] = None) -> str:
    """Convert Xiaohongshu time labels to a consistent 'YYYY-MM-DD HH:MM:SS'."""
    if value in (None, ""):
        return ""
    now = now or datetime.now()
    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds > 1e11:
            seconds /= 1000
        try:
            return datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M:%S")
        except (OSError, ValueError, OverflowError):
            return str(value)

    text = clean_text(value)
    if re.fullmatch(r"\d{10,13}", text):
        return parse_time(int(text), now)

    formats = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d")
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue

    short = re.search(r"(\d{1,2})-(\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?", text)
    if short and not re.search(r"\d{4}", text):
        month, day = int(short.group(1)), int(short.group(2))
        hour, minute = int(short.group(3) or 12), int(short.group(4) or 0)
        year = now.year
        try:
            candidate = datetime(year, month, day, hour, minute)
            if candidate > now + timedelta(days=1):
                candidate = candidate.replace(year=year - 1)
            return candidate.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass

    relative = re.search(r"(\d+)\s*(秒|分钟|小时|天|周|个月|年)前", text)
    if relative:
        amount = int(relative.group(1))
        unit = relative.group(2)
        deltas = {
            "秒": timedelta(seconds=amount),
            "分钟": timedelta(minutes=amount),
            "小时": timedelta(hours=amount),
            "天": timedelta(days=amount),
            "周": timedelta(weeks=amount),
            "个月": timedelta(days=30 * amount),
            "年": timedelta(days=365 * amount),
        }
        return (now - deltas[unit]).strftime("%Y-%m-%d %H:%M:%S")

    if "刚刚" in text:
        return now.strftime("%Y-%m-%d %H:%M:%S")
    day_match = re.search(r"(今天|昨天|前天)(?:\s+(\d{1,2}):(\d{2}))?", text)
    if day_match:
        offset = {"今天": 0, "昨天": 1, "前天": 2}[day_match.group(1)]
        hour = int(day_match.group(2) or 12)
        minute = int(day_match.group(3) or 0)
        target = now - timedelta(days=offset)
        return target.replace(hour=hour, minute=minute, second=0).strftime("%Y-%m-%d %H:%M:%S")
    return text


def extract_note_id(url: Any) -> str:
    if not url:
        return ""
    match = URL_ID_PATTERN.search(str(url))
    return match.group(1) if match else ""


def extract_token(url: Any) -> str:
    if not url:
        return ""
    match = TOKEN_PATTERN.search(str(url))
    return match.group(1) if match else ""


def delay(min_seconds: float, max_seconds: float) -> None:
    if max_seconds <= 0:
        return
    time.sleep(random.uniform(max(0, min_seconds), max(min_seconds, max_seconds)))


def extract_list(payload: Any) -> List[Any]:
    """Locate a record list inside common API envelope shapes."""
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    for path in (
        "data.items", "data.notes", "data.list", "data.records", "data.results",
        "data.comments", "result.items", "result.notes", "result.list",
        "results", "items", "notes", "list", "records", "comments", "data",
    ):
        value = get_by_path(payload, path)
        if isinstance(value, list) and value:
            return value
    return []


def normalize_note(raw: Any, source: str = "") -> Note:
    """Map an API payload to Note, tolerating several known response layouts."""
    if isinstance(raw, Note):
        return raw
    if not isinstance(raw, dict):
        return Note()

    card = pick(raw, "note_card", "noteCard", "note", "data.note_card", "data.note")
    if not isinstance(card, dict):
        card = raw

    note_id = str(pick(
        raw, "note_id", "noteId", "id", "note.id", "note_card.note_id",
        "note_card.noteId", default="",
    ))
    url = str(pick(
        raw, "url", "note_url", "share_url", "note_card.url", "noteCard.url", default="",
    ))
    if not note_id:
        note_id = extract_note_id(url)
    if not url:
        url = f"https://www.xiaohongshu.com/explore/{note_id}" if note_id else ""

    interact = pick(card, "interact_info", "interactInfo", "interaction", default={})
    if not isinstance(interact, dict):
        interact = {}

    token = str(pick(raw, "xsec_token", "xsecToken", "token", default="")) or extract_token(url)
    return Note(
        note_id=note_id,
        title=clean_text(pick(card, "title", "display_title", "name", default="")),
        content=clean_text(pick(card, "desc", "content", "text", "description", default="")),
        publish_time=parse_time(pick(
            card, "time", "publish_time", "publishTime", "create_time",
            "createTime", "date", default="",
        )),
        likes=parse_count(pick(
            interact, "liked_count", "likedCount", "like_count", "likes", default=0,
        )),
        collects=parse_count(pick(
            interact, "collected_count", "collectedCount", "collect_count",
            "collections", default=0,
        )),
        comments=parse_count(pick(
            interact, "comment_count", "commentCount", "comments", default=0,
        )),
        url=url,
        author=clean_text(pick(
            card, "user.nickname", "user.nick_name", "author", "nickname", default="",
        )),
        author_id=str(pick(card, "user.user_id", "user.userId", "author_id", default="")),
        token=token,
        source=source,
    )


def normalize_comment(raw: Any, level: int = 1) -> Optional[Comment]:
    if not isinstance(raw, dict):
        return None
    comment_id = str(pick(
        raw, "id", "comment_id", "commentId", "note_comment_id", default="",
    ))
    content = clean_text(pick(raw, "content", "text", "comment", default=""))
    if not comment_id and not content:
        return None
    ip = clean_text(pick(raw, "ip_location", "ipLocation", "ip", "location", default=""))
    return Comment(
        comment_id=comment_id,
        parent_id=str(pick(raw, "parent_comment_id", "parentCommentId", "target_comment_id", default="")),
        level=level,
        author=clean_text(pick(raw, "user.nickname", "user.nick_name", "author", "nickname", default="")),
        author_id=str(pick(raw, "user.user_id", "user.userId", "author_id", default="")),
        time=parse_time(pick(raw, "time", "create_time", "createTime", "date", default="")),
        ip=ip,
        content=content,
        likes=parse_count(pick(raw, "like_count", "likeCount", "likes", "liked_count", default=0)),
    )


def dedupe_notes(notes: Iterable[Note]) -> List[Note]:
    """De-duplicate by note id while merging fields from every channel."""
    fields = ("title", "content", "publish_time", "url", "author", "author_id", "token", "source")
    seen: Dict[str, Note] = {}
    for note in notes:
        key = note.note_id or note.url
        if not key:
            continue
        existing = seen.get(key)
        if existing is None:
            seen[key] = note
            continue
        for field_name in fields:
            if not getattr(existing, field_name) and getattr(note, field_name):
                setattr(existing, field_name, getattr(note, field_name))
        for field_name in ("likes", "collects", "comments"):
            if not getattr(existing, field_name) and getattr(note, field_name):
                setattr(existing, field_name, getattr(note, field_name))
    return list(seen.values())


def chunked(items: Sequence[Any], size: int) -> Iterable[Sequence[Any]]:
    for start in range(0, len(items), size):
        yield items[start:start + size]
