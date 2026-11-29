#!/usr/bin/env python3
"""Văn Voi - Zalo Group AI Bot chạy theo phiên trên GitHub Actions.

Mỗi lần chạy (phiên) bot long-polling Zalo `getUpdates` trong RUN_DURATION_SECONDS giây
(mặc định 20400s ≈ 5 giờ 40 phút), trả lời tin nhắn ngay khi có người @mention / reply bot, rồi lưu
state + lịch sử chat lên Repo Private và thoát (exit code 0).

Lưu ý bảo mật: log của Repo Public ai cũng xem được nên bot KHÔNG log nội dung tin nhắn,
chỉ log metadata (mã nhóm được băm ngắn, độ dài...). Token luôn bị che thành ***.
"""
from __future__ import annotations

import argparse
import hashlib
import logging
import os
import random
import re
import signal
import sys
import time
from dataclasses import dataclass
from typing import Any

import requests

from github_storage import BotMemory, GithubStorage, GithubStorageError
from openrouter_client import (
    DEFAULT_FALLBACK_MODELS,
    DEFAULT_MODEL,
    DEFAULT_SYSTEM_PROMPT,
    EMPTY_MENTION_REPLY,
    LLMError,
    OpenRouterClient,
    RateLimitError,
    split_message,
    strip_bot_mention,
)

log = logging.getLogger("voi.bot")

ZALO_API_BASE = "https://bot-api.zaloplatforms.com"

# Tăng số này mỗi khi sửa mã; được ghi ở đầu mỗi phiên để biết Actions đang chạy bản nào.
BOT_VERSION = "2026-11-29-r5 (1 chính + 2 dự phòng)"

# Danh sách sticker mặc định: sau mỗi câu trả lời bot chọn ngẫu nhiên một ID. Được dùng khi biến
# STICKER_IDS chưa đặt hoặc để trống; đặt STICKER_IDS để thay bằng danh sách của bạn.
# ID nào bị Zalo từ chối (lỗi 425...) sẽ tự bị bỏ qua trong phần còn lại của phiên.
# Muốn TẮT sticker: đặt biến STICKER_PROBABILITY=0.
DEFAULT_STICKER_IDS: tuple[str, ...] = (
    "009cc1d1fd9414ca4d85",
    "fde13fac03e9eab7b3f8",
    "7468b7258b60623e3b71",
    "0403d84ee40b0d55541a",
    "c47b19362573cc2d9562",
    "06ded893e4d60d8854c7",
    "aa457508494da013f95c",
    "8d73553e697b8025d96a",
    "aab673fb4fbea6e0ffaf",
    "a34979044541ac1ff550",
    "a4d57f9843ddaa83f3cc",
    "df9f0bd23797dec98786",
    "80c6f9afc5ea2cb475fb",
    "4bd131b80dfde4a3bdec",
    "b669cd00f145181b4154",
    "4a4b3e220267eb39b276",
    "da04af6d93287a762339",
    "54cf22a61ee3f7bdaef2",
    "bc1fcb76f7331e6d4722",
    "0ca67ccf408aa9d4f09b",
    "b0e5c18cfdc914974dd8",
    "27ea558369c68098d9d7",
    "4d1e3e770232eb6cb223",
)

HELP_TEXT = (
    "Gâu gâu! Em là Văn Voi 🐶\n"
    "- @tag em hoặc reply tin của em để hỏi bất cứ điều gì\n"
    "- /reset hoặc /xoa: em quên hết cuộc trò chuyện của nhóm này\n"
    "- /id: xem mã nhóm\n"
    "- /sticker <id>: thử gửi một sticker"
)
RESET_REPLY = "Gâu! Voi quên sạch rồi, mình nói chuyện lại từ đầu nha chủ nhân 🐶"


# ---------------------------------------------------------------------------
# Cấu hình
# ---------------------------------------------------------------------------


class ConfigError(Exception):
    pass


