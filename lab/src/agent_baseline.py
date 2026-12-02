from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from config import LabConfig, load_config
from memory_store import compose_offline_response, estimate_tokens, extract_profile_updates, merge_profile
from model_provider import build_chat_model, input_tokens_from_usage, message_text

LIVE_SYSTEM_PROMPT = (
    "Bạn là trợ lý chỉ nhớ những gì có trong cuộc hội thoại hiện tại. "
    "Không bịa thông tin về người dùng nếu cuộc hội thoại này chưa nhắc tới. Trả lời ngắn gọn bằng tiếng Việt."
)


@dataclass
class SessionState:
    messages: list[dict[str, str]] = field(default_factory=list)
    token_usage: int = 0
    prompt_tokens_processed: int = 0


class BaselineAgent:
    """Agent A — đối chứng chỉ có within-session memory.

    - Lịch sử được giữ nguyên văn theo `thread_id` trên RAM; không có `User.md`, không compact.
    - Thread mới (kể cả cùng user) bắt đầu trống nên quên mọi fact cũ.
    - Mỗi lượt prompt = toàn bộ lịch sử thread + message hiện tại, nên tổng prompt tăng ~bậc hai.
    """

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.sessions: dict[str, SessionState] = {}
        self.live_usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "fallbacks": 0}

        # Bonus B3: live mode chỉ bật khi config cho phép và không ép offline.
        self.langchain_agent = None
        if not force_offline and self.config.live_mode:
            self.langchain_agent = self._maybe_build_langchain_agent()

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Trả `{"response": str, "prompt_tokens": int, "mode": ...}`.

        `user_id` cố ý không được dùng để tra cứu: Baseline không mang fact qua thread.
        """

        if self.langchain_agent is not None:
            return self._reply_live(thread_id, message)
        return self._reply_offline(thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        session = self.sessions.get(thread_id)
        return session.token_usage if session else 0

    def prompt_token_usage(self, thread_id: str) -> int:
        session = self.sessions.get(thread_id)
        return session.prompt_tokens_processed if session else 0

    def compaction_count(self, thread_id: str) -> int:
        # Baseline has no compact memory.
        return 0

    def memory_file_size(self, user_id: str) -> int:
        # Baseline has no persistent memory file, so memory growth is always 0.
        return 0

    def _thread_facts(self, session: SessionState) -> dict[str, str]:
        """"Nhớ" chỉ bằng cách đọc lại lịch sử của chính thread này (cùng ngưỡng confidence với Advanced)."""

        facts: dict[str, str] = {}
        for item in session.messages:
            if item["role"] == "user":
                facts = merge_profile(facts, extract_profile_updates(item["content"], self.config.confidence_threshold))
        return facts

    def _finish(self, session: SessionState, message: str, response: str, prompt_tokens: int) -> None:
        session.messages.append({"role": "assistant", "content": response})
        session.token_usage += estimate_tokens(message) + estimate_tokens(response)
        session.prompt_tokens_processed += prompt_tokens

    def _reply_offline(self, thread_id: str, message: str) -> dict[str, Any]:
        session = self.sessions.setdefault(thread_id, SessionState())
        session.messages.append({"role": "user", "content": message})

        # Prompt của lượt này: toàn bộ lịch sử thread, message hiện tại tính đúng một lần.
        prompt_tokens = sum(estimate_tokens(item["content"]) for item in session.messages)
        updated = extract_profile_updates(message, self.config.confidence_threshold).keys()
        response = compose_offline_response(self._thread_facts(session), message, updated)

        self._finish(session, message, response, prompt_tokens)
        return {"response": response, "prompt_tokens": prompt_tokens, "mode": "offline"}

    def _reply_live(self, thread_id: str, message: str) -> dict[str, Any]:
        """Bonus B3: gửi system prompt + TOÀN BỘ lịch sử thread (không có User.md, không compact)."""

        session = self.sessions.setdefault(thread_id, SessionState())
        session.messages.append({"role": "user", "content": message})
        roles = {"user": "human", "assistant": "ai"}
        messages = [("system", LIVE_SYSTEM_PROMPT)] + [(roles[m["role"]], m["content"]) for m in session.messages]
        prompt_tokens = sum(estimate_tokens(content) for _, content in messages)
        result: dict[str, Any] = {"prompt_tokens": prompt_tokens}
        response = ""
        try:
            ai_message = self.langchain_agent.invoke(messages)
            response = message_text(ai_message).strip()
            provider_input = input_tokens_from_usage([ai_message])
            usage = getattr(ai_message, "usage_metadata", None) or {}
            self.live_usage["calls"] += 1
            self.live_usage["input_tokens"] += provider_input or 0
            self.live_usage["output_tokens"] += int(usage.get("output_tokens", 0) or 0)
            result.update(mode="live", provider_input_tokens=provider_input)
        except Exception as exc:  # không làm hỏng lượt; che secret trong thông báo lỗi
            self.live_usage["fallbacks"] += 1
            error = f"{type(exc).__name__}: {exc}"
            key = self.config.model.api_key
            result.update(mode="offline-fallback", error=error.replace(key, "***") if key else error)
        if not response:
            response = compose_offline_response(self._thread_facts(session), message)
        self._finish(session, message, response, prompt_tokens)
        result["response"] = response
        return result

    def _maybe_build_langchain_agent(self):
        """Live mode (bonus B3): chat model của provider trong config; lịch sử thread do agent tự giữ."""

        try:
            return build_chat_model(self.config.model)
        except ImportError as exc:
            raise RuntimeError(
                "Live mode cần SDK provider: python -m pip install -r lab/config/requirements-live.txt "
                "(trong môi trường riêng)."
            ) from exc
