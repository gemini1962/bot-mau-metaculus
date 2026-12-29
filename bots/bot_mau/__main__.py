"""Chạy bot mẫu một lượt: uv run python -m bots.bot_mau"""

import argparse
import logging
import os
import socket
import sys
import warnings

from dotenv import load_dotenv

from bots.bot_mau.diary import Diary
from bots.bot_mau.run import DATA, is_contest, load_settings, run
from core.common import ROOT, one_at_a_time, stop_file
from core.log import setup

log = logging.getLogger("bots.bot_mau")


def _at_least_one(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError("phải là số từ 1 trở lên")
    return int(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chạy bot mẫu Metaculus một lượt")
    parser.add_argument("--lam-lai", action="store_true",
                        help="làm lại cả câu đã nộp, để đo tiền sau khi đổi mô hình. Chỉ dùng được ở khu thử")
    parser.add_argument("--so-cau", type=_at_least_one, metavar="N",
                        help="làm nhiều nhất N câu trong lượt này. Chỉ dùng được ở khu thử")
    args = parser.parse_args(argv)
    setup()
    warnings.simplefilter("ignore")  # cảnh báo của pydantic in kèm cả câu trả lời của AI
    load_dotenv(ROOT / ".env")
    s = load_settings()
    contest = is_contest(s, socket.gethostname(), os.environ)
    if args.lam_lai and contest:
        parser.error("máy này đang thi. Luật giải cấm chạy lại một câu vì không ưng kết quả")
    if args.so_cau and contest:
        parser.error("máy này đang thi, phải làm hết các câu đang mở")
    if args.so_cau:
        s = s.model_copy(update={"test_questions": args.so_cau})
    missing = [name for name in ("METACULUS_TOKEN", "OPENROUTER_API_KEY_BOT_MAU") if not os.environ.get(name)]
    if missing:
        log.error("chưa điền %s trong .env (trên GitHub thì trong Secrets)", " và ".join(missing))
        return 2
    try:
        lock = one_at_a_time(DATA / "khoa")
    except BlockingIOError:
        log.error("đang có một lượt khác chạy, bỏ lượt này")
        return 3
    from bots.bot_mau.official import OfficialSite  # nạp mất khoảng 10 giây nên để sau các bước kiểm tra
    log.info("đang %s", "THI" if contest else "chạy khu thử")
    site = OfficialSite(s, os.environ["OPENROUTER_API_KEY_BOT_MAU"], DATA / "binh_luan_cho_gui")
    with lock:
        return run(s, site, Diary(DATA / "nhat_ky.jsonl"), stop_file(), contest, redo=args.lam_lai)


if __name__ == "__main__":
    sys.exit(main())
