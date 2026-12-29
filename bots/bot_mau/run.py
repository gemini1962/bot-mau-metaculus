"""Luồng chạy của bot mẫu chính thức Metaculus (Bước 3A).

Bot mẫu là lớp SpringTemplateBot2027 có sẵn trong forecasting-tools, giữ nguyên. File này chỉ lo phần quanh nó:
chọn câu, dừng, đếm lỗi, canh tiền và ghi nhật ký. Nó chỉ dùng vài file nhỏ trong core/,
để mang được sang GitHub Actions và để lỗi của phần khác không làm mất vòng thi.
"""

import logging
import os
import tomllib
import traceback
from collections import Counter
from collections.abc import Callable, Container, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, PositiveInt

from bots.bot_mau.diary import Diary
from core.common import ROOT, stamp
from core.errors import KEY, LOGIC, MONEY, NETWORK, classify, walk

log = logging.getLogger(__name__)

HERE = Path(__file__).parent
DATA = ROOT / "data" / "bot_mau"
LOOK_BACK = timedelta(days=3)  # tìm lại các câu đã mở rồi đóng trong lúc máy tắt
MIN_TIME_LEFT = timedelta(minutes=2)  # câu sắp đóng thì làm cũng không kịp nộp, chỉ tốn tiền
NO_LIMIT = "khong_han_muc"
GONE = "mo_hinh"  # OpenRouter không còn chạy mô hình đó, không phải tại câu hỏi
GITHUB = "github-actions"


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    contest_host: str = Field(min_length=1)
    tournaments: tuple[int | str, ...] = Field(min_length=1)
    test_tournament: str
    forecaster: str
    runs: PositiveInt
    searcher: str
    helper: str
    max_tokens: PositiveInt
    timeout_seconds: PositiveInt
    free: tuple[str, ...] = Field(min_length=1)
    max_tries: PositiveInt
    max_usd_per_question: PositiveFloat
    min_usd_left: PositiveFloat
    search_usd: PositiveFloat
    test_budget_usd: PositiveFloat
    test_questions: PositiveInt


def load_settings(path: Path = HERE / "config.toml") -> Settings:
    with path.open("rb") as f:
        return Settings(**tomllib.load(f))


@dataclass(frozen=True, slots=True)
class Key:
    """Hạn mức chi của khóa OpenRouter. limit = None nghĩa là khóa không có hạn mức."""

    limit: float | None
    left: float | None


@dataclass(frozen=True, slots=True)
class Attempt:
    report: Any | None
    error: Exception | None
    usd: float


class Site(Protocol):
    """Những gì cần từ bên ngoài. Bản thật ở official.py, bản giả ở tests."""

    def key(self) -> Key: ...
    def open_questions(self, tournament: int | str) -> list[Any]: ...
    def recent_questions(self, tournament: int | str, since: datetime) -> list[Any]: ...
    def forecast(self, question: Any, paid: bool, search: bool, free: int) -> Attempt: ...  # free: thứ tự trong s.free
    def publish(self, report: Any) -> bool: ...  # False nếu dự đoán đã nộp mà bình luận chưa gửi được
    def resend_comments(self, sent: Container[int]) -> Iterable[int]: ...  # chỉ gửi cho câu đã nộp
    def unreadable(self) -> set[int]: ...  # các bài mà thư viện không đọc nổi


def _on_github(env: Mapping[str, str]) -> bool:
    return env.get("GITHUB_ACTIONS") == "true"


def is_contest(s: Settings, host: str, env: Mapping[str, str]) -> bool:
    """Chỉ một nơi được nộp bài thi. Mọi nơi khác chỉ được đụng tới khu thử."""
    on_github = _on_github(env)
    return on_github if s.contest_host == GITHUB else not on_github and s.contest_host == host


class _Past:
    """Những gì đã xảy ra, đọc lại từ nhật ký."""

    def __init__(self, lines: list[dict]) -> None:
        self.seen: dict[int, tuple[object, str]] = {}  # câu -> (giải, dạng câu)
        self.sent: set[int] = set()
        self.unreadable: set[int] = set()  # số bài
        self.tries: Counter[int] = Counter()  # số lần hỏng bị tính, đủ max_tries thì bỏ câu
        self.usd: Counter[object] = Counter()  # giải -> tiền đã tiêu
        started: Counter[int] = Counter()  # đã bắt đầu làm mà không thấy kết quả, tức là bot chết giữa chừng
        for line in lines:
            question = line.get("cau")
            if line["loai"] == "lam":
                started[question] += 1
            elif line["loai"] in ("nop", "loi", "dung") and started[question]:
                started[question] -= 1
            if line["loai"] == "la":
                self.unreadable.add(line["bai"])
            elif line["loai"] == "cau":
                self.seen[question] = (line["giai"], line["dang"])
                if line["da_nop"]:
                    self.sent.add(question)
            elif line["loai"] == "nop":
                self.sent.add(question)
            elif line["loai"] == "loi" and question is not None:
                self.fail(question, line["nhom"], line["usd"], line.get("mien_phi", False))
            if question in self.seen:
                self.usd[self.seen[question][0]] += line.get("usd", 0.0)
        self.tries += started

    def fail(self, question: int, group: str, usd: float, free: bool) -> None:
        if _counts(group, usd, free):
            self.tries[question] += 1


