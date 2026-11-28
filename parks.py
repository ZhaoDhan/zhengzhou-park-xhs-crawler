"""Read the park sample workbook and turn it into search keywords."""

from __future__ import annotations

import os
from typing import List

from openpyxl import load_workbook

from models import Park

HEADER_ROW = 1
COLUMNS = {
    "seq": 1,       # A
    "name": 2,      # B
    "district": 5,  # E
    "address": 7,   # G
}


def _cell_str(sheet, row: int, column: int) -> str:
    value = sheet.cell(row=row, column=column).value
    return "" if value is None else str(value).strip()


def load_parks(excel_path: str) -> List[Park]:
    if not os.path.exists(excel_path):
        raise FileNotFoundError(f"找不到公园样本文件：{excel_path}")

    workbook = load_workbook(excel_path, read_only=True, data_only=True)
    sheet = workbook[workbook.sheetnames[0]]

    header = [_cell_str(sheet, HEADER_ROW, column).lower() for column in range(1, 8)]
    def find_column(*keywords: str, fallback: int) -> int:
        for index, title in enumerate(header, start=1):
            if any(word in title for word in keywords):
                return index
        return fallback

    columns = {
        "seq": find_column("序号", fallback=COLUMNS["seq"]),
        "name": find_column("名称", "公园", fallback=COLUMNS["name"]),
        "district": find_column("区县", fallback=COLUMNS["district"]),
        "address": find_column("地址", fallback=COLUMNS["address"]),
    }

    parks: List[Park] = []
    for row in range(HEADER_ROW + 1, sheet.max_row + 1):
        name = _cell_str(sheet, row, columns["name"])
        if not name:
            continue
        parks.append(Park(
            row=row,
            seq=_cell_str(sheet, row, columns["seq"]),
            name=name,
            district=_cell_str(sheet, row, columns["district"]),
            address=_cell_str(sheet, row, columns["address"]),
        ))
    workbook.close()
    return parks
