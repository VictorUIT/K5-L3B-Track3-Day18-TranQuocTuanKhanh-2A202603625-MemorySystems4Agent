from __future__ import annotations

import json
import tempfile
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config


@dataclass
class BenchmarkRow:
    agent_name: str
    agent_tokens_only: int
    prompt_tokens_processed: int
    recall_score: float
    response_quality: float
    memory_growth_bytes: int
    compactions: int


def load_conversations(path: Path) -> list[dict[str, Any]]:
    """Đọc dataset JSON (list conversation có `id`, `user_id`, `turns`, `recall_questions`)."""

    with Path(path).open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a list of conversations")
    return data


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def recall_points(answer: str, expected: list[str]) -> float:
    """1 nếu có đủ mọi chuỗi kỳ vọng, 0.5 nếu có một phần, 0 nếu không có (hoặc expected rỗng).

    So khớp sau khi chuẩn hoá Unicode NFC + casefold.
    """

    if not expected:
        return 0
    answer_n = _norm(answer)
    hits = sum(1 for item in expected if _norm(item) in answer_n)
    if hits == len(expected):
        return 1
    return 0.5 if hits else 0


_MISSING_MARKERS = ("chưa có thông tin", "không biết", "không nhớ", "chưa rõ")


def heuristic_quality(answer: str, expected: list[str]) -> float:
    """Điểm chất lượng heuristic 0–5 cho chế độ offline (KHÔNG phải đánh giá ngữ nghĩa).

    quality = 3 × recall_points            (đúng nội dung được hỏi: 0 / 1.5 / 3)
            + 1 nếu câu trả lời gọn         (1–60 từ; dataset yêu cầu style ngắn gọn)
            + 1 nếu không thừa nhận thiếu   (không chứa "chưa có thông tin", "không biết"...)
    Câu trả lời rỗng = 0. Giới hạn: không phát hiện được fact cũ sai lẫn trong câu trả lời,
    không đánh giá độ tự nhiên hay việc tuân thủ style (bullet, ví dụ).
    """

    words = (answer or "").split()
    if not words:
        return 0.0
    score = 3 * recall_points(answer, expected)
    if len(words) <= 60:
        score += 1
    if not any(marker in _norm(answer) for marker in _MISSING_MARKERS):
        score += 1
    return float(max(0.0, min(5.0, score)))


def run_agent_benchmark(agent_name: str, agent, conversations: list[dict[str, Any]], config) -> BenchmarkRow:
    """Chạy một agent qua toàn bộ suite theo giao thức thống nhất.

    - Mỗi conversation: nạp `turns` vào training thread riêng, rồi hỏi từng câu recall
      ngay sau đó, mỗi câu một thread mới chưa có message.
    - `expected_contains` chỉ dùng cho hàm chấm, không bao giờ truyền vào agent.
    - Token/prompt/compaction cộng trên toàn bộ training + recall threads.
    - Memory growth = tổng kích thước hồ sơ các user của suite (sau − trước).
    """

    users = list(dict.fromkeys(str(c["user_id"]) for c in conversations))
    size_before = {user: agent.memory_file_size(user) for user in users}
    threads: list[str] = []
    recall_scores: list[float] = []
    quality_scores: list[float] = []

    for index, conversation in enumerate(conversations):
        user_id = str(conversation["user_id"])
        conv_id = str(conversation.get("id", index))
        train_thread = f"{agent_name}:{index:03d}:{conv_id}:train"
        threads.append(train_thread)
        for turn in conversation.get("turns", []):
            agent.reply(user_id, train_thread, turn)

        for q_index, item in enumerate(conversation.get("recall_questions", [])):
            recall_thread = f"{agent_name}:{index:03d}:{conv_id}:recall:{q_index:02d}"
            threads.append(recall_thread)
            result = agent.reply(user_id, recall_thread, str(item["question"]))
            answer = str(result.get("response", "")) if isinstance(result, dict) else ""
            expected = list(item.get("expected_contains", []))
            recall_scores.append(recall_points(answer, expected))
            quality_scores.append(heuristic_quality(answer, expected))

    growth = sum(agent.memory_file_size(user) - size_before[user] for user in users)
    return BenchmarkRow(
        agent_name=agent_name,
        agent_tokens_only=sum(agent.token_usage(t) for t in threads),
        prompt_tokens_processed=sum(agent.prompt_token_usage(t) for t in threads),
        recall_score=round(sum(recall_scores) / len(recall_scores), 4) if recall_scores else 0.0,
        response_quality=round(sum(quality_scores) / len(quality_scores), 4) if quality_scores else 0.0,
        memory_growth_bytes=growth,
        compactions=sum(agent.compaction_count(t) for t in threads),
    )


COLUMNS = (
    "Agent",
    "Agent tokens only",
    "Prompt tokens processed",
    "Cross-session recall",
    "Response quality",
    "Memory growth (bytes)",
    "Compactions",
)


def format_rows(rows: list[BenchmarkRow]) -> str:
    """Bảng markdown với đủ 6 chỉ số."""

    lines = ["| " + " | ".join(COLUMNS) + " |", "|" + "|".join("---" for _ in COLUMNS) + "|"]
    for row in rows:
        cells = (
            row.agent_name,
            str(row.agent_tokens_only),
            str(row.prompt_tokens_processed),
            f"{row.recall_score:.3f}",
            f"{row.response_quality:.2f}",
            str(row.memory_growth_bytes),
            str(row.compactions),
        )
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def run_suite(title: str, conversations: list[dict[str, Any]], config) -> list[BenchmarkRow]:
    """Chạy Baseline và Advanced trên cùng conversations, mỗi agent một state tạm sạch."""

    rows = []
    for name, cls in (("Baseline", BaselineAgent), ("Advanced", AdvancedAgent)):
        with tempfile.TemporaryDirectory(prefix=f"day18-{title.lower()}-{name.lower()}-") as tmp:
            suite_config = replace(config, state_dir=Path(tmp))
            agent = cls(suite_config, force_offline=True)
            rows.append(run_agent_benchmark(name, agent, conversations, suite_config))
    return rows


def main() -> None:
    """Chạy hai suite Standard và Long-Context Stress, in hai bảng so sánh."""

    config = load_config(Path(__file__).resolve().parents[2])
    data_dir = config.data_dir
    suites = (
        ("Standard", data_dir / "conversations.json"),
        ("Long-Context Stress", data_dir / "advanced_long_context.json"),
    )
    print("# Day18 Track3 benchmark (offline, deterministic)")
    print(
        f"compact_threshold_tokens={config.compact_threshold_tokens}, "
        f"compact_keep_messages={config.compact_keep_messages}"
    )
    for title, path in suites:
        conversations = load_conversations(path)
        turns = sum(len(c.get("turns", [])) for c in conversations)
        recalls = sum(len(c.get("recall_questions", [])) for c in conversations)
        print(f"\n## {title} — {len(conversations)} conversation(s), {turns} turns, {recalls} recall questions\n")
        print(format_rows(run_suite(title, conversations, config)))


if __name__ == "__main__":
    main()
