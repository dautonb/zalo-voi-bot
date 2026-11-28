"""Lưu state (`state.json`) và lịch sử chat (`chats/{chat_id}.json`) vào GitHub Private Repo.

Dùng GitHub REST API (Contents API):
    https://api.github.com/repos/{MEMORY_REPO}/contents/{path}

Không in nội dung chat ra log (log của Repo Public ai cũng xem được).
"""
from __future__ import annotations

import base64
import json
import logging
import re
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import requests

log = logging.getLogger("voi.storage")

GITHUB_API = "https://api.github.com"
STATE_PATH = "state.json"
CHATS_DIR = "chats"

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class GithubStorageError(Exception):
    pass


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_chat_filename(chat_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(chat_id)) or "unknown"


class GithubStorage:
    """Đọc/ghi JSON lên repo private qua Contents API (có cache sha để ghi nhanh)."""

    def __init__(
        self,
        repo: str,
        token: str,
        branch: str | None = None,
        timeout: int = 25,
        allow_public_repo: bool = False,
    ) -> None:
        repo = (repo or "").strip().strip("/")
        if not _REPO_RE.match(repo):
            raise GithubStorageError(
                "MEMORY_REPO phải có dạng 'ten-nguoi-dung/ten-repo' "
                f"(đang là: {repo!r})"
            )
        self.repo = repo
        self.branch = (branch or "").strip() or None
        self.timeout = timeout
        self.allow_public_repo = allow_public_repo
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "zalo-voi-bot",
            }
        )
        self._shas: dict[str, str] = {}

    # -- HTTP helpers -----------------------------------------------------
    def _url(self, path: str) -> str:
        return f"{GITHUB_API}/repos/{self.repo}/contents/{quote(path, safe='/')}"

    def _ref_params(self) -> dict[str, str]:
        return {"ref": self.branch} if self.branch else {}

    def _request(self, method: str, url: str, retries: int = 3, **kwargs: Any) -> requests.Response:
        last_resp: requests.Response | None = None
        last_exc: Exception | None = None
        for attempt in range(retries):
            try:
                resp = self.session.request(method, url, timeout=self.timeout, **kwargs)
            except requests.RequestException as exc:
                last_exc = exc
                time.sleep(1.5 * (attempt + 1))
                continue
            last_resp = resp
            retry_after = resp.headers.get("Retry-After")
            transient = resp.status_code in (500, 502, 503, 504, 429) or (
                resp.status_code == 403 and retry_after
            )
            if transient and attempt < retries - 1:
                try:
                    wait = min(float(retry_after), 30.0) if retry_after else 1.5 * (attempt + 1)
                except ValueError:
                    wait = 2.0
                time.sleep(wait)
                continue
            return resp
        if last_resp is not None:
            return last_resp
        raise GithubStorageError(
            f"Không kết nối được GitHub API ({type(last_exc).__name__ if last_exc else '?'})"
        )

    @staticmethod
    def _fail(resp: requests.Response, action: str) -> GithubStorageError:
        try:
            msg = resp.json().get("message", "")
        except ValueError:
            msg = resp.text[:150]
        return GithubStorageError(f"{action}: HTTP {resp.status_code} {msg}".strip())

    # -- Kiểm tra truy cập --------------------------------------------------
    def check_access(self) -> dict[str, Any]:
        resp = self._request("GET", f"{GITHUB_API}/repos/{self.repo}")
        if resp.status_code == 401:
            raise GithubStorageError("PAT_TOKEN sai hoặc đã hết hạn (HTTP 401)")
        if resp.status_code == 404:
            raise GithubStorageError(
                f"Không thấy repo '{self.repo}'. Kiểm tra MEMORY_REPO và đảm bảo PAT_TOKEN "
                "đã được cấp quyền vào repo này (HTTP 404)"
            )
        if resp.status_code != 200:
            raise self._fail(resp, "Kiểm tra repo")
        data = resp.json()
        if not data.get("private") and not self.allow_public_repo:
            raise GithubStorageError(
                f"Repo '{self.repo}' đang là PUBLIC - lịch sử chat sẽ bị lộ! "
                "Hãy chuyển repo sang Private (hoặc đặt ALLOW_PUBLIC_MEMORY_REPO=true "
                "nếu bạn thật sự chấp nhận)."
            )
        perms = data.get("permissions")
        if isinstance(perms, dict) and not (perms.get("push") or perms.get("admin")):
            raise GithubStorageError(
                "PAT_TOKEN không có quyền ghi (cần Repository permissions → Contents: Read and write)"
            )
        return data

    # -- Đọc / ghi JSON -------------------------------------------------------
    def read_json(self, path: str) -> Any | None:
        resp = self._request("GET", self._url(path), params=self._ref_params())
        if resp.status_code == 404:
            self._shas.pop(path, None)
            return None
        if resp.status_code != 200:
            raise self._fail(resp, f"Đọc {path}")
        data = resp.json()
        if not isinstance(data, dict) or "sha" not in data:
            raise GithubStorageError(f"Đọc {path}: '{path}' không phải file")
        self._shas[path] = data["sha"]
        encoded = data.get("content")
        if data.get("encoding") != "base64" or encoded is None:
            raise GithubStorageError(f"Đọc {path}: file quá lớn hoặc sai định dạng")
        try:
            return json.loads(base64.b64decode(encoded).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            log.warning("File %s hỏng (không phải JSON hợp lệ), sẽ bị ghi đè khi lưu", path)
            return None

    def _fetch_sha(self, path: str) -> str | None:
        resp = self._request("GET", self._url(path), params=self._ref_params())
        if resp.status_code == 404:
            self._shas.pop(path, None)
            return None
        if resp.status_code != 200:
            raise self._fail(resp, f"Lấy sha của {path}")
        data = resp.json()
        sha = data.get("sha") if isinstance(data, dict) else None
        if sha:
            self._shas[path] = sha
        return sha

    def write_json(self, path: str, obj: Any, message: str) -> None:
        body: dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(
                json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
            ).decode("ascii"),
        }
        if self.branch:
            body["branch"] = self.branch
        sha = self._shas.get(path)
        for attempt in range(3):
            if sha:
                body["sha"] = sha
            else:
                body.pop("sha", None)
            resp = self._request("PUT", self._url(path), json=body)
            if resp.status_code in (200, 201):
                content = resp.json().get("content") or {}
                if content.get("sha"):
                    self._shas[path] = content["sha"]
                return
            if resp.status_code in (409, 422) and attempt < 2:
                # sha lệch hoặc thiếu: lấy sha mới nhất rồi thử lại
                sha = self._fetch_sha(path)
                continue
            raise self._fail(resp, f"Ghi {path}")

    def delete_file(self, path: str, message: str) -> bool:
        sha = self._shas.get(path) or self._fetch_sha(path)
        if not sha:
            return False
        for attempt in range(2):
            body: dict[str, Any] = {"message": message, "sha": sha}
            if self.branch:
                body["branch"] = self.branch
            resp = self._request("DELETE", self._url(path), json=body)
            if resp.status_code == 200:
                self._shas.pop(path, None)
                return True
            if resp.status_code == 404:
                self._shas.pop(path, None)
                return False
            if resp.status_code in (409, 422) and attempt == 0:
                sha = self._fetch_sha(path)
                if not sha:
                    return False
                continue
            raise self._fail(resp, f"Xoá {path}")
        return False

    # -- API mức cao ------------------------------------------------------------
    def load_state(self) -> dict[str, Any]:
        data = self.read_json(STATE_PATH)
        return data if isinstance(data, dict) else {}

    def save_state(self, state: dict[str, Any]) -> None:
        self.write_json(STATE_PATH, state, "bot: cập nhật state")

    @staticmethod
    def chat_path(chat_id: str) -> str:
        return f"{CHATS_DIR}/{safe_chat_filename(chat_id)}.json"

    def load_chat(self, chat_id: str) -> list[dict[str, Any]]:
        data = self.read_json(self.chat_path(chat_id))
        if not isinstance(data, dict):
            return []
        msgs = data.get("messages")
        if not isinstance(msgs, list):
            return []
        return [
            m
            for m in msgs
            if isinstance(m, dict)
            and m.get("role") in ("user", "assistant")
            and isinstance(m.get("content"), str)
        ]

    def save_chat(self, chat_id: str, messages: list[dict[str, Any]]) -> None:
        payload = {"chat_id": str(chat_id), "updated_at": _now_iso(), "messages": messages}
        self.write_json(
            self.chat_path(chat_id), payload, f"bot: cập nhật chat {safe_chat_filename(chat_id)}"
        )

    def delete_chat(self, chat_id: str) -> bool:
        return self.delete_file(
            self.chat_path(chat_id), f"bot: xoá trí nhớ chat {safe_chat_filename(chat_id)}"
        )


