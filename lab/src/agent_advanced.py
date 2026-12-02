from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from config import LabConfig, load_config
from memory_store import (
    CompactMemoryManager,
    UserProfileStore,
    compose_offline_response,
    estimate_tokens,
    extract_profile_updates,
    merge_profile,
    summary_facts,
)
from model_provider import build_chat_model


@dataclass
class AgentContext:
    user_id: str
    memory_path: str


class AdvancedAgent:
    """Agent B — ba lớp memory.

    1. Within-session: recent messages của thread trong `CompactMemoryManager`.
    2. Persistent: `state_dir/profiles/<user>/User.md` qua `UserProfileStore` (đọc lại từ đĩa mỗi lượt).
    3. Compact: khi thread vượt ngưỡng, phần cũ được nén thành summary có giới hạn kích thước.
    """

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.profile_store = UserProfileStore(self.config.state_dir / "profiles")
        self.compact_memory = CompactMemoryManager(
            threshold_tokens=self.config.compact_threshold_tokens,
            keep_messages=self.config.compact_keep_messages,
        )
        self.thread_tokens: dict[str, int] = {}
        self.thread_prompt_tokens: dict[str, int] = {}

        # (Tuỳ chọn, bonus) bật live mode khi config cho phép, ví dụ:
        # if not force_offline and self.config.live_mode:
        #     self.langchain_agent = self._maybe_build_langchain_agent()
        self.langchain_agent = None

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Trả `{"response": str, "prompt_tokens": int, "mode": "offline", "profile_updates": dict}`."""

        # Live mode là bonus và chưa triển khai; core luôn đi đường offline xác định.
        return self._reply_offline(user_id, thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        return self.thread_tokens.get(thread_id, 0)

    def prompt_token_usage(self, thread_id: str) -> int:
        return self.thread_prompt_tokens.get(thread_id, 0)

    def memory_file_size(self, user_id: str) -> int:
        return self.profile_store.file_size(user_id)

    def compaction_count(self, thread_id: str) -> int:
        return self.compact_memory.compaction_count(thread_id)

    def _reply_offline(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        # 1-2. Trích fact ổn định và ghi vào User.md (correction = ghi đè field đơn trị).
        updates = extract_profile_updates(message)
        self.profile_store.upsert_facts(user_id, updates)
        # 3. Đưa message vào short-term/compact memory của thread.
        self.compact_memory.append(thread_id, "user", message)
        # 4. Prompt của lượt = User.md + summary + recent (đã gồm message hiện tại, đếm một lần).
        prompt_tokens = self._estimate_prompt_context_tokens(user_id, thread_id)
        # 5. Sinh câu trả lời từ hồ sơ bền vững.
        response = self._offline_response(user_id, thread_id, message, updates.keys())
        # 6. Lưu câu trả lời và cộng counter.
        self.compact_memory.append(thread_id, "assistant", response)
        self.thread_tokens[thread_id] = self.token_usage(thread_id) + estimate_tokens(message) + estimate_tokens(response)
        self.thread_prompt_tokens[thread_id] = self.prompt_token_usage(thread_id) + prompt_tokens
        return {"response": response, "prompt_tokens": prompt_tokens, "mode": "offline", "profile_updates": updates}

    def _estimate_prompt_context_tokens(self, user_id: str, thread_id: str) -> int:
        context = self.compact_memory.context(thread_id)
        profile_tokens = estimate_tokens(self.profile_store.read_text(user_id))
        summary_tokens = estimate_tokens(context["summary"])
        recent_tokens = sum(estimate_tokens(item["content"]) for item in context["messages"])
        return profile_tokens + summary_tokens + recent_tokens

    def _offline_response(self, user_id: str, thread_id: str, message: str, updated=()) -> str:
        # Hồ sơ trên đĩa là nguồn chính; fact trong summary của thread chỉ bù field hồ sơ chưa có.
        thread_facts = summary_facts(self.compact_memory.context(thread_id)["summary"])
        facts = merge_profile(thread_facts, self.profile_store.facts(user_id))
        return compose_offline_response(facts, message, updated)

    def _maybe_build_langchain_agent(self):
        """TUỲ CHỌN (bonus live mode) — bỏ qua được nếu chỉ làm offline.

        Wire a live agent with tools and compact middleware.

        High-level design:
        - `build_chat_model(self.config.model)` for the selected provider
        - `InMemorySaver` for short-term thread state
        - tool to read `User.md`
        - tool to write/edit `User.md`
        - dynamic prompt that injects profile memory
        - summarization middleware for long threads
        """

        raise NotImplementedError
