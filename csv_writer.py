"""Incremental UTF-8 CSV writer for the joined note/comment records."""

from __future__ import annotations

import csv
import os
from typing import Any, Dict, Iterable, List

FIELDS = [
    "序号", "公园行号", "公园编号", "公园名称", "区县", "搜索关键词",
    "笔记ID", "笔记标题", "笔记正文", "笔记发布时间", "笔记点赞数",
    "笔记收藏数", "笔记评论数", "笔记链接", "笔记作者", "作者ID",
    "评论层级", "父评论ID", "评论ID", "评论人", "评论人ID",
    "评论时间", "IP属地", "评论内容", "评论点赞数",
    "采集时间", "数据来源",
]


class CsvWriter:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        new_file = not os.path.exists(path) or os.path.getsize(path) == 0
        self.handle = open(path, "a", encoding="utf-8-sig", newline="")
        self.writer = csv.DictWriter(self.handle, fieldnames=FIELDS, extrasaction="ignore")
        if new_file:
            self.writer.writeheader()
            self.handle.flush()

    def write_rows(self, rows: Iterable[Dict[str, Any]]) -> int:
        count = 0
        for row in rows:
            self.writer.writerow({field: row.get(field, "") for field in FIELDS})
            count += 1
        self.handle.flush()
        return count

    def close(self) -> None:
        self.handle.close()
