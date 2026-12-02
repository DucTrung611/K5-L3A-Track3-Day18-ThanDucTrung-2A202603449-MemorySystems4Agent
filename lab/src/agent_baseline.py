from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from config import LabConfig, load_config
from memory_store import compose_offline_response, estimate_tokens, extract_profile_updates, merge_profile
from model_provider import build_chat_model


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

        # (Tuỳ chọn, bonus) bật live mode khi config cho phép, ví dụ:
        # if not force_offline and self.config.live_mode:
        #     self.langchain_agent = self._maybe_build_langchain_agent()
        self.langchain_agent = None

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Trả `{"response": str, "prompt_tokens": int, "mode": "offline"}`.

        `user_id` cố ý không được dùng để tra cứu: Baseline không mang fact qua thread.
        """

        # Live mode là bonus và chưa triển khai; core luôn đi đường offline xác định.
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

    def _reply_offline(self, thread_id: str, message: str) -> dict[str, Any]:
        session = self.sessions.setdefault(thread_id, SessionState())
        session.messages.append({"role": "user", "content": message})

        # Prompt của lượt này: toàn bộ lịch sử thread, message hiện tại tính đúng một lần.
        prompt_tokens = sum(estimate_tokens(item["content"]) for item in session.messages)

        # "Nhớ" chỉ bằng cách đọc lại lịch sử của chính thread này.
        facts: dict[str, str] = {}
        for item in session.messages:
            if item["role"] == "user":
                facts = merge_profile(facts, extract_profile_updates(item["content"]))
        updated = extract_profile_updates(message).keys()
        response = compose_offline_response(facts, message, updated)

        session.messages.append({"role": "assistant", "content": response})
        session.token_usage += estimate_tokens(message) + estimate_tokens(response)
        session.prompt_tokens_processed += prompt_tokens
        return {"response": response, "prompt_tokens": prompt_tokens, "mode": "offline"}

    def _maybe_build_langchain_agent(self):
        """TUỲ CHỌN (bonus live mode) — bỏ qua được nếu chỉ làm offline.

        Optionally wire `create_agent` + `InMemorySaver` here.

        Use `build_chat_model(self.config.model)` so the baseline can run with any supported provider.
        """

        raise NotImplementedError
