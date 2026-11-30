"""Batch planning, progress tracking and CSV merging for staged crawls.

Design goals:
- Stable identity: parks are keyed by Excel row number, not by list position.
- Resumable: a done-marker file records completed parks, so a crashed batch
  can be restarted without re-crawling or duplicating rows.
- Idempotent output: each batch writes its own CSV; merge deduplicates by note id.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from config import Config
from csv_writer import FIELDS
from models import Park
from parks import load_parks

GENERIC_NAMES = {
    "文化公园", "人民广场", "滨河公园", "序园", "儿童公园",
    "月季公园", "绿城公园", "五一公园", "科学公园", "森林公园",
}
DISTRICT_ORDER = {"二七区": 0, "中原区": 1, "金水区": 2, "管城回族区": 3, "惠济区": 4}


def priority_of(park: Park) -> int:
    """1 = distinctive names, 2 = normal, 3 = generic/ambiguous names."""
    name = park.name
    if name in GENERIC_NAMES or len(name) <= 3 or name.endswith("项目"):
        return 3
    if name.startswith("郑州") or len(name) >= 6:
        return 1
    return 2


def build_batches(excel_path: str, batch_size: int = 6) -> List[Dict[str, Any]]:
    """Group parks into batches by priority then district, using stable row ids."""
    parks = load_parks(excel_path)
    parks.sort(key=lambda p: (priority_of(p), DISTRICT_ORDER.get(p.district, 9), p.row))
    batches: List[Dict[str, Any]] = []
    for start in range(0, len(parks), batch_size):
        group = parks[start:start + batch_size]
        batches.append({
            "index": len(batches) + 1,
            "parks": [
                {
                    "row": p.row,
                    "seq": p.seq,
                    "name": p.name,
                    "district": p.district,
                    "keyword": p.keyword,
                    "priority": priority_of(p),
                }
                for p in group
            ],
        })
    return batches


def write_plan(batches: List[Dict[str, Any]], path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"version": 1, "batches": batches}, handle, ensure_ascii=False, indent=2)


def read_plan(path: str) -> List[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)["batches"]


class Progress:
    """Tracks completed parks by Excel row, stored as a small JSON file."""

    def __init__(self, path: str, logger: Optional[logging.Logger] = None):
        self.path = path
        self.log = logger or logging.getLogger(__name__)
        self.data: Dict[str, Any] = {"done": [], "failed": [], "notes": {}}
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, dict):
                    self.data.update(loaded)
            except (json.JSONDecodeError, OSError) as exc:
                self.log.warning("进度文件损坏，将重建：%s", exc)

    def is_done(self, row: int) -> bool:
        return str(row) in {str(item) for item in self.data["done"]}

    def mark_done(self, row: int, notes: str = "") -> None:
        key = str(row)
        if key not in {str(item) for item in self.data["done"]}:
            self.data["done"].append(key)
        if notes:
            self.data["notes"][key] = notes
        self.save()

    def mark_failed(self, row: int, reason: str) -> None:
        key = str(row)
        entry = {"row": key, "reason": reason[:300]}
        if not any(item.get("row") == key for item in self.data["failed"]):
            self.data["failed"].append(entry)
        self.save()

    def save(self) -> None:
        temp = self.path + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(self.data, handle, ensure_ascii=False, indent=2)
        os.replace(temp, self.path)


def merge_csv(input_dir: str, output_path: str) -> Tuple[int, int]:
    """Merge all batch CSVs into one, keeping the first row per (note_id, comment_id)."""
    seen: Set[Tuple[str, ...]] = set()
    kept = 0
    skipped = 0
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        for name in sorted(os.listdir(input_dir)):
            if not re.match(r"^batch_\d+\.csv$", name):
                continue
            path = os.path.join(input_dir, name)
            with open(path, "r", encoding="utf-8-sig", newline="") as handle:
                for row in csv.DictReader(handle):
                    note_id = row.get("笔记ID", "")
                    comment_id = row.get("评论ID", "")
                    if comment_id:
                        key = (note_id, comment_id)
                    else:
                        # Placeholder/image-only rows have no comment id. Use the
                        # full row as key so distinct comments are not dropped.
                        key = (note_id, "", row.get("评论内容", ""),
                               row.get("评论人", ""), row.get("评论时间", ""))
                    if key in seen:
                        skipped += 1
                        continue
                    seen.add(key)
                    writer.writerow({field: row.get(field, "") for field in FIELDS})
                    kept += 1
    return kept, skipped
