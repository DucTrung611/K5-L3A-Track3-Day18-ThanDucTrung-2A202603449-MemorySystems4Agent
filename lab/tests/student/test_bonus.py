"""Test cho phần bonus: B1 confidence threshold, B2 memory decay, B3 live mode (model giả, không mạng)."""
from __future__ import annotations

import unicodedata
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import agent_advanced
import agent_baseline
from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import DecayPolicy, extract_profile_candidates, extract_profile_updates, estimate_tokens

DAY = 86400.0


def make_config(tmp_path: Path, **overrides):
    return replace(load_config(tmp_path), state_dir=tmp_path / "state", **overrides)


def norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


# ---------------------------------------------------------------------------
# B1 — confidence threshold
# ---------------------------------------------------------------------------


def test_confidence_scores_hedged_lower_than_assertive() -> None:
    assertive = dict((k, c) for k, _, c in extract_profile_candidates("Giờ mình đã chuyển về Đà Lạt."))
    hedged = dict((k, c) for k, _, c in extract_profile_candidates("Có lẽ tháng sau mình sẽ chuyển về Đà Lạt."))
    assert assertive["location"] >= 0.7 > hedged["location"]
    # "khi có thể" là cách nói lịch sự, không làm giảm độ tin cậy của preference.
    style = dict((k, c) for k, _, c in extract_profile_candidates("Hãy trả lời ngắn gọn khi có thể."))
    assert style["response_style"] >= 0.7
    # Mẫu yếu ("thích uống") < mẫu khẳng định ("đồ uống yêu thích là").
    weak = extract_profile_candidates("Mình thích uống trà đào.")[0][2]
    strong = extract_profile_candidates("Đồ uống yêu thích là trà đào.")[0][2]
    assert weak < strong
    # Ngưỡng 0 (mặc định của hàm) giữ hành vi cũ; ngưỡng 0.7 loại fact rào đón.
    assert extract_profile_updates("Có lẽ mình sẽ chuyển về Đà Lạt.") == {"location": "Đà Lạt"}
    assert extract_profile_updates("Có lẽ mình sẽ chuyển về Đà Lạt.", 0.7) == {}


@pytest.mark.parametrize("threshold,expected,forbidden", [
    (0.0, ["đà lạt", "product manager"], ["cần thơ", "data engineer"]),   # trước: fact rào đón ghi đè fact thật
    (0.7, ["cần thơ", "data engineer"], ["đà lạt", "product manager"]),   # sau: giữ fact chắc chắn
])
def test_confidence_threshold_before_after(tmp_path: Path, threshold, expected, forbidden) -> None:
    agent = AdvancedAgent(make_config(tmp_path, confidence_threshold=threshold), force_offline=True)
    agent.reply("hoang_mai", "learn", "Mình sống ở Cần Thơ và làm data engineer.")
    result = agent.reply("hoang_mai", "learn", "Có lẽ tháng sau mình sẽ chuyển về Đà Lạt. Mình đang tính làm product manager.")
    assert bool(result["rejected_low_confidence"]) is (threshold > 0)
    answer = norm(agent.reply("hoang_mai", "fresh", "Mình đang ở đâu và làm nghề gì?")["response"])
    assert all(item in answer for item in expected)
    assert not any(item in answer for item in forbidden)


def test_confident_correction_still_passes_threshold(tmp_path: Path) -> None:
    agent = AdvancedAgent(make_config(tmp_path, confidence_threshold=0.7), force_offline=True)
    agent.reply("hoang_mai", "learn", "Mình sống ở Cần Thơ.")
    agent.reply("hoang_mai", "learn", "Có lẽ mình sẽ chuyển về Đà Lạt.")
    agent.reply("hoang_mai", "learn", "Giờ mình đã chuyển về Đà Lạt rồi.")
    answer = norm(AdvancedAgent(make_config(tmp_path, confidence_threshold=0.7), force_offline=True)
                  .reply("hoang_mai", "fresh", "Mình đang ở đâu?")["response"])
    assert "đà lạt" in answer and "cần thơ" not in answer


