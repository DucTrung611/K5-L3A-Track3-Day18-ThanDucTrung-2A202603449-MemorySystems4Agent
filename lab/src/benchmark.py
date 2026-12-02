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
from memory_store import DecayPolicy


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


# ---------------------------------------------------------------------------
# Bonus demos: B1 confidence threshold, B2 memory decay (offline, xác định)
# ---------------------------------------------------------------------------

B1_TEACH = (
    "Mình tên là Hoàng Mai. Mình sống ở Cần Thơ và làm data engineer.",
    "Có lẽ tháng sau mình sẽ chuyển về Đà Lạt.",
    "Mình đang tính chuyển sang làm product manager.",
    "Hình như mình thích uống trà đào.",
)
B1_QUESTION = "Hiện tại mình ở đâu, làm nghề gì và thích uống gì?"
B1_CONFIRM = "Giờ mình đã chuyển về Đà Lạt rồi."


def _b1_run(config, threshold: float) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="day18-b1-") as tmp:
        agent = AdvancedAgent(replace(config, state_dir=Path(tmp), confidence_threshold=threshold), force_offline=True)
        rejected = []
        for message in B1_TEACH:
            rejected += agent.reply("hoang_mai", "learn", message)["rejected_low_confidence"]
        before = agent.reply("hoang_mai", "ask-1", B1_QUESTION)["response"]
        agent.reply("hoang_mai", "learn", B1_CONFIRM)
        after = agent.reply("hoang_mai", "ask-2", B1_QUESTION)["response"]
    return {"rejected": rejected, "answer": before, "after_confirm": after}


DAY = 86400.0


def _b2_run(config, policy, reinforce_location: bool) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="day18-b2-") as tmp:
        agent = AdvancedAgent(replace(config, state_dir=Path(tmp)), force_offline=True)
        agent.decay_policy = policy
        now = {"t": 0.0}
        agent.clock = lambda: now["t"]
        agent.reply("hoang_mai", "day0", "Mình tên là Hoàng Mai. Mình sống ở Cần Thơ. Mình nuôi một bé mèo tên Mướp.")
        for _ in range(3):  # nghề được nhắc 3 lần -> nửa chu kỳ dài gấp 3
            agent.reply("hoang_mai", "day0", "Mình làm data engineer.")
        if reinforce_location:
            now["t"] = 10 * DAY
            agent.reply("hoang_mai", "day10", "Mình vẫn sống ở Cần Thơ.")
        now["t"] = 20 * DAY
        result = agent.reply("hoang_mai", "day20", "Tên mình, nơi ở, nghề nghiệp và thú cưng của mình là gì?")
        return {"forgotten": result.get("forgotten", []), "answer": result["response"]}


def bonus_demo(config) -> None:
    print("# Bonus demo (offline, deterministic)")
    print()
    print("## B1 — confidence threshold (out-of-dataset scenario)")
    print("Teach:", " | ".join(B1_TEACH))
    print(f"Ask (new thread): {B1_QUESTION}")
    rows = []
    for threshold in (0.0, config.confidence_threshold):
        run = _b1_run(config, threshold)
        rejected = ", ".join(f"{k}={v} ({c})" for k, v, c in run["rejected"]) or "-"
        rows.append((threshold, run["answer"], rejected, run["after_confirm"]))
    print(tabulate(rows, headers=("Threshold", "Answer", "Rejected (conf < threshold)", f"Answer after '{B1_CONFIRM}'"), tablefmt="github"))
    print()
    print("B1 on the fixed datasets (Advanced only) — recall must not regress:")
    rows = []
    for title, filename in SUITES:
        conversations = load_conversations(config.data_dir / filename)
        for threshold in (0.0, config.confidence_threshold):
            with tempfile.TemporaryDirectory(prefix="day18-b1-suite-") as tmp:
                cfg = replace(config, state_dir=Path(tmp), confidence_threshold=threshold)
                row = run_agent_benchmark("Advanced", AdvancedAgent(cfg, force_offline=True), conversations, cfg)
            rows.append((title, threshold, f"{row.recall_score:.3f}", row.memory_growth_bytes, row.prompt_tokens_processed))
    print(tabulate(rows, headers=("Suite", "Threshold", "Recall", "Memory growth (bytes)", "Prompt tokens"), tablefmt="github"))
    print()
    policy = DecayPolicy(half_life_seconds=7 * DAY)
    print("## B2 — memory decay (fake clock, half-life 7 days, min_strength 0.25, name protected)")
    print("Day 0: name + location Cần Thơ + pet (1 mention each), profession x3. Ask on day 20 in a new thread.")
    rows = []
    for label, pol, reinforce in (
        ("No decay", None, False),
        ("Decay", policy, False),
        ("Decay + location re-mentioned day 10", policy, True),
    ):
        run = _b2_run(config, pol, reinforce)
        rows.append((label, ", ".join(run["forgotten"]) or "-", run["answer"]))
    print(tabulate(rows, headers=("Scenario", "Forgotten on day 20", "Answer"), tablefmt="github"))


