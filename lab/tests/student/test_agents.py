from __future__ import annotations

import unicodedata
from dataclasses import replace
from pathlib import Path

import pytest

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import CompactMemoryManager, UserProfileStore, estimate_tokens


def make_config(tmp_path: Path):
    """Config cô lập: state trong tmp_path, ngưỡng compact nhỏ để nén xảy ra nhanh."""

    return replace(
        load_config(tmp_path),
        state_dir=tmp_path / "state",
        compact_threshold_tokens=80,
        compact_keep_messages=2,
    )


def norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def test_user_markdown_read_write_edit(tmp_path: Path) -> None:
    store = UserProfileStore(tmp_path / "profiles")

    # Chưa có file -> chuỗi rỗng, size 0.
    assert store.read_text("hoang_mai") == ""
    assert store.file_size("hoang_mai") == 0

    path = store.write_text("hoang_mai", "- location: Cần Thơ\n- note: Cần Thơ mùa nước nổi\n")
    assert path == store.path_for("hoang_mai") and path.name == "User.md"
    store.write_text("tran_bao", "- location: Vũng Tàu\n")

    # Edit chỉ thay lần xuất hiện ĐẦU TIÊN; chuỗi không có -> False và file giữ nguyên.
    assert store.edit_text("hoang_mai", "Cần Thơ", "Quy Nhơn") is True
    assert store.read_text("hoang_mai") == "- location: Quy Nhơn\n- note: Cần Thơ mùa nước nổi\n"
    assert store.edit_text("hoang_mai", "Hải Phòng", "x") is False
    assert store.read_text("hoang_mai") == "- location: Quy Nhơn\n- note: Cần Thơ mùa nước nổi\n"

    # Size = số byte UTF-8 (không bị đổi \n -> \r\n), user khác không bị ảnh hưởng.
    assert store.file_size("hoang_mai") == len(store.read_text("hoang_mai").encode("utf-8"))
    assert store.read_text("tran_bao") == "- location: Vũng Tàu\n"

    # Đọc lại từ instance mới (dữ liệu nằm trên đĩa), upsert ghi đè fact đơn trị.
    reopened = UserProfileStore(tmp_path / "profiles")
    assert reopened.upsert_facts("hoang_mai", {"location": "Đà Lạt"}) is True
    assert reopened.facts("hoang_mai")["location"] == "Đà Lạt"
    assert "Quy Nhơn" not in reopened.read_text("hoang_mai")

    # Hai ID chỉ khác hoa/thường không được dùng chung file (Windows không phân biệt hoa/thường).
    assert store.path_for("TranBao") != store.path_for("tranbao")

    # ID không an toàn bị từ chối, không ghi ra ngoài root.
    for unsafe in ("../escape", "..\\escape", "C:/escape", "a/b", "", "nul"):
        with pytest.raises(ValueError):
            store.path_for(unsafe)
    assert not (tmp_path / "escape").exists()