# ---------------------------------------------------------------------------
# B2 — memory decay
# ---------------------------------------------------------------------------


def _decay_agent(tmp_path: Path, policy: DecayPolicy | None):
    agent = AdvancedAgent(make_config(tmp_path), force_offline=True)
    agent.decay_policy = policy
    clock = {"t": 0.0}
    agent.clock = lambda: clock["t"]
    return agent, clock


def test_decay_strength_formula_is_deterministic() -> None:
    policy = DecayPolicy(half_life_seconds=7 * DAY)
    assert policy.strength({"hits": 1, "last_seen": 0}, 0) == 1.0
    assert policy.strength({"hits": 1, "last_seen": 0}, 7 * DAY) == pytest.approx(0.5)
    assert policy.strength({"hits": 1, "last_seen": 0}, 14 * DAY) == pytest.approx(0.25)
    # Nhắc 3 lần -> nửa chu kỳ dài gấp 3.
    assert policy.strength({"hits": 3, "last_seen": 0}, 21 * DAY) == pytest.approx(0.5)


def test_decay_forgets_stale_fact_keeps_frequent_and_protected(tmp_path: Path) -> None:
    agent, clock = _decay_agent(tmp_path, DecayPolicy(half_life_seconds=7 * DAY))
    agent.reply("u", "day0", "Mình tên là Hoàng Mai. Mình nuôi một bé mèo tên Mướp.")
    for _ in range(3):
        agent.reply("u", "day0", "Mình làm data engineer.")
    assert agent.profile_store.read_meta("u")["profession"]["hits"] == 3

    clock["t"] = 13 * DAY  # strength(pet) = 0.5^(13/7) ≈ 0.28 >= 0.25 -> vẫn nhớ
    assert "mèo" in norm(agent.reply("u", "day13", "Mình nuôi con gì?")["response"])

    clock["t"] = 20 * DAY  # strength(pet) ≈ 0.14 < 0.25 -> quên; profession ≈ 0.52 -> giữ; name được bảo vệ
    result = agent.reply("u", "day20", "Tên, nghề nghiệp và thú cưng của mình là gì?")
    answer = norm(result["response"])
    assert result["forgotten"] == ["pet"]
    assert "hoàng mai" in answer and "data engineer" in answer and "mèo" not in answer
    assert "- pet:" not in agent.profile_store.read_text("u")
    assert "pet" not in agent.profile_store.read_meta("u")


def test_reinforcement_resets_decay_and_no_decay_keeps_everything(tmp_path: Path) -> None:
    agent, clock = _decay_agent(tmp_path / "decay", DecayPolicy(half_life_seconds=7 * DAY))
    agent.reply("u", "day0", "Mình sống ở Cần Thơ.")
    clock["t"] = 10 * DAY
    agent.reply("u", "day10", "Mình vẫn sống ở Cần Thơ.")  # nhắc lại: hits=2, last_seen=day10
    clock["t"] = 20 * DAY
    assert "cần thơ" in norm(agent.reply("u", "day20", "Mình đang ở đâu?")["response"])

    plain, clock2 = _decay_agent(tmp_path / "plain", None)  # đối chứng: không decay
    plain.reply("u", "day0", "Mình sống ở Cần Thơ.")
    clock2["t"] = 365 * DAY
    assert "cần thơ" in norm(plain.reply("u", "later", "Mình đang ở đâu?")["response"])
    assert not plain.profile_store.meta_path_for("u").exists()


# ---------------------------------------------------------------------------
# B3 — live mode wiring (model giả, không gọi mạng)
# ---------------------------------------------------------------------------


class FakeChatModel:
    def __init__(self, reply: str = "Bạn tên Hoàng Mai, đang ở Vũng Tàu.", error: Exception | None = None):
        self.calls: list[list[tuple[str, str]]] = []
        self.reply, self.error = reply, error

    def invoke(self, messages):
        self.calls.append(list(messages))
        if self.error:
            raise self.error
        return SimpleNamespace(content=self.reply, usage_metadata={"input_tokens": 123, "output_tokens": 9})


