"""Xếp lỗi vào nhóm, vì mỗi nhóm có cách xử lý riêng: lỗi mạng thì chờ, lỗi khóa thì gọi người, lỗi logic thì hạ cấp."""

import os
import socket
import ssl
from collections.abc import Iterator

import httpx

NETWORK, KEY, LOGIC, MONEY, STOPPED = "mang", "khoa", "logic", "het_tien", "dung"


class MissingKey(RuntimeError):
    """Chưa điền khóa trong .env. Xử lý như khóa sai: tạm giữ bot và gọi người."""

    group = KEY


def require_key(name: str) -> None:
    if not os.environ.get(name):
        raise MissingKey(f"chưa điền {name} trong .env")


def classify(error: BaseException) -> str:
    """Không nhận ra thì coi là lỗi logic. Lỗi bọc lỗi thì lần theo nguyên nhân ở bên trong."""
    return next((group for e in walk(error) if (group := _classify_one(e)) != LOGIC), LOGIC)


def walk(error: BaseException) -> Iterator[BaseException]:
    """Lỗi này rồi tới các lỗi nó bọc: raise ... from ..., và nhóm lỗi của các việc chạy song song."""
    waiting, seen = [error], set()
    while waiting:
        current = waiting.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        if isinstance(current, BaseExceptionGroup):
            waiting.extend(current.exceptions)
        if current.__cause__ is not None:
            waiting.append(current.__cause__)


def _classify_one(error: BaseException) -> str:
    group = getattr(error, "group", None)
    if group in (NETWORK, KEY, MONEY, STOPPED):
        return group
    code = getattr(error, "status_code", None)
    if code is None:
        code = getattr(getattr(error, "response", None), "status_code", None)
    if isinstance(code, int):
        if code == 403 and hasattr(error, "llm_provider"):
            # OpenRouter dùng 403 cho cả khóa chạm hạn mức chi lẫn câu hỏi bị kiểm duyệt, không phải khi khóa sai
            return MONEY if "limit exceeded" in str(error).lower() else LOGIC
        return _classify_http(code)
    if isinstance(error, ConnectionError | TimeoutError | socket.gaierror | ssl.SSLError | httpx.TransportError):
        return NETWORK
    # requests là thư viện mà forecasting-tools dùng để gọi Metaculus
    if isinstance(error, OSError) and type(error).__module__.split(".")[0] == "requests":
        return NETWORK
    return LOGIC


def _classify_http(code: int) -> str:
    if code == 402:
        return MONEY
    if code in (401, 403):
        return KEY
    return NETWORK if code in (408, 429) or code >= 500 else LOGIC