def test_compact_trigger(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    manager = CompactMemoryManager(config.compact_threshold_tokens, config.compact_keep_messages)

    manager.append("long", "user", "Tôi tên là Trần Bảo. Tôi sống tại Cần Thơ.")
    assert manager.compaction_count("long") == 0  # chưa vượt ngưỡng thì chưa nén

    for index in range(12):
        manager.append("long", "user", f"Nhật ký vận hành pipeline số {index}. " + "Log dài về deploy và rollback. " * 10)
    manager.append("long", "user", "tin gần nhất A")
    manager.append("long", "assistant", "tin gần nhất B")

    ctx = manager.context("long")
    # Recent giữ nguyên văn và đúng thứ tự.
    assert ctx["messages"] == [
        {"role": "user", "content": "tin gần nhất A"},
        {"role": "assistant", "content": "tin gần nhất B"},
    ]
    # Nén nhiều lần nhưng fact từ message đầu tiên vẫn còn trong summary.
    assert manager.compaction_count("long") >= 2
    assert ctx["compactions"] == manager.compaction_count("long")
    assert "trần bảo" in norm(ctx["summary"]) and "cần thơ" in norm(ctx["summary"])
    # Summary có giới hạn: ngắn hơn hẳn lịch sử mà nó thay thế.
    replaced = sum(estimate_tokens("Log dài về deploy và rollback. " * 10) for _ in range(12))
    assert 0 < estimate_tokens(ctx["summary"]) < replaced / 4
    # Thread khác không dùng chung state.
    assert manager.compaction_count("other") == 0
    assert manager.context("other")["messages"] == []


def test_cross_session_recall(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    advanced = AdvancedAgent(config, force_offline=True)
    baseline_config = replace(config, state_dir=tmp_path / "baseline_state")
    baseline = BaselineAgent(baseline_config, force_offline=True)
    teach = [
        "Tôi tên là Hoàng Mai. Tôi sống tại Cần Thơ và làm data engineer.",
        "Giờ tôi chuyển về Vũng Tàu rồi, không còn ở Cần Thơ nữa.",
        "Hải Phòng chỉ là nơi tôi đi họp tuần trước.",
        "Tôi đùa là sẽ chuyển sang product manager thôi, nghề của tôi vẫn là data engineer.",
    ]
    for message in teach:
        advanced.reply("hoang_mai", "learn", message)
        baseline.reply("hoang_mai", "learn", message)
    advanced.reply("other_user", "learn_other", "Tôi tên là Minh Khoa. Tôi ở Nha Trang.")

    # Baseline nhớ trong thread cũ, quên ở thread mới.
    assert "hoàng mai" in norm(baseline.reply("hoang_mai", "learn", "Tôi tên gì?")["response"])
    assert "hoàng mai" not in norm(baseline.reply("hoang_mai", "fresh", "Tôi tên gì?")["response"])
    assert baseline.memory_file_size("hoang_mai") == 0
    assert not list(tmp_path.joinpath("baseline_state").rglob("User.md"))
    assert advanced.memory_file_size("hoang_mai") > 0

    # Advanced: instance MỚI + thread MỚI vẫn nhớ, đã áp dụng correction, bỏ nhiễu, không lẫn user.
    restarted = AdvancedAgent(config, force_offline=True)
    answer = norm(restarted.reply("hoang_mai", "fresh", "Tên tôi là gì, tôi đang ở đâu và làm nghề gì?")["response"])
    assert "hoàng mai" in answer and "vũng tàu" in answer and "data engineer" in answer
    for wrong in ("cần thơ", "hải phòng", "product manager", "minh khoa", "nha trang"):
        assert wrong not in answer


def test_compact_reduces_prompt_load_on_long_thread(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    baseline = BaselineAgent(config, force_offline=True)
    advanced = AdvancedAgent(config, force_offline=True)
    advanced.reply("reader", "long", "Tôi tên là Trần Bảo.")
    baseline.reply("reader", "long", "Tôi tên là Trần Bảo.")
    for index in range(30):
        text = f"Báo cáo sự cố số {index}: " + "hệ thống hàng đợi bị nghẽn khi tải cao. " * 8
        baseline.reply("reader", "long", text)
        advanced.reply("reader", "long", text)

    assert advanced.compaction_count("long") > 0
    assert baseline.compaction_count("long") == 0
    advanced_prompt = advanced.prompt_token_usage("long")
    baseline_prompt = baseline.prompt_token_usage("long")
    assert 0 < advanced_prompt < baseline_prompt / 3
    # Token hội thoại (user + assistant) không bị compact làm thay đổi cách đếm.
    assert advanced.token_usage("long") > 0 and baseline.token_usage("long") > 0
    # Sau khi nén, agent vẫn trả lời được fact từ đầu thread.
    assert "trần bảo" in norm(advanced.reply("reader", "long", "Tôi tên gì?")["response"])