# ---------------------------------------------------------------------------
# Bonus B3: live vs offline
# ---------------------------------------------------------------------------


class _ErrorTap:
    """Bọc agent để thu lỗi live (đã che secret) mà không đổi `run_agent_benchmark`."""

    def __init__(self, agent) -> None:
        self.agent = agent
        self.errors: list[str] = []

    def reply(self, user_id, thread_id, message):
        result = self.agent.reply(user_id, thread_id, message)
        if result.get("error"):
            self.errors.append(result["error"])
        return result

    def __getattr__(self, name):
        return getattr(self.agent, name)


def live_compare(config, suite: str) -> int:
    if not config.live_mode:
        print("Live mode is OFF. Create .env at repo root (see lab/config/env.example) with LAB_FORCE_OFFLINE=0,")
        print("LLM_PROVIDER, LLM_MODEL and the provider API key, then install lab/config/requirements-live.txt.")
        return 2
    title, filename = next(item for item in SUITES if suite in item[0].lower())
    conversations = load_conversations(config.data_dir / filename)
    print("# Live vs offline (bonus B3)")
    print(f"provider={config.model.provider}, model={config.model.model_name}, temperature={config.model.temperature}, "
          f"api_key={'set (redacted)' if config.model.api_key else 'none'}")
    print(f"suite={title}, compact_threshold_tokens={config.compact_threshold_tokens}, "
          f"compact_keep_messages={config.compact_keep_messages}")
    print()
    rows, extra, errors = [], [], []
    for name, agent_cls in (("Baseline", BaselineAgent), ("Advanced", AdvancedAgent)):
        for mode in ("offline", "live"):
            with tempfile.TemporaryDirectory(prefix="day18-live-") as tmp:
                cfg = replace(config, state_dir=Path(tmp))
                agent = _ErrorTap(agent_cls(cfg, force_offline=(mode == "offline")))
                rows.append(run_agent_benchmark(f"{name} ({mode})", agent, conversations, cfg))
                usage = agent.agent.live_usage
                extra.append((f"{name} ({mode})", usage["calls"], usage["input_tokens"], usage["output_tokens"], usage["fallbacks"]))
                errors += agent.errors
    print(format_rows(rows))
    print()
    print(tabulate(extra, headers=("Agent", "Live calls", "Provider input tokens", "Provider output tokens", "Fallbacks"), tablefmt="github"))
    for error in dict.fromkeys(errors[:3]):
        print("error (redacted):", error)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Chạy hai suite Standard và Long-Context Stress, in hai bảng Baseline/Advanced với 6 chỉ số.

    `--bonus-demo`: so trước/sau cho B1 (confidence) và B2 (decay). `--live [stress|standard]`: so offline/live (B3).
    """

    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bonus-demo", action="store_true", help="B1/B2 before-after comparison (offline)")
    parser.add_argument("--live", nargs="?", const="stress", choices=("stress", "standard"), help="B3 live vs offline")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    config = load_config(Path(__file__).resolve().parents[2])
    if args.bonus_demo:
        bonus_demo(config)
        return 0
    if args.live:
        return live_compare(config, args.live)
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
