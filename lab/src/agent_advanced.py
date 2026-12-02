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
)
from model_provider import build_chat_model


@dataclass
class AgentContext:
    user_id: str
    memory_path: str


class AdvancedAgent:
    """TODO CP3: implement Agent B / Advanced Agent.

    Required memory layers:
    1. within-session memory
    2. persistent `User.md`
    3. compact memory for long threads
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
        self._thread_keys: dict[str, list[str]] = {}

        # (Tuỳ chọn, bonus) bật live mode khi config cho phép, ví dụ:
        # if not force_offline and self.config.live_mode:
        #     self.langchain_agent = self._maybe_build_langchain_agent()
        self.langchain_agent = None

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Trả `{"response": str, "prompt_tokens": int, "mode": str, "profile_updates": dict}`."""

        if self.langchain_agent is not None:  # bonus live mode (chưa bật)
            raise NotImplementedError("Live mode is optional and not wired yet.")
        return self._reply_offline(user_id, thread_id, message)

    # Thread trong compact memory được gắn với user để hai user dùng cùng tên thread
    # (vd "fresh") không bao giờ dùng chung lịch sử/summary. Counter vẫn tra theo thread_id
    # như interface, nên giữ thêm bảng thread_id -> các khoá nội bộ.
    def _thread_key(self, user_id: str, thread_id: str) -> str:
        key = f"{user_id}{thread_id}"
        self._thread_keys.setdefault(thread_id, [])
        if key not in self._thread_keys[thread_id]:
            self._thread_keys[thread_id].append(key)
        return key

    def token_usage(self, thread_id: str) -> int:
        return self.thread_tokens.get(thread_id, 0)

    def prompt_token_usage(self, thread_id: str) -> int:
        return self.thread_prompt_tokens.get(thread_id, 0)

    def memory_file_size(self, user_id: str) -> int:
        return self.profile_store.file_size(user_id)

    def compaction_count(self, thread_id: str) -> int:
        keys = getattr(self, "_thread_keys", {}).get(thread_id, [])
        return sum(self.compact_memory.compaction_count(key) for key in keys)

    def _reply_offline(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """Đường offline xác định, dùng đủ ba lớp nhớ.

        1. Trích fact ổn định (câu hỏi/nhiễu bị bỏ, correction ghi đè) → cập nhật `User.md`.
        2. Thêm câu user vào compact memory (có thể kích hoạt compact).
        3. Đo prompt = `User.md` + summary + recent messages (câu hiện tại nằm trong recent, đếm 1 lần).
        4. Trả lời từ hồ sơ trên đĩa (không đọc đáp án benchmark).
        5. Thêm câu trả lời vào compact memory và cộng counter.
        """

        key = self._thread_key(user_id, thread_id)
        updates = extract_profile_updates(message)
        self.profile_store.apply_updates(user_id, updates)

        self.compact_memory.append(key, "user", message)
        prompt_tokens = self._estimate_prompt_context_tokens(user_id, key)

        response = self._offline_response(user_id, key, message)
        self.compact_memory.append(key, "assistant", response)

        self.thread_prompt_tokens[thread_id] = self.thread_prompt_tokens.get(thread_id, 0) + prompt_tokens
        self.thread_tokens[thread_id] = (
            self.thread_tokens.get(thread_id, 0) + estimate_tokens(message) + estimate_tokens(response)
        )
        return {"response": response, "prompt_tokens": prompt_tokens, "mode": "offline", "profile_updates": updates}

    def _estimate_prompt_context_tokens(self, user_id: str, thread_id: str) -> int:
        """Context của một lượt: hồ sơ bền vững + summary + các message recent (gồm câu hiện tại)."""

        context = self.compact_memory.context(thread_id)
        total = estimate_tokens(self.profile_store.read_text(user_id))
        total += estimate_tokens(str(context["summary"]))
        total += sum(estimate_tokens(m["content"]) for m in context["messages"])  # type: ignore[union-attr]
        return total

    def _offline_response(self, user_id: str, thread_id: str, message: str) -> str:
        """Trả lời từ `User.md` (nguồn sự thật đã qua correction), chỉ nêu giá trị hiện tại."""

        return compose_offline_response(self.profile_store.facts(user_id), message)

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
