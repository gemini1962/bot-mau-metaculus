"""Phần nối với bot mẫu chính thức, Metaculus và OpenRouter. Lời nhắc và cách tính của bot mẫu giữ nguyên."""

import asyncio
import logging
import os
from collections.abc import Container, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from forecasting_tools.ai_models.general_llm import GeneralLlm
from forecasting_tools.ai_models.resource_managers.monetary_cost_manager import MonetaryCostManager
from forecasting_tools.data_models.questions import MetaculusQuestion
from forecasting_tools.forecast_bots.official_bots.template_bot_2027_spring import SpringTemplateBot2027
from forecasting_tools.helpers.metaculus_client import ApiFilter, MetaculusClient

from bots.bot_mau.run import Attempt, Key, Settings
from core.log import take_over_libraries

log = logging.getLogger(__name__)
take_over_libraries()  # litellm vừa gắn bộ ghi log riêng lúc import, và thư viện ghi cả dự đoán vào log

QUESTION_TIMEOUT = 20 * 60  # giây. Một câu treo không được chiếm hết thời gian của các câu khác
COMMENT_GIVE_UP = timedelta(days=2)


class _Client(MetaculusClient):
    """Luật giải bắt câu nào cũng phải có bình luận. Cất bình luận ra file trước khi nộp dự đoán, gửi được mới xóa,
    nên trang lỗi hay máy tắt giữa chừng thì sau đó vẫn gửi bù được."""

    def __init__(self, outbox: Path) -> None:
        super().__init__()
        self.outbox = outbox
        self.question_id = 0
        self.unreadable: set[int] = set()

    def keep(self, post_id: int, comment_text: str) -> Path:
        self.outbox.mkdir(parents=True, exist_ok=True)
        waiting = self.outbox / f"{self.question_id}-{post_id}.txt"
        waiting.write_text(comment_text, encoding="utf-8")
        return waiting

    def post_question_comment(self, post_id: int, comment_text: str, *args: Any, **kwargs: Any) -> None:
        waiting = self.keep(post_id, comment_text)
        try:
            super().post_question_comment(post_id, comment_text, *args, **kwargs)
        except Exception as error:  # noqa: BLE001 - dự đoán đã nộp rồi, không được coi là câu hỏng
            log.warning("chưa gửi được bình luận của câu %s (%s)", self.question_id, type(error).__name__)
            return
        waiting.unlink()

    def deliver(self, post_id: int, text: str) -> None:
        super().post_question_comment(post_id, text)

    def _post_json_to_questions_while_handling_groups(self, post: dict, mode: Any) -> list[MetaculusQuestion]:
        """Câu nào đọc không nổi thì thư viện chỉ ghi một dòng log rồi bỏ qua, không ai biết là đã lỡ câu."""
        try:
            return super()._post_json_to_questions_while_handling_groups(post, mode)
        except Exception:
            self.unreadable.add(post["id"])
            raise


class OfficialSite:
    def __init__(self, s: Settings, openrouter_key: str, outbox: Path) -> None:
        self._s = s
        self._client = _Client(outbox)
        self._key = openrouter_key
        self._base = os.environ.get("OPENROUTER_API_BASE", "https://openrouter.ai/api/v1").rstrip("/")

    def key(self) -> Key:
        reply = httpx.get(f"{self._base}/key", headers={"Authorization": f"Bearer {self._key}"}, timeout=15)
        reply.raise_for_status()
        data = reply.json()["data"]
        return Key(data["limit"], data["limit_remaining"])

    def open_questions(self, tournament: int | str) -> list[MetaculusQuestion]:
        return self._client.get_all_open_questions_from_tournament(tournament)

    def recent_questions(self, tournament: int | str, since: datetime) -> list[MetaculusQuestion]:
        return asyncio.run(self._client.get_questions_matching_filter(ApiFilter(
            allowed_tournaments=[tournament], allowed_statuses=["closed", "resolved"], open_time_gt=since,
            group_question_mode="unpack_subquestions")))

    def forecast(self, question: MetaculusQuestion, paid: bool, search: bool, free: int) -> Attempt:
        bot = self._bot(paid, search, free)
        with MonetaryCostManager(hard_limit=self._s.max_usd_per_question) as money:
            try:
                report = asyncio.run(asyncio.wait_for(bot.forecast_question(question), QUESTION_TIMEOUT))
            except Exception as error:  # noqa: BLE001 - nơi gọi phân loại lỗi, ở đây chỉ kèm số tiền đã tiêu
                return Attempt(None, error, money.current_usage)
        return Attempt(report, None, money.current_usage)

    def publish(self, report: Any) -> bool:
        self._client.question_id = report.question.id_of_question
        self._client.keep(report.question.id_of_post, report.explanation)
        asyncio.run(report.publish_report_to_metaculus(self._client))
        return not any(self._client.outbox.glob(f"{report.question.id_of_question}-*.txt"))

    def unreadable(self) -> set[int]:
        return self._client.unreadable

    def resend_comments(self, sent: Container[int]) -> Iterator[int]:
        for waiting in sorted(self._client.outbox.glob("*.txt")):
            question, post = waiting.stem.split("-")
            too_old = datetime.now(UTC).timestamp() - waiting.stat().st_mtime > COMMENT_GIVE_UP.total_seconds()
            if too_old or int(question) not in sent:
                continue
            try:
                self._client.deliver(int(post), waiting.read_text(encoding="utf-8"))
            except Exception as error:  # noqa: BLE001 - lượt sau gửi lại
                log.warning("vẫn chưa gửi được bình luận của câu %s (%s)", question, type(error).__name__)
                continue
            waiting.unlink()
            yield int(question)

    def _bot(self, paid: bool, search: bool, free: int) -> SpringTemplateBot2027:
        """Khai đủ cả bốn mô hình. Thiếu cái nào thì thư viện tự chọn cái đắt."""
        s = self._s
        main = self._llm(s.forecaster if paid else s.free[free])
        helper = self._llm(s.helper) if paid else main
        return SpringTemplateBot2027(
            research_reports_per_question=1,
            predictions_per_research_report=s.runs if paid else 1,
            use_research_summary_to_forecast=False,
            publish_reports_to_metaculus=False,  # run.py xem lại file STOP rồi mới nộp
            folder_to_save_reports_to=None,
            skip_previously_forecasted_questions=False,  # run.py đã lọc
            extra_metadata_in_explanation=True,
            metaculus_client=self._client,
            llms={"default": main, "summarizer": helper, "parser": helper,
                  "researcher": self._llm(s.searcher) if search else "no_research"},
        )

    def _llm(self, model: str) -> GeneralLlm:
        return GeneralLlm(model, allowed_tries=2, timeout=self._s.timeout_seconds, max_tokens=self._s.max_tokens,
                          api_key=self._key)
