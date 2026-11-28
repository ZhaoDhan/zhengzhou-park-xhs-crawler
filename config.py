"""Runtime configuration loaded from environment variables or a JSON file."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, asdict
from typing import Any, Dict


@dataclass
class Config:
    excel_path: str = r"D:\shuo\郑州主城区公园_最终样本_v7_高德评分.xlsx"
    output_dir: str = "output"
    output_name: str = "郑州公园小红书笔记评论.csv"

    # Search scope
    park_start: int = 1
    park_limit: int = 0          # 0 = all parks
    note_start: int = 1          # 1-based position within a park's note list
    note_limit: int = 20         # 0 = all notes
    scroll_rounds: int = 6
    scroll_pixels: int = 900

    # Rate limiting and safety
    delay_min: float = 1.5
    delay_max: float = 3.5
    cooldown_seconds: float = 60
    max_retries: int = 2

    # Browser channel
    headless: bool = False
    browser_path: str = ""
    user_data_dir: str = ""
    login_required: bool = False

    # everyinfra channel
    everyinfra_base_url: str = ""
    everyinfra_token: str = ""
    everyinfra_search_path: str = "/api/xhs/search"
    everyinfra_detail_path: str = "/api/xhs/note"
    everyinfra_comment_path: str = "/api/xhs/comments"
    everyinfra_timeout: int = 30
    field_map: Dict[str, Any] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.field_map is None:
            self.field_map = {}

    @property
    def everyinfra_enabled(self) -> bool:
        return bool(self.everyinfra_base_url.strip())

    @classmethod
    def load(cls, path: str = "") -> "Config":
        cfg = cls()
        config_path = path or os.environ.get("XHS_CONFIG_JSON", "")
        if config_path and os.path.exists(config_path):
            with open(config_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            for key, value in data.items():
                if hasattr(cfg, key):
                    setattr(cfg, key, value)

        env_map = {
            "XHS_EXCEL_PATH": "excel_path",
            "XHS_OUTPUT_DIR": "output_dir",
            "XHS_HEADLESS": "headless",
            "XHS_BROWSER_PATH": "browser_path",
            "XHS_USER_DATA_DIR": "user_data_dir",
            "XHS_NOTE_LIMIT": "note_limit",
            "XHS_PARK_LIMIT": "park_limit",
            "EVERYINFRA_BASE_URL": "everyinfra_base_url",
            "EVERYINFRA_TOKEN": "everyinfra_token",
            "EVERYINFRA_SEARCH_PATH": "everyinfra_search_path",
            "EVERYINFRA_DETAIL_PATH": "everyinfra_detail_path",
            "EVERYINFRA_COMMENT_PATH": "everyinfra_comment_path",
        }
        for env_key, attr in env_map.items():
            if env_key not in os.environ:
                continue
            value: Any = os.environ[env_key]
            if attr in {"headless"}:
                value = value.lower() in {"1", "true", "yes", "on"}
            elif attr in {"note_limit", "park_limit", "everyinfra_timeout"}:
                value = int(value)
            setattr(cfg, attr, value)
        return cfg

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
