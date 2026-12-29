"""Ghi log có che khóa. Mọi thứ ra màn hình, file log hay bảng events đều đi qua mask()."""

import logging
import os
import re
import sys
from urllib.parse import quote

SECRET_NAMES = ("METACULUS_TOKEN", "OPENROUTER_API_KEY_BOT_MAU", "OPENROUTER_API_KEY", "ASKNEWS_API_KEY",
                "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")

# Bắt cả khóa chưa khai trong .env, dựa vào hình dạng quen thuộc
_SHAPES = re.compile(
    r"sk-[A-Za-z0-9_-]{16,}"
    r"|(?<!\d)\d{8,12}:[A-Za-z0-9_-]{30,}"
    r"|(?i:(?<=bearer )|(?<=token ))[A-Za-z0-9._~+/=-]{16,}"
)


def mask(text: str) -> str:
    values = {os.environ.get(name, "") for name in SECRET_NAMES}
    values |= {quote(v, safe="") for v in values}
    for value in sorted(values, key=len, reverse=True):
        if len(value) >= 6:
            text = text.replace(value, "***")
    return _SHAPES.sub("***", text)


def mask_all(value: object) -> object:
    """Che khóa trong mọi chuỗi của một cấu trúc sẽ ghi thành JSON."""
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, dict):
        return {mask(str(k)): mask_all(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [mask_all(v) for v in value]
    return value


class _Masking(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return mask(super().format(record))  # super() đã ghép cả traceback vào chuỗi


def setup(level: int = logging.INFO) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(_Masking("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.basicConfig(level=level, handlers=[handler], force=True)
    take_over_libraries()
    sys.excepthook = lambda *exc: logging.getLogger("doibot").critical("lỗi không ai bắt", exc_info=exc)


def take_over_libraries() -> None:
    """Gỡ bộ ghi log riêng của thư viện (litellm có cái riêng), nếu không chúng in thẳng, không qua mask().

    Các thư viện gọi AI và Metaculus thì tắt hẳn, vì chúng ghi cả dự đoán của câu còn mở. Gọi lại sau khi import chúng.
    """
    for logger in list(logging.root.manager.loggerDict.values()):
        if isinstance(logger, logging.Logger):
            logger.handlers.clear()
            logger.propagate = True
    for name in ("forecasting_tools", "LiteLLM", "LiteLLM Router", "LiteLLM Proxy", "asyncio"):
        logging.getLogger(name).setLevel(logging.CRITICAL + 1)
