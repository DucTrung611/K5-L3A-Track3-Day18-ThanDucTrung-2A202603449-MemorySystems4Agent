from __future__ import annotations

import json
import sys
import tempfile
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from tabulate import tabulate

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


HEADERS = (
    "Agent",
    "Agent tokens only",
    "Prompt tokens processed",
    "Cross-session recall",
    "Response quality",
    "Memory growth (bytes)",
    "Compactions",
)

# Cụm từ cho thấy agent thừa nhận không biết — bị trừ điểm "confident" trong quality.
_UNCERTAIN_MARKERS = ("chưa có thông tin", "chưa đủ thông tin", "không biết", "không nhớ")


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def load_conversations(path: Path) -> list[dict[str, Any]]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def recall_points(answer: str, expected: list[str]) -> float:
    """1 nếu có đủ mọi chuỗi kỳ vọng, 0.5 nếu có một phần, 0 nếu không có hoặc expected rỗng."""

    if not expected:
        return 0.0
    normalized = _norm(answer)
    hits = sum(1 for item in expected if _norm(item) in normalized)
    if hits == len(expected):
        return 1.0
    return 0.5 if hits else 0.0


def heuristic_quality(answer: str, expected: list[str]) -> float:
    """Quality offline trong [0, 5] — heuristic chuỗi, KHÔNG phải đánh giá ngữ nghĩa của model.

    quality = 3 * coverage + 1 * concise + 1 * confident
    - coverage  = (số chuỗi kỳ vọng xuất hiện) / len(expected); expected rỗng -> 0
    - concise   = 1 nếu 10 <= len(answer) <= 400 ký tự (đúng style "ngắn gọn"), ngược lại 0
    - confident = 1 nếu không chứa cụm thừa nhận không biết, ngược lại 0
    Câu trả lời rỗng -> 0.
    """

    text = (answer or "").strip()
    if not text:
        return 0.0
    normalized = _norm(text)
    coverage = (sum(1 for item in expected if _norm(item) in normalized) / len(expected)) if expected else 0.0
    concise = 1.0 if 10 <= len(text) <= 400 else 0.0
    confident = 0.0 if any(marker in normalized for marker in _UNCERTAIN_MARKERS) else 1.0
    return round(max(0.0, min(5.0, 3 * coverage + concise + confident)), 2)


def run_agent_benchmark(agent_name: str, agent, conversations: list[dict[str, Any]], config) -> BenchmarkRow:
    """Chạy một agent trên một suite theo giao thức thống nhất (docs/contracts.md).

    - Conversation theo đúng thứ tự file; các turn đi vào một training thread riêng.
    - Ngay sau mỗi conversation, mỗi câu recall dùng một thread mới chưa có message nào.
    - Chỉ `question` được đưa vào agent; `expected_contains` chỉ dùng để chấm.
    - Token/prompt/compaction cộng trên MỌI thread đã dùng (training + recall).
    - Memory growth = tổng (kích thước hồ sơ sau - trước) của mọi user trong suite.
    """

    users = list(dict.fromkeys(conv["user_id"] for conv in conversations))
    before = {user: agent.memory_file_size(user) for user in users}
    threads: list[str] = []
    recalls: list[float] = []
    qualities: list[float] = []

    for conv in conversations:
        user_id = conv["user_id"]
        train_thread = f"{conv['id']}::train"
        threads.append(train_thread)
        for turn in conv["turns"]:
            agent.reply(user_id, train_thread, turn)
        for index, item in enumerate(conv.get("recall_questions", [])):
            recall_thread = f"{conv['id']}::recall::{index}"
            threads.append(recall_thread)
            answer = agent.reply(user_id, recall_thread, item["question"])["response"]
            recalls.append(recall_points(answer, item["expected_contains"]))
            qualities.append(heuristic_quality(answer, item["expected_contains"]))

    return BenchmarkRow(
        agent_name=agent_name,
        agent_tokens_only=sum(agent.token_usage(thread) for thread in threads),
        prompt_tokens_processed=sum(agent.prompt_token_usage(thread) for thread in threads),
        recall_score=round(sum(recalls) / len(recalls), 4) if recalls else 0.0,
        response_quality=round(sum(qualities) / len(qualities), 4) if qualities else 0.0,
        memory_growth_bytes=sum(agent.memory_file_size(user) - before[user] for user in users),
        compactions=sum(agent.compaction_count(thread) for thread in threads),
    )


def format_rows(rows: list[BenchmarkRow]) -> str:
    table = [
        (
            row.agent_name,
            row.agent_tokens_only,
            row.prompt_tokens_processed,
            float(row.recall_score),
            float(row.response_quality),
            row.memory_growth_bytes,
            row.compactions,
        )
        for row in rows
    ]
    return tabulate(table, headers=HEADERS, tablefmt="github", floatfmt=("", "", "", ".3f", ".2f", "", ""))


SUITES = (
    ("Standard", "conversations.json"),
    ("Long-Context Stress", "advanced_long_context.json"),
)


def run_suite(conversations: list[dict[str, Any]], config) -> list[BenchmarkRow]:
    rows = []
    for name, agent_cls in (("Baseline", BaselineAgent), ("Advanced", AdvancedAgent)):
        # State tạm mới cho từng suite x agent; tự xoá khi xong nên mỗi lần chạy đều bắt đầu sạch.
        with tempfile.TemporaryDirectory(prefix="day18-bench-") as tmp:
            suite_config = replace(config, state_dir=Path(tmp))
            agent = agent_cls(suite_config, force_offline=True)
            rows.append(run_agent_benchmark(name, agent, conversations, suite_config))
    return rows


def main() -> None:
    """Chạy hai suite Standard và Long-Context Stress, in hai bảng Baseline/Advanced với 6 chỉ số."""

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    config = load_config(Path(__file__).resolve().parents[2])
    print("# Day18 Track3 benchmark (offline, deterministic)")
    print(
        f"compact_threshold_tokens={config.compact_threshold_tokens}, "
        f"compact_keep_messages={config.compact_keep_messages}, estimator=ceil(len(text.strip())/4)"
    )
    for title, filename in SUITES:
        conversations = load_conversations(config.data_dir / filename)
        turns = sum(len(conv["turns"]) for conv in conversations)
        questions = sum(len(conv["recall_questions"]) for conv in conversations)
        print()
        print(f"## {title}: {len(conversations)} conversations, {turns} turns, {questions} recall questions")
        print()
        print(format_rows(run_suite(conversations, config)))


if __name__ == "__main__":
    main()
