"""Nhật ký của bot mẫu: mỗi dòng một JSON, chỉ ghi thêm.

Không ghi con số dự đoán và nội dung lỗi, để không ai lỡ xem kết quả của câu còn mở rồi sửa bot (luật 4).
"""

import json
import logging
import os
from datetime import datetime
from pathlib import Path

from core.common import stamp

log = logging.getLogger(__name__)


class Diary:
    def __init__(self, path: Path) -> None:
        self.path = path

    def add(self, now: datetime, kind: str, **fields: object) -> None:
        self.add_raw({"ts": stamp(now), "loai": kind, **fields})

    def add_raw(self, line: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(line, ensure_ascii=False) + "\n"
        with self.path.open("ab+") as f:
            if f.seek(0, os.SEEK_END):
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":  # máy tắt giữa lúc ghi dòng trước
                    text = "\n" + text
            f.write(text.encode())

    def read(self) -> list[dict]:
        if not self.path.is_file():
            return []
        lines = []
        for number, raw in enumerate(self.path.read_bytes().splitlines(), 1):
            try:
                lines.append(json.loads(raw))
            except ValueError:
                if raw.strip():
                    log.warning("bỏ qua dòng hỏng %d trong %s", number, self.path.name)
        return lines
