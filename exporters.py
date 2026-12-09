"""导出文章列表：CSV / XLSX / JSON。"""
from __future__ import annotations

import csv
import json
import os
import re
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Font

COLUMNS = ["序号", "发布时间", "标题", "链接", "作者", "摘要"]


def safe_filename(name: str, fallback: str = "公众号") -> str:
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (name or "").strip())
    return name[:80] or fallback


def _timestamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def export_csv(rows: list[dict], path: str) -> str:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


def export_json(rows: list[dict], path: str) -> str:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=1)
    return path


def export_xlsx(rows: list[dict], path: str, sheet_name: str = "按发布时间倒序") -> str:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name
    ws.append(COLUMNS)
    for r in rows:
        ws.append([r.get(c, "") for c in COLUMNS])
    ws.freeze_panes = "A2"
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for i, width in enumerate([8, 20, 60, 80, 14, 60], 1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = width

    ws2 = wb.create_sheet("按发布时间正序")
    ws2.append(COLUMNS)
    for i, r in enumerate(reversed(rows), 1):
        ws2.append([i if c == "序号" else r.get(c, "") for c in COLUMNS])
    ws2.freeze_panes = "A2"
    for cell in ws2[1]:
        cell.font = Font(bold=True)

    wb.save(path)
    return path


def default_path(out_dir: str, nickname: str, ext: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    return os.path.join(out_dir, f"{safe_filename(nickname)}_文章列表_{_timestamp()}.{ext}")