class BotMemory:
    """Bộ nhớ trong RAM của 1 phiên, đồng bộ với GitHubStorage.

    - state: last_offset + danh sách message_id đã xử lý (chống trả lời lặp)
    - chats: tối đa `max_messages` tin gần nhất của từng nhóm
    Chỉ ghi lên GitHub khi có thay đổi (phiên "im lặng" không tạo commit nào).
    """

    MAX_CONTENT_CHARS = 2500

    def __init__(
        self, storage: GithubStorage, max_messages: int = 16, processed_keep: int = 300
    ) -> None:
        self.storage = storage
        self.max_messages = max(2, max_messages)
        self.last_offset: int | None = None
        self._processed: deque[str] = deque(maxlen=processed_keep)
        self._processed_set: set[str] = set()
        self._chats: dict[str, list[dict[str, Any]]] = {}
        self._dirty_chats: set[str] = set()
        self._state_dirty = False

    # -- state ------------------------------------------------------------
    def load(self) -> None:
        state = self.storage.load_state()
        offset = state.get("last_offset")
        self.last_offset = offset if isinstance(offset, int) else None
        for mid in state.get("processed_ids", []) or []:
            self._remember(str(mid))
        log.info(
            "Đã tải state: last_offset=%s, %d message_id đã xử lý",
            self.last_offset,
            len(self._processed),
        )

    def _remember(self, key: str) -> None:
        if key in self._processed_set:
            return
        if len(self._processed) == self._processed.maxlen:
            self._processed_set.discard(self._processed[0])
        self._processed.append(key)
        self._processed_set.add(key)

    def seen(self, key: str) -> bool:
        return key in self._processed_set

    def mark_seen(self, key: str) -> None:
        if key not in self._processed_set:
            self._remember(key)
            self._state_dirty = True

    def set_offset(self, offset: int) -> None:
        if self.last_offset is None or offset > self.last_offset:
            self.last_offset = offset
            self._state_dirty = True

    # -- chats --------------------------------------------------------------
    def _ensure_loaded(self, chat_id: str) -> list[dict[str, Any]]:
        if chat_id not in self._chats:
            self._chats[chat_id] = self.storage.load_chat(chat_id)  # có thể raise
        return self._chats[chat_id]

    def get_history(self, chat_id: str) -> list[dict[str, str]]:
        """Trả về [{"role","content"}] để gửi cho model. Lỗi tải → lịch sử rỗng."""
        try:
            msgs = self._ensure_loaded(chat_id)
        except GithubStorageError as exc:
            log.warning("Không tải được lịch sử chat (%s), trả lời không có trí nhớ", exc)
            return []
        return [{"role": m["role"], "content": m["content"]} for m in msgs]

    def append_exchange(self, chat_id: str, user_text: str, assistant_text: str) -> bool:
        try:
            msgs = self._ensure_loaded(chat_id)
        except GithubStorageError as exc:
            log.warning("Không lưu được lịch sử chat vì chưa tải được bản cũ: %s", exc)
            return False
        ts = _now_iso()
        msgs.append({"role": "user", "content": user_text[: self.MAX_CONTENT_CHARS], "ts": ts})
        msgs.append(
            {"role": "assistant", "content": assistant_text[: self.MAX_CONTENT_CHARS], "ts": ts}
        )
        del msgs[: max(0, len(msgs) - self.max_messages)]
        while msgs and msgs[0]["role"] != "user":  # luôn bắt đầu bằng tin của user
            msgs.pop(0)
        self._dirty_chats.add(chat_id)
        return True

    def reset(self, chat_id: str) -> None:
        self._chats[chat_id] = []
        self._dirty_chats.add(chat_id)

    # -- đồng bộ ------------------------------------------------------------
    @property
    def dirty(self) -> bool:
        return self._state_dirty or bool(self._dirty_chats)

    def flush(self) -> bool:
        """Ghi mọi thay đổi lên GitHub. Trả True nếu không còn gì chưa lưu."""
        ok = True
        if self._state_dirty:
            try:
                self.storage.save_state(
                    {
                        "last_offset": self.last_offset,
                        "processed_ids": list(self._processed),
                        "updated_at": _now_iso(),
                    }
                )
                self._state_dirty = False
            except GithubStorageError as exc:
                log.error("Lưu state thất bại: %s", exc)
                ok = False
        for chat_id in list(self._dirty_chats):
            msgs = self._chats.get(chat_id, [])
            try:
                if msgs:
                    self.storage.save_chat(chat_id, msgs)
                else:
                    self.storage.delete_chat(chat_id)
                self._dirty_chats.discard(chat_id)
            except GithubStorageError as exc:
                log.error("Lưu chat thất bại: %s", exc)
                ok = False
        return ok
