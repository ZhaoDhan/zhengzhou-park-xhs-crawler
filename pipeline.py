"""Orchestration: parks -> keywords -> notes -> comments -> CSV rows."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional

from browser_crawler import BrowserCrawler
from config import Config
from csv_writer import CsvWriter
from everyinfra_client import EveryInfraClient
from models import Comment, Note, Park
from parks import load_parks
from utils import dedupe_notes, delay


class Pipeline:
    def __init__(self, config: Config, logger: Optional[logging.Logger] = None):
        self.config = config
        self.log = logger or logging.getLogger(__name__)
        self.api = EveryInfraClient(config, self.log)
        self.browser: Optional[BrowserCrawler] = None
        self.stats: Dict[str, int] = {
            "parks": 0, "notes": 0, "comments": 0, "rows": 0, "failed": 0,
        }

    def _ensure_browser(self) -> BrowserCrawler:
        if self.browser is None:
            self.browser = BrowserCrawler(self.config, self.log)
        return self.browser

    def _search(self, keyword: str) -> List[Note]:
        notes: List[Note] = []
        if self.api.enabled:
            try:
                notes = self.api.search(keyword, self.config.note_limit + self.config.note_start)
                self.log.info("[everyinfra] %s -> %d 条笔记", keyword, len(notes))
            except Exception as exc:  # noqa: BLE001 - fall through to browser
                self.log.warning("[everyinfra] 搜索失败 %s: %s", keyword, exc)
        if not notes:
            notes = self._ensure_browser().search(
                keyword, self.config.note_limit + self.config.note_start
            )
        return dedupe_notes(notes)

    def _detail(self, note: Note) -> Note:
        if self.api.enabled:
            try:
                return self.api.detail(note)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("接口详情失败 %s: %s", note.note_id, exc)
        return self._ensure_browser().detail(note)

    def _comments(self, note: Note) -> List[Comment]:
        comments: List[Comment] = []
        if self.api.enabled:
            try:
                comments = self.api.comments(note)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("接口评论失败 %s: %s", note.note_id, exc)
        if not comments:
            comments = self._ensure_browser().comments(note)
        return comments

    @staticmethod
    def _rows(park: Park, note: Note, collected: datetime) -> Iterator[Dict[str, Any]]:
        flattened = []
        for comment in note.comments_data:
            flattened.extend(comment.flatten())
        if not flattened:
            flattened = [None]
        for comment in flattened:
            yield {
                "序号": park.seq,
                "公园行号": park.row,
                "公园编号": park.seq,
                "公园名称": park.name,
                "区县": park.district,
                "搜索关键词": park.keyword,
                "笔记ID": note.note_id,
                "笔记标题": note.title,
                "笔记正文": note.content,
                "笔记发布时间": note.publish_time,
                "笔记点赞数": note.likes,
                "笔记收藏数": note.collects,
                "笔记评论数": note.comments,
                "笔记链接": note.detail_url,
                "笔记作者": note.author,
                "作者ID": note.author_id,
                "评论层级": comment.level if comment else "",
                "父评论ID": comment.parent_id if comment else "",
                "评论ID": comment.comment_id if comment else "",
                "评论人": comment.author if comment else "",
                "评论人ID": comment.author_id if comment else "",
                "评论时间": comment.time if comment else "",
                "IP属地": comment.ip if comment else "",
                "评论内容": comment.content if comment else "",
                "评论点赞数": comment.likes if comment else "",
                "采集时间": collected.strftime("%Y-%m-%d %H:%M:%S"),
                "数据来源": note.source,
            }

    def run(self, parks: Optional[List[Park]] = None) -> str:
        if parks is None:
            parks = load_parks(self.config.excel_path)
        start = max(1, self.config.park_start)
        end = len(parks) + 1
        if self.config.park_limit:
            end = min(end, start + self.config.park_limit)
        selected = parks[start - 1:end - 1]
        self.stats["parks"] = len(selected)

        output_path = self.config.output_dir.rstrip("/\\") + "/" + self.config.output_name
        writer = CsvWriter(output_path)
        self.log.info("开始采集：%d 个公园，输出 %s", len(selected), output_path)

        try:
            for position, park in enumerate(selected, start=1):
                self.log.info("[%d/%d] %s（%s）", position, len(selected), park.name, park.keyword)
                try:
                    notes = self._search(park.keyword)
                    relevant = notes[self.config.note_start - 1:]
                    if self.config.note_limit:
                        relevant = relevant[:self.config.note_limit]

                    for note_index, note in enumerate(relevant, start=1):
                        try:
                            note = self._detail(note)
                            note.comments_data = self._comments(note)
                            self.stats["notes"] += 1
                            self.stats["comments"] += sum(
                                len(c.flatten()) for c in note.comments_data
                            )
                            self.stats["rows"] += writer.write_rows(
                                self._rows(park, note, datetime.now())
                            )
                            self.log.info("  笔记 %d/%d %s：%d 条评论",
                                          note_index, len(relevant), note.note_id,
                                          len(note.comments_data))
                            delay(self.config.delay_min, self.config.delay_max)
                        except Exception as exc:  # noqa: BLE001 - per-note isolation
                            self.stats["failed"] += 1
                            self.log.warning("  笔记 %s 采集失败：%s", note.note_id, exc)
                except Exception as exc:  # noqa: BLE001 - per-park isolation
                    self.stats["failed"] += 1
                    self.log.warning("公园 %s 采集失败：%s", park.name, exc)
        finally:
            writer.close()
            if self.browser is not None:
                self.browser.close()

        self.log.info("采集完成：%s", self.stats)
        return output_path