def _live_config(tmp_path: Path, api_key: str = "sk-test-SECRET-1234"):
    config = make_config(tmp_path, compact_threshold_tokens=80, compact_keep_messages=2, live_mode=True)
    return replace(config, model=replace(config.model, api_key=api_key))


def test_live_advanced_injects_profile_and_summary(tmp_path: Path, monkeypatch) -> None:
    fake = FakeChatModel()
    monkeypatch.setattr(agent_advanced, "build_chat_model", lambda cfg: fake)
    agent = AdvancedAgent(_live_config(tmp_path))
    agent.reply("hoang_mai", "learn", "Mình tên là Hoàng Mai. Mình sống ở Vũng Tàu.")
    for index in range(6):
        agent.reply("hoang_mai", "learn", f"Ghi chú dài số {index}. " + "Bối cảnh kỹ thuật về pipeline. " * 10)
    result = AdvancedAgent(_live_config(tmp_path)).reply("hoang_mai", "fresh", "Mình tên gì?")

    assert result["mode"] == "live" and result["response"] == fake.reply
    assert result["provider_input_tokens"] == 123
    system_role, system_text = fake.calls[-1][0]
    assert system_role == "system" and "- name: Hoàng Mai" in system_text and "- location: Vũng Tàu" in system_text
    assert fake.calls[-1][-1] == ("human", "Mình tên gì?")
    # Prompt live đếm bằng cùng estimator, gồm cả system prompt.
    assert result["prompt_tokens"] == sum(estimate_tokens(text) for _, text in fake.calls[-1])
    # Thread dài ở live cũng được compact và summary được đưa vào system prompt.
    assert agent.compaction_count("learn") > 0
    learn_system = fake.calls[6][0][1]
    assert "Facts: name=Hoàng Mai" in learn_system


def test_live_failure_falls_back_offline_and_redacts_secret(tmp_path: Path, monkeypatch) -> None:
    secret = "sk-test-SECRET-1234"
    fake = FakeChatModel(error=RuntimeError(f"401 invalid key {secret}"))
    monkeypatch.setattr(agent_advanced, "build_chat_model", lambda cfg: fake)
    agent = AdvancedAgent(_live_config(tmp_path, secret))
    agent.reply("hoang_mai", "learn", "Mình tên là Hoàng Mai.")
    result = agent.reply("hoang_mai", "fresh", "Mình tên gì?")
    assert result["mode"] == "offline-fallback"
    assert secret not in result["error"] and "***" in result["error"]
    assert "hoàng mai" in norm(result["response"])
    assert agent.live_usage["fallbacks"] == 2 and agent.live_usage["calls"] == 0


def test_live_baseline_sends_full_thread_history_only(tmp_path: Path, monkeypatch) -> None:
    fake = FakeChatModel(reply="ok")
    monkeypatch.setattr(agent_baseline, "build_chat_model", lambda cfg: fake)
    agent = BaselineAgent(_live_config(tmp_path))
    agent.reply("u", "a", "Mình tên là Hoàng Mai.")
    agent.reply("u", "a", "Mình tên gì?")
    agent.reply("u", "b", "Mình tên gì?")
    assert [role for role, _ in fake.calls[1]] == ["system", "human", "ai", "human"]
    assert fake.calls[2] == [fake.calls[2][0], ("human", "Mình tên gì?")]  # thread mới: không mang lịch sử cũ
    assert not list((tmp_path / "state").rglob("User.md"))


def test_force_offline_never_builds_live_model(tmp_path: Path, monkeypatch) -> None:
    def boom(cfg):
        raise AssertionError("must not build a live model when force_offline=True")

    monkeypatch.setattr(agent_advanced, "build_chat_model", boom)
    monkeypatch.setattr(agent_baseline, "build_chat_model", boom)
    assert AdvancedAgent(_live_config(tmp_path), force_offline=True).reply("u", "t", "Xin chào")["mode"] == "offline"
    assert BaselineAgent(_live_config(tmp_path), force_offline=True).reply("u", "t", "Xin chào")["mode"] == "offline"