def _counts(group: str, usd: float, free: bool) -> bool:
    """Lần hỏng này có tính vào max_tries không.

    Hết tiền, mất mạng hay mô hình miễn phí quá tải đều không phải tại câu hỏi, nên không được làm mất câu đang mở.
    Còn mô hình trả tiền mà đã tốn tiền thì lần nào cũng tính.
    """
    if group == MONEY or free and group in (NETWORK, GONE):
        return False
    return group in (LOGIC, GONE) or usd > 0


def run(s: Settings, site: Site, diary: Diary, stop_file: Path, contest: bool,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC), redo: bool = False) -> int:
    """Một lượt: làm hết các câu đang mở mà chưa nộp. Trả về 0 nếu không có lỗi nào."""
    return _Run(s, site, diary, stop_file, contest, clock, redo).go()


class _Run:
    def __init__(self, s: Settings, site: Site, diary: Diary, stop_file: Path, contest: bool,
                 clock: Callable[[], datetime], redo: bool) -> None:
        self.s, self.site, self.diary, self.stop_file = s, site, diary, stop_file
        self.contest, self.clock, self.redo = contest, clock, redo
        self.past = _Past(diary.read())
        self.worked: set[int] = set()  # những câu lượt này đã bắt tay làm
        self.out_of_credit = False
        self.failed = False

    def note(self, kind: str, **fields: object) -> None:
        self.diary.add(self.clock(), kind, **fields)

    def go(self) -> int:
        stopped = self.stop_file.exists()
        key = None if stopped else self._key()
        self.note("luot", thi=self.contest, lich=_scheduled(), dung=stopped, con_usd=key.left if key else None)
        if stopped:
            log.info("có file STOP, không làm gì")
            return 0
        if key is not None and key.limit is None:
            log.error("khóa OpenRouter chưa đặt hạn mức chi. Đặt trên openrouter.ai rồi chạy lại")
            self.note("loi", cau=None, nhom=NO_LIMIT, lop="", usd=0.0)
            return 1
        tournaments = self.s.tournaments if self.contest else (self.s.test_tournament,)
        if all(self._tournament(name) for name in tournaments) and self.contest:
            self._look_back(tournaments)
        self._resend()
        return 1 if self.failed else 0

    def _resend(self) -> None:
        if not self.stop_file.exists():
            for question in self.site.resend_comments(self.past.sent):
                self.note("bu", cau=question)

    def _key(self) -> Key | None:
        """Không đọc được thì vẫn làm: hạn mức do OpenRouter giữ, nên không thể tiêu quá."""
        try:
            return self.site.key()
        except Exception as error:  # noqa: BLE001 - trang báo hạn mức hỏng không được làm mất vòng thi
            log.warning("không đọc được hạn mức của khóa (%s)", type(error).__name__)
            return None

    def _tournament(self, name: int | str) -> bool:
        """Trả về False nếu phải dừng cả lượt."""
        try:
            questions = self.site.open_questions(name)
        except Exception as error:  # noqa: BLE001 - giải này hỏng thì vẫn làm giải kia
            return self._fail(None, error, 0.0) != KEY
        self._remember(name, questions)
        for post in self.site.unreadable() - self.past.unreadable:
            log.error("thư viện không đọc được câu hỏi ở bài %s", post)
            self.past.unreadable.add(post)
            self.note("la", bai=post, giai=name)
        self._resend()
        for question in self._todo(questions):
            if self.stop_file.exists():
                return False
            if not self.contest and self.past.usd[name] >= self.s.test_budget_usd:
                log.warning("đã tiêu hết %.2f USD dành cho khu thử", self.s.test_budget_usd)
                return False
            if not self.contest and len(self.worked) >= self.s.test_questions:
                log.info("đã làm %d câu, đủ cho một lượt ở khu thử", self.s.test_questions)
                return True
            if not self._one(name, question):
                return False
        return True

    def _remember(self, name: int | str, questions: list[Any]) -> None:
        for q in questions:
            number, answered = q.id_of_question, bool(q.already_forecasted)
            if number not in self.past.seen:
                now = self.clock()
                self.past.seen[number] = (name, q.get_question_type())
                self.note("cau", cau=number, bai=q.id_of_post, giai=name, dang=q.get_question_type(),
                          mo_luc=stamp(q.open_time or now), dong_luc=stamp(q.close_time or now), da_nop=answered)
            elif answered and number not in self.past.sent:
                # Lượt trước nộp xong thì chết, chưa kịp ghi. Không biết bình luận tới nơi chưa nên ghi là thiếu
                self.note("nop", cau=number, usd=0.0, phut=0.0, mien_phi=False, thieu_binh_luan=True)
            if answered:
                self.past.sent.add(number)

    def _todo(self, questions: list[Any]) -> list[Any]:
        if self.redo:
            todo = list(questions)
        else:
            todo = [q for q in questions if not q.already_forecasted and q.id_of_question not in self.past.sent
                    and self.past.tries[q.id_of_question] < self.s.max_tries]
        if self.contest:
            return sorted(todo, key=lambda q: q.close_time or datetime.max.replace(tzinfo=UTC))
        # Khu thử: làm xen kẽ các dạng câu, để tiêu ít tiền mà vẫn thử đủ dạng
        done = Counter(self.past.seen[n][1] for n in self.past.sent if n in self.past.seen and not self.redo)
        ranked = []
        for q in todo:
            ranked.append((done[q.get_question_type()], q))
            done[q.get_question_type()] += 1
        return [q for _, q in sorted(ranked, key=lambda pair: pair[0])]

    def _one(self, tournament: int | str, q: Any) -> bool:
        """Làm một câu, hết tiền thì thử lần lượt các mô hình miễn phí. Trả về False nếu phải dừng cả lượt."""
        number, free = q.id_of_question, 0
        while not q.close_time or q.close_time - self.clock() >= MIN_TIME_LEFT:
            if self.stop_file.exists():
                return False
            started, key = self.clock(), self._key()
            left = None if key is None else key.left
            paid = not self.out_of_credit and (left is None or left >= self.s.min_usd_left)
            search = not self.out_of_credit and (left is None or left >= self.s.search_usd)
            self.note("lam", cau=number)
            self.worked.add(number)
            result = self.site.forecast(q, paid, search, free)
            self.past.usd[tournament] += result.usd
            if result.error is None:
                return self._submit(number, result, paid, started)
            group = self._fail(number, result.error, result.usd, free=not paid)
            if group == KEY:
                return False
            if paid and group == MONEY:
                self.out_of_credit = True
                continue
            free += 1
            # Mô hình miễn phí cũng báo hết tiền là tài khoản đang nợ, đổi mô hình khác cũng vậy
            if paid or group == MONEY or free == len(self.s.free) or self.past.tries[number] >= self.s.max_tries:
                break
        return True

    def _submit(self, number: int, result: Attempt, paid: bool, started: datetime) -> bool:
        if self.stop_file.exists():
            self.note("dung", cau=number, usd=result.usd)
            return False
        try:
            delivered = self.site.publish(result.report)
        except Exception as error:  # noqa: BLE001 - câu này nộp hỏng thì vẫn làm câu khác
            return self._fail(number, error, result.usd, free=not paid) != KEY
        minutes = round((self.clock() - started).total_seconds() / 60, 1)
        self.past.sent.add(number)
        self.note("nop", cau=number, usd=round(result.usd, 6), phut=minutes, mien_phi=not paid,
                  thieu_binh_luan=not delivered)
        log.info("đã nộp câu %s, %.3f USD, %.1f phút%s", number, result.usd, minutes,
                 "" if delivered else ", CHƯA gửi được bình luận")
        return True

    def _fail(self, question: int | None, error: Exception, usd: float, free: bool = False) -> str:
        self.failed = True
        group = classify(error)
        if group == LOGIC and any(getattr(e, "status_code", None) == 404 and hasattr(e, "llm_provider")
                                  for e in walk(error)):
            group = GONE
        names = ", ".join(dict.fromkeys(type(e).__name__ for e in walk(error)))
        self.note("loi", cau=question, nhom=group, lop=names, usd=round(usd, 6), mien_phi=free)
        if question is not None:
            self.past.fail(question, group, usd, free)
        private = not self.contest and not _on_github(os.environ)
        log.error("câu %s lỗi, nhóm %s:\n%s", question, group, _explain(error, full=private))
        return group

    def _look_back(self, tournaments: Iterable[int | str]) -> None:
        """Ghi lại cả những câu mình không kịp thấy, nếu không báo cáo sẽ đẹp hơn sự thật."""
        for name in tournaments:
            try:
                self._remember(name, self.site.recent_questions(name, self.clock() - LOOK_BACK))
            except Exception as error:  # noqa: BLE001 - chỉ là thống kê, hỏng thì lượt sau tìm lại
                log.warning("không tìm lại được câu cũ của giải %s (%s)", name, type(error).__name__)


def _scheduled() -> bool:
    return bool(os.environ.get("TRIGGER_UNIT")) or os.environ.get("GITHUB_EVENT_NAME") == "schedule"


def _explain(error: Exception, full: bool) -> str:
    """Khi thi hay trên GitHub thì bỏ nội dung lỗi: trong đó có thể có lời giải của câu còn mở và mã tài khoản AI."""
    if full:
        return "".join(traceback.format_exception(error))
    places = []
    for e in walk(error):
        frames = traceback.extract_tb(e.__traceback__)
        where = f"{Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else "?"
        places.append(f"  {type(e).__name__} tại {where}")
    return "\n".join(places)
