"""Bot mẫu mở bao nhiêu câu, nộp bao nhiêu, lỡ bao nhiêu, vì sao, tốn bao nhiêu một câu.

Đọc nhật ký của bot mẫu, không đụng tới luồng thi. Trên GitHub Actions: python -m bots.bot_mau.report
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime

from bots.bot_mau.diary import Diary
from core.common import ROOT, local, stamp

TEST_TOURNAMENT = "bot-testing-area"
KINDS = {"binary": "có/không", "multiple_choice": "nhiều lựa chọn", "numeric": "số liên tục",
         "discrete": "số rời rạc", "date": "ngày tháng", "conditional": "có điều kiện"}
WHY = {"mang": "lỗi mạng", "khoa": "khóa bị từ chối", "logic": "lỗi logic", "het_tien": "hết tiền AI",
       "mo_hinh": "mô hình AI không gọi được", "khong_han_muc": "khóa AI chưa đặt hạn mức chi"}
STOPPED, DIED = "đang dừng tất cả", "bot bị tắt giữa chừng"


@dataclass(frozen=True, slots=True)
class Tournament:
    tournament: str
    opened: int
    sent: int
    waiting: int
    missed: dict[int, str]  # câu -> lý do
    types: dict[str, int]  # dạng câu -> số câu đã nộp
    usd: float  # tính cả các lần làm hỏng
    usd_worst: float
    free: int  # số câu phải làm bằng mô hình miễn phí
    no_comment: set[int]

    @property
    def usd_per_question(self) -> float:
        return self.usd / self.sent if self.sent else 0.0

    @property
    def missed_by_reason(self) -> dict[str, list[int]]:
        return {why: [n for n, reason in self.missed.items() if reason == why]
                for why in sorted(set(self.missed.values()))}


@dataclass(frozen=True, slots=True)
class Page:
    contest: bool  # lượt gần nhất là đang thi hay ở khu thử
    last_run: str
    last_seen: str  # dòng nhật ký nào cũng tính, vì một lượt có thể dài hơn 1 giờ
    stopped: bool
    usd_left: float | None  # tiền còn lại của khóa AI
    on_schedule: bool
    failing: tuple[str, ...]  # nhóm lỗi đang mắc trong lúc câu còn mở, xem WHY
    unreadable: tuple[int, ...]
    tournaments: tuple[Tournament, ...]

    @property
    def contests(self) -> tuple[Tournament, ...]:
        return tuple(t for t in self.tournaments if t.tournament != TEST_TOURNAMENT)


def summarize(lines: list[dict], now: datetime) -> list[Tournament]:
    runs = [x for x in lines if x["loai"] == "luot"]
    started = {contest: min((r["ts"] for r in runs if r["thi"] is contest), default=None) for contest in (True, False)}
    groups: dict[str, dict[int, dict]] = defaultdict(dict)
    for q in (x for x in lines if x["loai"] == "cau"):
        start = started[q["giai"] != TEST_TOURNAMENT]
        if start is not None and q["dong_luc"] > start:  # đóng trước khi mình bắt đầu thì không phải câu lỡ
            groups[str(q["giai"])][q["cau"]] = q

    sent = {x["cau"]: x for x in lines if x["loai"] == "nop"}
    usd: Counter[int] = Counter()
    for x in lines:
        if x.get("cau") is not None:
            usd[x["cau"]] += x.get("usd", 0.0)
    no_comment = {n for n, x in sent.items() if x.get("thieu_binh_luan")} - {
        x["cau"] for x in lines if x["loai"] == "bu"}

    found = []
    for name, questions in groups.items():
        done = {n for n, q in questions.items() if n in sent or q["da_nop"]}
        missed = {n: _why(q, runs, lines) for n, q in questions.items()
                  if n not in done and q["dong_luc"] <= stamp(now)}
        found.append(Tournament(
            tournament=name, opened=len(questions), sent=len(done),
            waiting=len(questions) - len(done) - len(missed), missed=missed,
            types=dict(Counter(questions[n]["dang"] for n in done)),
            usd=sum(usd[n] for n in questions), usd_worst=max(usd[n] for n in questions),
            free=sum(sent[n]["mien_phi"] for n in done if n in sent), no_comment=no_comment & questions.keys()))
    return found


def _why(q: dict, runs: list[dict], lines: list[dict]) -> str:
    own = [x for x in lines if x.get("cau") == q["cau"] and x["loai"] in ("lam", "loi", "dung")]
    if own:
        last = own[-1]["loai"]
        return STOPPED if last == "dung" else DIED if last == "lam" else WHY[
            _cause([x for x in own if x["loai"] == "loi"])]
    during = [r for r in runs if q["mo_luc"] <= r["ts"] <= q["dong_luc"]]
    if not during:
        return "máy không chạy lúc câu mở"
    if any(r.get("dung") for r in during):
        return STOPPED
    general = [x for x in lines if x["loai"] == "loi" and x["cau"] is None and q["mo_luc"] <= x["ts"] <= q["dong_luc"]]
    return WHY[general[-1]["nhom"]] if general else "bot không kịp làm"


def _cause(failures: list[dict]) -> str:
    """Hết tiền rồi mô hình miễn phí cũng hỏng thì nói hết tiền, vì đó mới là việc người dùng xử lý được."""
    paid = next((x for x in reversed(failures) if not x.get("mien_phi")), None)
    return "het_tien" if paid and paid["nhom"] == "het_tien" else failures[-1]["nhom"]


def sent_on_schedule_in_test_area(lines: list[dict]) -> bool:
    """Tiêu chí "máy sạch" số 4: đã nộp được ở khu thử theo lịch, không phải do người bấm."""
    on_schedule = False
    for x in lines:
        if x["loai"] == "luot":
            on_schedule = x["lich"] and not x["thi"]
        elif x["loai"] == "nop" and on_schedule:
            return True
    return False


def _failing(lines: list[dict], contest: bool, now: datetime) -> tuple[str, ...]:
    """Lỗi chưa qua được, để người dùng biết khi còn kịp. Câu đã đóng thì đã nằm trong số câu lỡ."""
    still_open = {x["cau"] for x in lines if x["loai"] == "cau" and not x["da_nop"] and x["dong_luc"] > stamp(now)
                  and (x["giai"] != TEST_TOURNAMENT) is contest}
    # Lỗi chung không gắn với câu nào thì xem cả lượt trước, vì lượt cuối có thể vừa mới bắt đầu
    since = [i for i, x in enumerate(lines) if x["loai"] == "luot"][-2:][0]
    stuck: defaultdict[int | None, list[dict]] = defaultdict(list)
    for i, x in enumerate(lines):
        if x["loai"] == "loi" and (x["cau"] in still_open or x["cau"] is None and i > since):
            stuck[x["cau"]].append(x)
        elif x["loai"] == "nop":
            stuck.pop(x["cau"], None)
            stuck.pop(None, None)
    return tuple(dict.fromkeys(map(_cause, stuck.values())))


def page(lines: list[dict], now: datetime) -> Page | None:
    """Mọi số liệu về bot mẫu, dùng chung cho dòng lệnh và bảng điều khiển. None là chưa chạy lần nào."""
    runs = [x for x in lines if x["loai"] == "luot"]
    if not runs:
        return None
    last = runs[-1]
    return Page(
        contest=last["thi"], last_run=last["ts"], last_seen=lines[-1]["ts"], stopped=bool(last.get("dung")),
        usd_left=next((r["con_usd"] for r in reversed(runs) if r["con_usd"] is not None), None),
        on_schedule=sent_on_schedule_in_test_area(lines), failing=_failing(lines, last["thi"], now),
        unreadable=tuple(x["bai"] for x in lines if x["loai"] == "la"), tournaments=tuple(summarize(lines, now)))


def render(lines: list[dict], now: datetime) -> str:
    p = page(lines, now)
    if p is None:
        return "Bot mẫu chưa chạy lần nào trên máy này."
    text = [f"Bot mẫu {'ĐANG THI' if p.contest else 'đang ở khu thử'}, lượt gần nhất {local(p.last_run)}"
            f"{' (đang dừng tất cả)' if p.stopped else ''}",
            f"Khóa AI còn {p.usd_left:.2f} USD" if p.usd_left is not None else "Chưa đọc được hạn mức của khóa AI",
            f"Đã tự nộp ở khu thử theo lịch: {'rồi' if p.on_schedule else 'chưa'}"]
    if p.failing:
        text.append(f"ĐANG LỖI: {', '.join(WHY[group] for group in p.failing)}")
    if p.unreadable:
        text.append(f"Không đọc được câu hỏi ở bài: {', '.join(map(str, p.unreadable))}")
    for t in p.tournaments:
        text += ["", f"{t.tournament}: mở {t.opened}, nộp {t.sent}, đang chờ {t.waiting}, lỡ {len(t.missed)}"]
        if t.sent:
            kinds = ", ".join(f"{KINDS.get(kind, kind)} {n}" for kind, n in sorted(t.types.items()))
            text += [f"  Tiền: {t.usd:.2f} USD, mỗi câu {t.usd_per_question:.3f} USD, tốn nhất {t.usd_worst:.3f} USD",
                     f"  Dạng câu đã nộp: {kinds}"]
        if t.free:
            text.append(f"  Phải làm bằng mô hình miễn phí: {t.free} câu")
        if t.no_comment:
            text.append(f"  THIẾU BÌNH LUẬN: câu {', '.join(map(str, sorted(t.no_comment)))}")
        for why, numbers in t.missed_by_reason.items():
            text.append(f"  Lỡ {len(numbers)} câu vì {why}: {', '.join(map(str, numbers))}")
    return "\n".join(text)


if __name__ == "__main__":
    print(render(Diary(ROOT / "data" / "bot_mau" / "nhat_ky.jsonl").read(), datetime.now(UTC)))
