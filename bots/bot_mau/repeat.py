"""Quét câu mới nhiều lần trong một lượt: python -m bots.bot_mau.repeat --phut 330 --cach 20

Chỉ dùng trên GitHub Actions, vì lịch ở đó có lúc bị bỏ nhiều giờ liền. VPS có lịch của systemd nên không cần.
Mỗi lần quét là một tiến trình riêng, đúng lệnh mà VPS chạy, nên một lần hỏng không kéo theo các lần sau.
"""

import argparse
import logging
import math
import subprocess
import sys
import time
from collections.abc import Callable

from core.log import setup

log = logging.getLogger("bots.bot_mau.repeat")

SCAN = (sys.executable, "-m", "bots.bot_mau")
REPORT = (sys.executable, "-m", "bots.bot_mau.report")
SCAN_LIMIT = 90 * 60  # giây. Câu MiniBench chỉ mở 3 giờ, một lần quét bị treo không được chiếm hết
REPORT_LIMIT = 60
NOT_SET_UP = 2  # thiếu khóa, quét lại cũng vậy


def scan() -> int:
    """Quét một lần rồi in báo cáo, vì trang tóm tắt của GitHub chỉ hiện khi cả lượt đã xong."""
    code = _run(SCAN, SCAN_LIMIT)
    _run(REPORT, REPORT_LIMIT)
    return code


def _run(command: tuple[str, ...], limit: float) -> int:
    try:
        return subprocess.run(command, timeout=limit, check=False).returncode  # noqa: S603 - lệnh cố định ở trên
    except subprocess.TimeoutExpired:
        log.error("%s chạy quá lâu nên bị tắt", command[-1])
        return 1


def repeat(scan: Callable[[], int], total: float, every: float, clock: Callable[[], float] = time.monotonic,
           sleep: Callable[[float], None] = time.sleep) -> int:
    """Trả về 0 nếu lần quét nào cũng êm. Có lần hỏng thì vẫn quét tiếp, nhưng cả lượt phải hiện màu đỏ."""
    end, failed = clock() + total, False
    while True:
        began = clock()
        code = scan()
        if code == NOT_SET_UP:
            return code
        failed = failed or code != 0
        pause = max(0.0, began + every - clock())
        if clock() + pause >= end:
            return int(failed)
        log.info("quét lại sau %.0f phút", pause / 60)
        sleep(pause)


def _minutes(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise ValueError
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Quét câu mới nhiều lần trong một lượt")
    parser.add_argument("--phut", type=_minutes, required=True, help="quá số phút này thì không bắt đầu lần quét mới")
    parser.add_argument("--cach", type=_minutes, required=True, help="số phút giữa hai lần bắt đầu quét")
    args = parser.parse_args(argv)
    if not args.cach:
        parser.error("--cach phải lớn hơn 0")
    setup()
    return repeat(scan, args.phut * 60, args.cach * 60)


if __name__ == "__main__":
    sys.exit(main())
