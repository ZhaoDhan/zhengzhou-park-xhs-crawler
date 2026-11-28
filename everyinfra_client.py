"""Optional data-service channel: fetch notes by keyword without a browser."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

import requests

from config import Config
from models import Comment, Note
from utils import delay, extract_list, normalize_comment, normalize_note, parse_count, pick


class EveryInfraClient:
    """Thin, schema-tolerant adapter for the everyinfra Xiaohongshu endpoint."""

    def __init__(self, config: Config, logger: Optional[logging.Logger] = None):
        self.config = config
        self.log = logger or logging.getLogger(__name__)
        self.base = config.everyinfra_base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {config.everyinfra_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })

    @property
    def enabled(self) -> bool:
        return bool(self.base)

    def _post(self, path: str, payload: Dict[str, Any]) -> Any:
        url = f"{self.base}/{path.lstrip('/')}"
        response = self.session.post(url, json=payload, timeout=self.config.everyinfra_timeout)
        response.raise_for_status()
        return response.json()

    def search(self, keyword: str, limit: int = 20, cursor: str = "") -> List[Note]:
        if not self.enabled:
            return []
        notes: List[Note] = []
        next_cursor = cursor
        for _ in range(10):
            payload: Dict[str, Any] = {
                "keyword": keyword,
                "limit": min(limit, 20) if limit else 20,
            }
            if next_cursor:
                payload["cursor"] = next_cursor
            data = self._post(self.config.everyinfra_search_path, payload)
            batch = [normalize_note(item, "everyinfra") for item in extract_list(data)]
            notes.extend(batch)
            next_cursor = str(pick(data, "data.cursor", "cursor", "next_cursor", default=""))
            if not next_cursor or len(notes) >= limit or len(batch) < payload["limit"]:
                break
            delay(self.config.delay_min, self.config.delay_max)
        return notes[:limit] if limit else notes

    def detail(self, note: Note) -> Note:
        if not self.enabled or not note.note_id:
            return note
        data = self._post(self.config.everyinfra_detail_path, {"note_id": note.note_id})
        container = pick(data, "data", "result", default=data)
        update = normalize_note(container, "everyinfra")
        for field_name in ("title", "content", "publish_time", "likes", "collects", "comments"):
            value = getattr(update, field_name)
            if value:
                setattr(note, field_name, value)
        note.source = "everyinfra"
        return note

    def comments(self, note: Note) -> List[Comment]:
        if not self.enabled or not note.note_id:
            return []
        result: List[Comment] = []
        for level, payload in (
            (1, {"note_id": note.note_id, "level": 1}),
            (2, {"note_id": note.note_id, "level": 2}),
        ):
            try:
                data = self._post(self.config.everyinfra_comment_path, payload)
            except requests.RequestException as exc:
                self.log.warning("everyinfra 评论接口失败 %s level=%s: %s", note.note_id, level, exc)
                continue
            for item in extract_list(data):
                comment = normalize_comment(item, level)
                if comment:
                    result.append(comment)
        return result