def env_str(name: str, default: str = "") -> str:
    """Đọc biến môi trường; chuỗi rỗng được coi như chưa đặt (GitHub Actions truyền '' khi thiếu)."""
    value = os.environ.get(name)
    return value.strip() if value and value.strip() else default


def env_int(name: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    raw = env_str(name)
    try:
        value = int(raw) if raw else default
    except ValueError:
        raise ConfigError(f"{name} phải là số nguyên (đang là {raw!r})") from None
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def env_float(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = env_str(name)
    try:
        value = float(raw) if raw else default
    except ValueError:
        raise ConfigError(f"{name} phải là số (đang là {raw!r})") from None
    return min(maximum, max(minimum, value))


def env_bool(name: str, default: bool) -> bool:
    raw = env_str(name).lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on", "y")


def env_list(name: str) -> tuple[str, ...]:
    """Tách danh sách theo dấu phẩy/chấm phẩy/khoảng trắng; bỏ dấu nháy, ngoặc; bỏ trùng."""
    parts = (p.strip("\"'`[](){}") for p in re.split(r"[,;\s]+", env_str(name)))
    return tuple(dict.fromkeys(p for p in parts if p))


def fallback_models_from_env() -> tuple[str, ...]:
    """OPENROUTER_FALLBACK_MODELS (cách nhau bằng dấu phẩy); 'none' = không dùng dự phòng."""
    raw = env_list("OPENROUTER_FALLBACK_MODELS") or env_list("OPENROUTER_FALLBACK_MODEL")
    if not raw:
        return DEFAULT_FALLBACK_MODELS
    if len(raw) == 1 and raw[0].lower() in ("none", "off", "no", "-"):
        return ()
    return raw


@dataclass(frozen=True)
class Config:
    zalo_token: str
    openrouter_key: str
    memory_repo: str
    pat_token: str
    bot_name: str
    memory_branch: str | None
    allow_public_memory_repo: bool
    run_duration: int
    poll_timeout: int
    model: str
    fallback_models: tuple[str, ...]
    system_prompt: str
    max_tokens: int
    temperature: float
    llm_timeout: int
    max_history: int
    sticker_ids: tuple[str, ...]
    sticker_probability: float
    allowed_chat_ids: frozenset[str]
    allow_private: bool
    flush_interval: int
    max_message_age: int
    send_typing: bool
    use_offset: bool
    check_only: bool

    @classmethod
    def from_env(cls) -> "Config":
        required = ["ZALO_BOT_TOKEN", "OPENROUTER_API_KEY", "MEMORY_REPO", "PAT_TOKEN"]
        missing = [n for n in required if not env_str(n)]
        if missing:
            raise ConfigError(
                "Thiếu biến môi trường/Secrets: " + ", ".join(missing)
                + ". Vào Settings → Secrets and variables → Actions để thêm."
            )
        return cls(
            zalo_token=env_str("ZALO_BOT_TOKEN"),
            openrouter_key=env_str("OPENROUTER_API_KEY"),
            memory_repo=env_str("MEMORY_REPO"),
            pat_token=env_str("PAT_TOKEN"),
            bot_name=env_str("BOT_NAME"),
            memory_branch=env_str("MEMORY_BRANCH") or None,
            allow_public_memory_repo=env_bool("ALLOW_PUBLIC_MEMORY_REPO", False),
            run_duration=env_int("RUN_DURATION_SECONDS", 20400, minimum=5),
            poll_timeout=env_int("POLL_TIMEOUT_SECONDS", 25, minimum=1, maximum=30),
            model=env_str("OPENROUTER_MODEL", DEFAULT_MODEL),
            fallback_models=fallback_models_from_env(),
            system_prompt=env_str("SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT),
            max_tokens=env_int("MAX_TOKENS", 1200, minimum=50, maximum=4000),
            temperature=env_float("TEMPERATURE", 0.8, 0.0, 2.0),
            llm_timeout=env_int("LLM_TIMEOUT_SECONDS", 60, minimum=10, maximum=180),
            max_history=env_int("MAX_HISTORY_MESSAGES", 16, minimum=2, maximum=60),
            sticker_ids=env_list("STICKER_IDS") or DEFAULT_STICKER_IDS,
            sticker_probability=env_float("STICKER_PROBABILITY", 1.0, 0.0, 1.0),
            allowed_chat_ids=frozenset(env_list("ALLOWED_CHAT_IDS")),
            allow_private=env_bool("ALLOW_PRIVATE", True),
            flush_interval=env_int("FLUSH_INTERVAL_SECONDS", 20, minimum=0),
            max_message_age=env_int("MAX_MESSAGE_AGE_SECONDS", 0, minimum=0),
            send_typing=env_bool("SEND_TYPING", False),
            use_offset=env_bool("ZALO_USE_OFFSET", True),
            check_only=env_bool("CHECK_ONLY", False),
        )

    def secrets(self) -> list[str]:
        return [self.zalo_token, self.openrouter_key, self.pat_token]


# ---------------------------------------------------------------------------
# Logging (che token)
# ---------------------------------------------------------------------------

_BOT_URL_RE = re.compile(r"/bot[0-9A-Za-z:_\-]+/")


class RedactingFormatter(logging.Formatter):
    def __init__(self, secrets: list[str]) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S")
        self._secrets = sorted({s for s in secrets if s and len(s) >= 6}, key=len, reverse=True)

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)  # đã gồm cả traceback nếu có
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return _BOT_URL_RE.sub("/bot***/", text)


def setup_logging(secrets: list[str]) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(RedactingFormatter(secrets))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def describe_quota(quota: dict[str, Any] | None) -> str:
    """Mô tả hạn mức free của OpenRouter hôm nay (chuỗi rỗng nếu không đọc được)."""
    if not quota:
        return ""
    used, limit, remaining = quota.get("used"), quota.get("limit"), quota.get("remaining")
    text = f"Hạn mức free OpenRouter hôm nay: đã dùng {used}/{limit}, còn {remaining}"
    if str(remaining).strip() == "0":
        text += " (HẾT, reset lúc 00:00 UTC = 07:00 giờ Việt Nam; nạp $10 credits để lên 1.000 yêu cầu/ngày)"
    return text


def chat_tag(chat_id: str) -> str:
    """Mã nhóm băm ngắn dùng trong log công khai."""
    return hashlib.sha1(str(chat_id).encode()).hexdigest()[:6]


# ---------------------------------------------------------------------------
# Zalo Bot API client
# ---------------------------------------------------------------------------


class ZaloApiError(Exception):
    def __init__(self, code: int, description: str) -> None:
        super().__init__(f"Zalo API lỗi {code}: {description}")
        self.code = code
        self.description = description


class ZaloNetworkError(Exception):
    pass


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _update_id(update: dict[str, Any]) -> int | None:
    for key in ("update_id", "updateId"):
        value = update.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.isdigit():
            return int(value)
    return None


class ZaloClient:
    def __init__(self, token: str) -> None:
        # URL có dạng https://bot-api.zaloplatforms.com/bot{TOKEN}/{method}
        self.base = f"{ZALO_API_BASE}/bot{token}"
        self.session = requests.Session()
        self._timeout_as_str = True  # theo tài liệu Zalo, timeout là chuỗi; tự đổi nếu bị 400
        self._offset_ok = True

    def _call(
        self, method: str, payload: dict[str, Any] | None = None, timeout: float = 20, http: str = "POST"
    ) -> Any:
        url = f"{self.base}/{method}"
        try:
            if http == "GET":
                resp = self.session.get(url, timeout=timeout)
            else:
                resp = self.session.post(url, json=payload if payload is not None else {}, timeout=timeout)
        except requests.RequestException as exc:
            raise ZaloNetworkError(f"{method}: {type(exc).__name__}") from None
        try:
            data = resp.json()
        except ValueError:
            raise ZaloApiError(resp.status_code, "phản hồi không phải JSON") from None
        if not isinstance(data, dict):
            raise ZaloApiError(resp.status_code, "phản hồi bất thường")
        error_code = data.get("error_code")
        if data.get("ok") is False or (error_code not in (None, 0, "0")):
            raise ZaloApiError(
                _as_int(error_code, resp.status_code),
                str(data.get("description") or data.get("message") or "")[:200],
            )
        if resp.status_code >= 400:
            raise ZaloApiError(resp.status_code, str(data.get("description") or "")[:200])
        return data.get("result", data)

    # -- nhận tin ----------------------------------------------------------
    def get_updates(self, timeout: int, offset: int | None = None) -> tuple[list[dict[str, Any]], int | None]:
        """Long polling. Trả về (danh sách update, offset kế tiếp nếu API có update_id)."""
        result: Any = None
        for attempt in range(3):
            payload: dict[str, Any] = {"timeout": str(timeout) if self._timeout_as_str else int(timeout)}
            if offset is not None and self._offset_ok:
                payload["offset"] = offset
            try:
                result = self._call("getUpdates", payload, timeout=timeout + 15)
                break
            except ZaloApiError as exc:
                if exc.code == 408:  # hết thời gian poll mà không có tin mới: bình thường
                    return [], None
                if exc.code == 400 and attempt < 2:
                    if "offset" in payload:
                        self._offset_ok = False
                        log.warning("getUpdates báo 400 khi gửi offset → bỏ offset, dùng chống trùng message_id")
                    else:
                        self._timeout_as_str = not self._timeout_as_str
                        log.warning("getUpdates báo 400 → đổi kiểu dữ liệu của timeout")
                    continue
                raise
        return self._parse_updates(result)

    @staticmethod
    def _parse_updates(result: Any) -> tuple[list[dict[str, Any]], int | None]:
        items: list[dict[str, Any]] = []
        if isinstance(result, list):
            items = [u for u in result if isinstance(u, dict)]
        elif isinstance(result, dict):
            if "message" in result or "event_name" in result:
                items = [result]
            else:
                for key in ("updates", "items"):
                    if isinstance(result.get(key), list):
                        items = [u for u in result[key] if isinstance(u, dict)]
                        break
        ids = [uid for uid in (_update_id(u) for u in items) if uid is not None]
        return items, (max(ids) + 1 if ids else None)

    # -- gửi tin -------------------------------------------------------------
    def get_me(self) -> dict[str, Any]:
        result = self._call("getMe", http="GET")
        return result if isinstance(result, dict) else {}

    def delete_webhook(self) -> None:
        self._call("deleteWebhook", {})

    def send_message(self, chat_id: str, text: str) -> None:
        self._call("sendMessage", {"chat_id": chat_id, "text": text})

    def send_sticker(self, chat_id: str, sticker_id: str) -> None:
        self._call("sendSticker", {"chat_id": chat_id, "sticker": sticker_id})

    def send_chat_action(self, chat_id: str, action: str = "typing") -> None:
        self._call("sendChatAction", {"chat_id": chat_id, "action": action}, timeout=10)


# ---------------------------------------------------------------------------
# Bot
# ---------------------------------------------------------------------------


class ShutdownRequested(BaseException):
    """Được ném từ signal handler (SIGTERM/SIGINT) để thoát sạch và lưu state."""


def parse_command(text: str) -> tuple[str, str]:
    """'/reset abc' → ('/reset', 'abc'). Không phải lệnh → ('', '')."""
    if not text.startswith("/"):
        return "", ""
    parts = text.split(None, 1)
    cmd = parts[0].lower().split("@")[0]
    return cmd, (parts[1].strip() if len(parts) > 1 else "")


class VoiBot:
    def __init__(self, cfg: Config, zalo: ZaloClient, llm: OpenRouterClient, memory: BotMemory) -> None:
        self.cfg = cfg
        self.zalo = zalo
        self.llm = llm
        self.memory = memory
        self.bot_id = ""
        self.names: list[str] = [cfg.bot_name] if cfg.bot_name else []
        self.replied = 0
        self._stopping = False
        self._webhook_deleted = False
        self._bad_stickers: set[str] = set()
        self._warned_no_sticker = False
        self._last_flush = time.monotonic()

    # -- chuẩn bị -------------------------------------------------------------
    def prepare(self) -> None:
        me = self.zalo.get_me()
        self.bot_id = str(me.get("id") or "")
        for key in ("display_name", "account_name", "name", "username"):
            value = me.get(key)
            if isinstance(value, str) and value.strip():
                self.names.append(value.strip())
        log.info("Zalo bot sẵn sàng (id=%s…, %d tên để nhận diện @mention)", self.bot_id[:4], len(self.names))
        if not self.names:
            log.warning("Chưa biết tên bot để lọc @mention - hãy đặt secret BOT_NAME đúng tên bot trên Zalo")
        self._log_sticker_config()
        self._log_llm_config()

    def _log_llm_config(self) -> None:
        log.info("Bản mã: %s", BOT_VERSION)
        log.info("Model (thử lần lượt): %s", " → ".join(self.llm.models))
        quota_line = describe_quota(self.llm.free_quota())
        if quota_line:
            log.info("%s", quota_line)

    def _log_sticker_config(self) -> None:
        ids = self.cfg.sticker_ids
        if not ids:
            log.warning(
                "STICKER_IDS đang TRỐNG nên bot sẽ KHÔNG gửi sticker. Hãy đặt STICKER_IDS (tab Variables), "
                "rồi Cancel phiên hiện tại hoặc chờ phiên kế tiếp để cấu hình mới có hiệu lực"
            )
            return
        source = "biến STICKER_IDS" if env_str("STICKER_IDS") else "mặc định trong code"
        log.info(
            "Sticker: %d ID (%s), xác suất gửi %d%%", len(ids), source, round(self.cfg.sticker_probability * 100)
        )
        for sid in ids:
            if not re.fullmatch(r"[0-9a-fA-F]{20}", sid):
                log.warning("Sticker ID %r không có dạng 20 ký tự hex thường gặp; nếu Zalo báo 425 thì ID này sai", sid)

    def request_stop(self) -> None:
        self._stopping = True

    # -- vòng lặp chính --------------------------------------------------------
    def run(self, duration: int) -> None:
        deadline = time.monotonic() + duration
        log.info("Bắt đầu phiên %ds (poll timeout %ds)", duration, self.cfg.poll_timeout)
        failures = 0
        try:
            while not self._stopping:
                remaining = deadline - time.monotonic()
                poll_timeout = int(min(self.cfg.poll_timeout, remaining - 1))
                if poll_timeout < 1:
                    break
                try:
                    updates, next_offset = self.zalo.get_updates(poll_timeout, self._offset_for_request())
                    failures = 0
                except ZaloApiError as exc:
                    if exc.code == 409 and not self._webhook_deleted:
                        # đang có webhook → getUpdates bị chặn; tự gỡ webhook
                        log.warning("getUpdates bị chặn (409): đang có webhook, gọi deleteWebhook")
                        self._webhook_deleted = True
                        self._try(self.zalo.delete_webhook)
                        continue
                    failures += 1
                    log.warning("getUpdates lỗi: %s", exc)
                    self._sleep_backoff(failures, deadline)
                    continue
                except ZaloNetworkError as exc:
                    failures += 1
                    log.warning("getUpdates lỗi mạng: %s", exc)
                    self._sleep_backoff(failures, deadline)
                    continue

                if next_offset is not None:
                    self.memory.set_offset(next_offset)
                for update in updates:
                    self._safe_handle(update)
                self._maybe_flush()
        except ShutdownRequested:
            log.warning("Nhận tín hiệu dừng (SIGTERM/SIGINT) → lưu state rồi thoát")
        finally:
            self._stopping = True  # chặn signal handler ném lỗi lần nữa khi đang lưu
            ok = self.memory.flush()
            log.info("Kết thúc phiên: đã trả lời %d tin, lưu state %s", self.replied, "OK" if ok else "CÒN LỖI")

    def _offset_for_request(self) -> int | None:
        return self.memory.last_offset if self.cfg.use_offset else None

    def _sleep_backoff(self, failures: int, deadline: float) -> None:
        delay = min(2 ** min(failures, 5), 30)
        time.sleep(max(0.0, min(delay, deadline - time.monotonic() - 1)))

    def _maybe_flush(self) -> None:
        if self.memory.dirty and time.monotonic() - self._last_flush >= self.cfg.flush_interval:
            self.memory.flush()
            self._last_flush = time.monotonic()

    @staticmethod
    def _try(func: Any, *args: Any) -> bool:
        try:
            func(*args)
            return True
        except (ZaloApiError, ZaloNetworkError) as exc:
            log.warning("%s", exc)
            return False

    def _safe_handle(self, update: dict[str, Any]) -> None:
        try:
            self.handle_update(update)
        except ShutdownRequested:
            raise
        except Exception as exc:  # không để 1 tin lỗi làm chết cả phiên
            log.exception("Lỗi khi xử lý một tin nhắn (%s)", type(exc).__name__)

    # -- xử lý 1 tin nhắn -------------------------------------------------------
    def _too_old(self, msg: dict[str, Any]) -> bool:
        limit = self.cfg.max_message_age
        if limit <= 0:
            return False
        try:
            ts = float(msg.get("date"))
        except (TypeError, ValueError):
            return False
        if ts > 1e11:  # mili-giây
            ts /= 1000.0
        return time.time() - ts > limit

    def handle_update(self, update: dict[str, Any]) -> None:
        event = str(update.get("event_name") or "")
        msg = update.get("message")
        if not isinstance(msg, dict):
            return
        text = msg.get("text")
        if not isinstance(text, str) or not text.strip():
            return
        if event and not event.startswith("message.text"):
            return  # bỏ qua ảnh/sticker/... để tiết kiệm lượt gửi

        sender = msg.get("from") if isinstance(msg.get("from"), dict) else {}
        chat = msg.get("chat") if isinstance(msg.get("chat"), dict) else {}
        chat_id = str(chat.get("id") or "").strip()
        if not chat_id:
            return
        sender_id = str(sender.get("id") or "")
        if sender.get("is_bot") or (self.bot_id and sender_id == self.bot_id):
            return
        chat_type = str(chat.get("chat_type") or chat.get("type") or "").upper()
        is_group = chat_type == "GROUP"

        msg_id = str(msg.get("message_id") or "")
        if msg_id:
            key = f"{chat_id}:{msg_id}"
            if self.memory.seen(key):
                return
            self.memory.mark_seen(key)
        if self._too_old(msg):
            log.info("Bỏ qua tin quá cũ (nhóm %s)", chat_tag(chat_id))
            return

        cleaned = strip_bot_mention(text, self.names)
        cmd, arg = parse_command(cleaned)

        # /id luôn dùng được để bạn lấy chat_id cho ALLOWED_CHAT_IDS
        if cmd == "/id":
            self.send_text(chat_id, f"chat_id: {chat_id}\nloại: {chat_type or 'không rõ'}")
            return
        if self.cfg.allowed_chat_ids and chat_id not in self.cfg.allowed_chat_ids:
            log.info("Bỏ qua nhóm %s (không có trong ALLOWED_CHAT_IDS)", chat_tag(chat_id))
            return
        if not is_group and not self.cfg.allow_private:
            return

        log.info("Tin mới: nhóm=%s loại=%s dài=%d ký tự", chat_tag(chat_id), chat_type or "?", len(text))

        if cmd in ("/reset", "/xoa", "/xóa", "/clear"):
            self.memory.reset(chat_id)
            self.send_text(chat_id, RESET_REPLY)
            log.info("Đã xoá trí nhớ nhóm %s", chat_tag(chat_id))
            return
        if cmd in ("/help", "/start"):
            self.send_text(chat_id, HELP_TEXT)
            return
        if cmd == "/sticker":
            self.test_sticker(chat_id, arg)
            return
        if not cleaned:  # chỉ gọi tên bot, không hỏi gì
            self.send_text(chat_id, EMPTY_MENTION_REPLY)
            return

        self.answer(chat_id, cleaned, str(sender.get("display_name") or "").strip(), is_group)

    def answer(self, chat_id: str, question: str, sender_name: str, is_group: bool) -> None:
        if self.cfg.send_typing:
            self._try(self.zalo.send_chat_action, chat_id, "typing")
        user_content = f"{sender_name or 'chủ nhân'}: {question}" if is_group else question
        history = self.memory.get_history(chat_id)
        result = self.llm.reply(history + [{"role": "user", "content": user_content}])

        sent = self.send_text(chat_id, result.text)
        if not result.ok:
            return  # câu xin lỗi dễ thương không được lưu vào trí nhớ, cũng không kèm sticker
        self.memory.append_exchange(chat_id, user_content, result.text)
        if sent:
            self.maybe_send_sticker(chat_id)

    # -- gửi tin / sticker ---------------------------------------------------------
    def send_text(self, chat_id: str, text: str) -> bool:
        chunks = split_message(text)
        for i, chunk in enumerate(chunks):
            if i:
                time.sleep(0.4)  # giữ đúng thứ tự tin nhắn
            if not self._try(self.zalo.send_message, chat_id, chunk):
                return False
        if chunks:
            self.replied += 1
        return bool(chunks)

    def maybe_send_sticker(self, chat_id: str) -> None:
        if not self.cfg.sticker_ids:
            return
        pool = [s for s in self.cfg.sticker_ids if s not in self._bad_stickers]
        if not pool:
            if not self._warned_no_sticker:
                self._warned_no_sticker = True
                log.warning("Mọi sticker ID đều bị Zalo từ chối trong phiên này, bot sẽ không gửi sticker nữa")
            return
        if random.random() >= self.cfg.sticker_probability:
            return
        sticker = random.choice(pool)
        try:
            self.zalo.send_sticker(chat_id, sticker)
            log.info("Đã gửi sticker (nhóm %s)", chat_tag(chat_id))
        except ZaloApiError as exc:
            log.warning("Gửi sticker thất bại: %s", exc)
            if exc.code in (400, 404, 425):  # ID sai → không thử lại trong phiên này
                self._bad_stickers.add(sticker)
        except ZaloNetworkError as exc:
            log.warning("Gửi sticker thất bại: %s", exc)

    def test_sticker(self, chat_id: str, sticker_id: str) -> None:
        if not sticker_id:
            self.send_text(chat_id, "Gõ: /sticker <sticker_id> để Voi gửi thử một sticker nha 🐶")
            return
        try:
            self.zalo.send_sticker(chat_id, sticker_id)
        except ZaloApiError as exc:
            log.warning("Thử sticker thất bại: %s", exc)
            self.send_text(chat_id, f"Zalo không nhận sticker này (mã lỗi {exc.code}). Kiểm tra lại sticker_id nha 🐾")
        except ZaloNetworkError as exc:
            log.warning("Thử sticker thất bại: %s", exc)


# ---------------------------------------------------------------------------
# Kiểm tra cấu hình (--check) & main
# ---------------------------------------------------------------------------


def run_check(cfg: Config, zalo: ZaloClient, llm: OpenRouterClient, storage: GithubStorage) -> int:
    ok = True
    try:
        me = zalo.get_me()
        name = me.get("display_name") or me.get("account_name") or "?"
        log.info("✅ Zalo: token hợp lệ, bot = %s", name)
    except (ZaloApiError, ZaloNetworkError) as exc:
        ok = False
        log.error("❌ Zalo: %s", exc)
    try:
        info = storage.check_access()
        state = storage.load_state()
        log.info(
            "✅ GitHub: repo %s (private=%s), đọc được state (last_offset=%s)",
            storage.repo,
            info.get("private"),
            state.get("last_offset"),
        )
    except GithubStorageError as exc:
        ok = False
        log.error("❌ GitHub: %s", exc)
    log.info(
        "ℹ️ Kiểm tra %d model (mỗi model tốn 1 lượt trong hạn mức free của OpenRouter): %s",
        len(llm.models),
        ", ".join(llm.models),
    )
    quota_line = describe_quota(llm.free_quota())
    if quota_line:
        log.info("ℹ️ %s", quota_line)
    for model in llm.models:
        try:
            llm.call_model(model, [{"role": "user", "content": "Chào Voi!"}], max_tokens=120)
            log.info("✅ OpenRouter: model %s trả lời được", model)
        except RateLimitError:
            log.warning("⚠️ OpenRouter: model %s đang bị rate limit (429) - key vẫn hợp lệ", model)
        except LLMError as exc:
            ok = False
            log.error("❌ OpenRouter: model %s lỗi: %s", model, exc)
    if cfg.sticker_ids:
        source = "biến STICKER_IDS" if env_str("STICKER_IDS") else "mặc định trong code"
        log.info(
            "ℹ️ Có %d sticker ID (%s), xác suất gửi %d%%. Dùng /sticker <id> trong nhóm để thử ID khác",
            len(cfg.sticker_ids), source, round(cfg.sticker_probability * 100),
        )
    else:
        log.info("ℹ️ Không có sticker ID nên bot sẽ không gửi sticker")
    log.info("Kết quả kiểm tra: %s", "TẤT CẢ OK" if ok else "CÓ LỖI, xem các dòng ❌ ở trên")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Văn Voi - Zalo Group AI Bot (chạy theo phiên)")
    parser.add_argument("--check", action="store_true", help="chỉ kiểm tra token/repo/model rồi thoát")
    args = parser.parse_args(argv)

    try:
        cfg = Config.from_env()
    except ConfigError as exc:
        setup_logging([])
        log.error("%s", exc)
        return 1
    setup_logging(cfg.secrets())

    try:
        storage = GithubStorage(
            cfg.memory_repo,
            cfg.pat_token,
            branch=cfg.memory_branch,
            allow_public_repo=cfg.allow_public_memory_repo,
        )
    except GithubStorageError as exc:
        log.error("%s", exc)
        return 1
    zalo = ZaloClient(cfg.zalo_token)
    llm = OpenRouterClient(
        cfg.openrouter_key,
        model=cfg.model,
        fallback_models=cfg.fallback_models,
        system_prompt=cfg.system_prompt,
        timeout=cfg.llm_timeout,
        max_tokens=cfg.max_tokens,
        temperature=cfg.temperature,
    )

    if args.check or cfg.check_only:
        return run_check(cfg, zalo, llm, storage)

    try:
        storage.check_access()
        memory = BotMemory(storage, max_messages=cfg.max_history)
        memory.load()
    except GithubStorageError as exc:
        log.error("Không dùng được Repo Private: %s", exc)
        return 1

    bot = VoiBot(cfg, zalo, llm, memory)
    try:
        bot.prepare()
    except (ZaloApiError, ZaloNetworkError) as exc:
        log.error("Không kết nối được Zalo Bot API: %s", exc)
        return 1

    def _on_signal(signum: int, _frame: Any) -> None:
        if not bot._stopping:
            bot.request_stop()
            raise ShutdownRequested()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    bot.run(cfg.run_duration)
    return 0


if __name__ == "__main__":
    sys.exit(main())
