"""Đường dẫn gốc, file STOP và cách ghi giờ. Có mặt trong bản công khai của bot mẫu, đừng để gì riêng tư ở đây."""

import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import IO

ROOT = Path(__file__).resolve().parents[1]
VIETNAM = timezone(timedelta(hours=7))


def stop_file(root: Path = ROOT) -> Path:
    """Không cần đọc config.toml, để lệnh dừng vẫn chạy được khi file đó hỏng."""
    return root / "data" / "STOP"


def one_at_a_time(path: Path) -> IO[str]:
    """Hai lượt chạy chồng nhau sẽ nộp trùng một câu. Ai tới sau thì gặp BlockingIOError.

    Giữ file trả về tới khi làm xong. Bot kết thúc kiểu gì thì hệ điều hành cũng tự mở khóa.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    file = path.open("w")
    if os.name == "posix":
        import fcntl
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:
        import msvcrt
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except PermissionError as busy:
            file.close()
            raise BlockingIOError(f"{path.name} đang có lượt khác giữ") from busy
    return file


def stamp(moment: datetime) -> str:
    """Giờ UTC theo đúng một dạng, vì schema so sánh giờ bằng chuỗi."""
    if moment.tzinfo is None:
        raise ValueError("giờ phải có múi giờ")
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def local(ts: str | None) -> str:
    """Giờ Việt Nam để hiện cho người đọc."""
    return parse(ts).astimezone(VIETNAM).strftime("%d/%m %H:%M") if ts else "chưa có"
