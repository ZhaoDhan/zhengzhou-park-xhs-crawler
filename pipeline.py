"""Orchestration: parks -> keywords -> notes -> comments -> CSV rows."""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional

from batch import Progress, read_plan
from browser_crawler import BrowserCrawler, is_disconnect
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

    def run(
        self,
        parks: Optional[List[Park]] = None,
        batch_index: int = 0,
        plan_path: str = "",
    ) -> str:
        """Run one batch (or a plain range) with resume support.

        batch_index > 0 loads that batch from plan_path; parks are then matched
        by their stable Excel row number. Each batch writes its own CSV so
        restarting never duplicates previously written rows.
        """
        progress: Optional[Progress] = None
        if batch_index > 0 and plan_path:
            plan = read_plan(plan_path)
            batch = next((b for b in plan if b["index"] == batch_index), None)
            if batch is None:
                raise ValueError(f"批次 {batch_index} 不存在，请检查 {plan_path}")
            # Build parks directly from the plan so batch runs do NOT need the
            # original Excel workbook (which only exists on the author's PC).
            selected = [
                Park(
                    row=item["row"],
                    seq=item.get("seq", ""),
                    name=item["name"],
                    district=item.get("district", ""),
                    keyword_override=item.get("keyword", ""),
                )
                for item in batch["parks"]
            ]
            progress_path = os.path.join(
                self.config.output_dir, "progress.json"
            )
            progress = Progress(progress_path, self.log)
            output_name = f"batch_{batch_index:02d}.csv"
        else:
            if parks is None:
                parks = load_parks(self.config.excel_path)
            start = max(1, self.config.park_start)
            end = len(parks) + 1
            if self.config.park_limit:
                end = min(end, start + self.config.park_limit)
            selected = parks[start - 1:end - 1]
            output_name = self.config.output_name

        self.stats["parks"] = len(selected)
        output_path = os.path.join(self.config.output_dir, output_name)
        writer = CsvWriter(output_path)
        self.log.info("开始采集：%d 个公园，输出 %s", len(selected), output_path)

        try:
            for position, park in enumerate(selected, start=1):
                if progress is not None and progress.is_done(park.row):
                    self.log.info("[%d/%d] %s 已完成，跳过", position, len(selected), park.name)
                    continue
                self.log.info("[%d/%d] %s（%s）", position, len(selected), park.name, park.keyword)
                try:
                    notes = self._search(park.keyword)
                    # Search ranking is not stable between runs, so do NOT use
                    # note_start to resume. Take the first N relevant notes;
                    # de-duplication at merge time handles any overlap.
                    relevant = notes[:self.config.note_limit] if self.config.note_limit else notes

                    consecutive_blocks = 0
                    for note_index, note in enumerate(relevant, start=1):
                        # After several consecutive blocks the account is
                        # rate-limited globally; keep hammering just wastes the
                        # whole batch. Back off before continuing.
                        if consecutive_blocks >= 3:
                            pause = self.config.cooldown_seconds * 5
                            self.log.warning("连续 %d 篇被限流，暂停 %.0f 秒", consecutive_blocks, pause)
                            delay(pause, pause + 10)
                            consecutive_blocks = 0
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
                            consecutive_blocks = 0
                            delay(self.config.delay_min, self.config.delay_max)
                        except Exception as exc:  # noqa: BLE001 - per-note isolation
                            self.stats["failed"] += 1
                            if "安全限制" in str(exc) or "限流" in str(exc):
                                consecutive_blocks += 1
                            self.log.warning("  笔记 %s 采集失败：%s", note.note_id, exc)
                    if progress is not None:
                        progress.mark_done(park.row, f"{len(relevant)} notes")
                except Exception as exc:  # noqa: BLE001 - per-park isolation
                    self.stats["failed"] += 1
                    self.log.warning("公园 %s 采集失败：%s", park.name, exc)
                    if progress is not None:
                        progress.mark_failed(park.row, str(exc))
                    # A dead browser would fail every remaining park. Recreate it
                    # so the rest of the batch can still proceed.
                    if self.browser is not None and is_disconnect(exc):
                        self.log.warning("浏览器已断开，重建后继续后续公园")
                        try:
                            self.browser.close()
                        except Exception:  # noqa: BLE001
                            pass
                        self.browser = None
        finally:
            writer.close()
            if self.browser is not None:
                self.browser.close()

        self.log.info("采集完成：%s", self.stats)
        return output_path
