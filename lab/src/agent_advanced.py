from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from config import LabConfig, load_config
from memory_store import (
    CompactMemoryManager,
    DecayPolicy,
    UserProfileStore,
    compose_offline_response,
    estimate_tokens,
    extract_profile_updates,
    rejected_candidates,
)
from model_provider import build_chat_model, input_tokens_from_usage, message_text

LIVE_SYSTEM_PROMPT = (
    "Bạn là trợ lý có memory dài hạn. Dưới đây là hồ sơ người dùng (User.md) và tóm tắt phần hội thoại cũ. "
    "Khi được hỏi về người dùng, chỉ dùng giá trị HIỆN TẠI trong hồ sơ, không nhắc lại giá trị cũ đã bị đính chính, "
    "không bịa thông tin không có trong hồ sơ. Trả lời ngắn gọn bằng tiếng Việt, theo style trong hồ sơ nếu có."
)


@dataclass
class AgentContext:
    user_id: str
    memory_path: str


def redact(text: str, secrets: list[str | None]) -> str:
    """Thay mọi secret (API key) bằng *** trước khi đưa vào response/log."""

    for secret in secrets:
        if secret and len(secret) >= 4:
            text = text.replace(secret, "***")
    return text


class AdvancedAgent:
    """Agent B — ba lớp memory.

    1. Within-session: recent messages của thread trong `CompactMemoryManager`.
    2. Persistent: `state_dir/profiles/<user>/User.md` qua `UserProfileStore` (đọc lại từ đĩa mỗi lượt).
    3. Compact: khi thread vượt ngưỡng, phần cũ được nén thành summary có giới hạn kích thước.

    Bonus:
    - B1: chỉ ghi fact có confidence >= `config.confidence_threshold`.
    - B2: `decay_policy` (tắt mặc định, bật qua `PROFILE_DECAY_HALF_LIFE_DAYS`) quên fact lâu không nhắc.
    - B3: live mode qua `build_chat_model(config.model)` khi `config.live_mode` và không `force_offline`.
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
        # B2: tắt mặc định; test/benchmark có thể gán policy và clock xác định.
        self.decay_policy: DecayPolicy | None = DecayPolicy.from_env()
        self.clock = time.time
        # B3: số liệu provider báo về (chỉ có ở live mode).
        self.live_usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "fallbacks": 0}

        self.langchain_agent = None
        if not force_offline and self.config.live_mode:
            self.langchain_agent = self._maybe_build_langchain_agent()

    # -- public interface ----------------------------------------------------

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Trả `{"response": str, "prompt_tokens": int, "mode": "offline"|"live"|"offline-fallback", ...}`."""

        if self.langchain_agent is not None:
            return self._reply_live(user_id, thread_id, message)
        return self._reply_offline(user_id, thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        return self.thread_tokens.get(thread_id, 0)

    def prompt_token_usage(self, thread_id: str) -> int:
        return self.thread_prompt_tokens.get(thread_id, 0)

    def memory_file_size(self, user_id: str) -> int:
        size = self.profile_store.file_size(user_id)
        if self.decay_policy is not None:
            # Metadata của decay cũng là chi phí lưu trữ thật nên được tính vào memory growth.
            meta = self.profile_store.meta_path_for(user_id)
            size += meta.stat().st_size if meta.is_file() else 0
        return size

    def compaction_count(self, thread_id: str) -> int:
        return self.compact_memory.compaction_count(thread_id)

    # -- shared memory steps -------------------------------------------------

    def _remember(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Bước 1–3 dùng chung cho offline và live: trích fact → ghi User.md → decay → append user."""

        threshold = self.config.confidence_threshold
        updates = extract_profile_updates(message, threshold)
        rejected = rejected_candidates(message, threshold)
        self.profile_store.upsert_facts(user_id, updates)
        forgotten: list[str] = []
        if self.decay_policy is not None:
            now = self.clock()
            self.profile_store.touch_facts(user_id, updates.keys(), now)
            forgotten = self.profile_store.apply_decay(user_id, self.decay_policy, now)
        self.compact_memory.append(thread_id, "user", message)
        return {"profile_updates": updates, "rejected_low_confidence": rejected, "forgotten": forgotten}

    def _record(self, thread_id: str, message: str, response: str, prompt_tokens: int) -> None:
        self.compact_memory.append(thread_id, "assistant", response)
        self.thread_tokens[thread_id] = self.token_usage(thread_id) + estimate_tokens(message) + estimate_tokens(response)
        self.thread_prompt_tokens[thread_id] = self.prompt_token_usage(thread_id) + prompt_tokens

    # -- offline -------------------------------------------------------------

    def _reply_offline(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        # 1-3. Trích fact (lọc confidence), ghi User.md, decay, append user vào compact memory.
        memory = self._remember(user_id, thread_id, message)
        # 4. Prompt của lượt = User.md + summary + recent (đã gồm message hiện tại, đếm một lần).
        prompt_tokens = self._estimate_prompt_context_tokens(user_id, thread_id)
        # 5. Sinh câu trả lời từ hồ sơ bền vững.
        response = self._offline_response(user_id, thread_id, message, memory["profile_updates"].keys())
        # 6. Lưu câu trả lời và cộng counter.
        self._record(thread_id, message, response, prompt_tokens)
        return {"response": response, "prompt_tokens": prompt_tokens, "mode": "offline", **memory}

    def _estimate_prompt_context_tokens(self, user_id: str, thread_id: str) -> int:
        context = self.compact_memory.context(thread_id)
        profile_tokens = estimate_tokens(self.profile_store.read_text(user_id))
        summary_tokens = estimate_tokens(context["summary"])
        recent_tokens = sum(estimate_tokens(item["content"]) for item in context["messages"])
        return profile_tokens + summary_tokens + recent_tokens

    def _offline_response(self, user_id: str, thread_id: str, message: str, updated=()) -> str:
        # User.md trên đĩa là nguồn sự thật duy nhất cho fact về người dùng.
        return compose_offline_response(self.profile_store.facts(user_id), message, updated)

    # -- live (bonus B3) -----------------------------------------------------

    def _live_messages(self, user_id: str, thread_id: str) -> list[tuple[str, str]]:
        """Dynamic prompt: system = chỉ dẫn + User.md + summary; sau đó là recent messages của thread."""

        context = self.compact_memory.context(thread_id)
        profile = self.profile_store.read_text(user_id).strip() or "(chưa có)"
        summary = context["summary"].strip() or "(chưa có)"
        system = f"{LIVE_SYSTEM_PROMPT}\n\n## User.md\n{profile}\n\n## Tóm tắt hội thoại cũ\n{summary}"
        roles = {"user": "human", "assistant": "ai"}
        return [("system", system)] + [(roles.get(m["role"], "human"), m["content"]) for m in context["messages"]]

    def _reply_live(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        memory = self._remember(user_id, thread_id, message)
        messages = self._live_messages(user_id, thread_id)
        # Cùng estimator với offline để so sánh công bằng; system prompt được tính (contract: "system nếu có").
        prompt_tokens = sum(estimate_tokens(content) for _, content in messages)
        result: dict[str, Any] = {"prompt_tokens": prompt_tokens, **memory}
        try:
            ai_message = self.langchain_agent.invoke(messages)
            response = message_text(ai_message).strip()
            provider_input = input_tokens_from_usage([ai_message])
            usage = getattr(ai_message, "usage_metadata", None) or {}
            self.live_usage["calls"] += 1
            self.live_usage["input_tokens"] += provider_input or 0
            self.live_usage["output_tokens"] += int(usage.get("output_tokens", 0) or 0)
            result.update(mode="live", provider_input_tokens=provider_input)
        except Exception as exc:  # mạng/quota/key lỗi: không làm hỏng lượt, rơi về offline và ghi lỗi đã che secret
            response = ""
            self.live_usage["fallbacks"] += 1
            result.update(mode="offline-fallback", error=redact(f"{type(exc).__name__}: {exc}", [self.config.model.api_key]))
        if not response:
            response = self._offline_response(user_id, thread_id, message, memory["profile_updates"].keys())
        self._record(thread_id, message, response, prompt_tokens)
        result["response"] = response
        return result

    def _maybe_build_langchain_agent(self):
        """Live mode (bonus B3): chat model của provider trong config.

        Memory không giao cho framework: short-term/compact do `CompactMemoryManager` giữ theo thread,
        `User.md` do `UserProfileStore` giữ, và cả hai được inject vào system prompt mỗi lượt
        (dynamic prompt). Nhờ vậy offline và live dùng đúng cùng ba lớp memory và cùng cách đếm token.
        """

        try:
            return build_chat_model(self.config.model)
        except ImportError as exc:
            raise RuntimeError(
                "Live mode cần SDK provider: python -m pip install -r lab/config/requirements-live.txt "
                "(trong môi trường riêng)."
            ) from exc
