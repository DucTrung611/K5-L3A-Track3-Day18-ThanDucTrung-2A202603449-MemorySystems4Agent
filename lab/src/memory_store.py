from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from vi_text import find_known_locations, normalize_text, split_sentences

# Schema gợi ý (CHO SẴN): các field mà câu hỏi recall trong `lab/raw-data/` cần tới.
# Không bắt buộc lưu đúng dạng key-value này (lưu câu khẳng định nguyên văn rồi truy xuất
# theo từ khoá cũng được); tách fact thành field có cấu trúc là hướng bonus "Entity extraction".
PROFILE_FIELDS = {
    "name": "Tên",
    "location": "Nơi ở hiện tại",
    "profession": "Nghề nghiệp hiện tại",
    "response_style": "Style trả lời mong muốn",
    "interests": "Mối quan tâm kỹ thuật",
    "favorite_drink": "Đồ uống yêu thích",
    "favorite_food": "Món ăn yêu thích",
    "pet": "Thú cưng",
}

# Field đơn trị: giá trị mới ghi đè giá trị cũ (đây là cơ chế correction).
SINGLE_VALUE_FIELDS = ("name", "location", "profession", "favorite_drink", "favorite_food", "pet")
# Field đa trị: hợp nhất danh sách, giữ thứ tự xuất hiện, không trùng.
MULTI_VALUE_FIELDS = ("response_style", "interests")
LIST_SEPARATOR = "; "

PROFILE_HEADER = "# User.md — hồ sơ bền vững\n\n"


# ---------------------------------------------------------------------------
# Token estimator (dùng chung cho cả hai agent và benchmark)
# ---------------------------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """Ước lượng token xác định: ~4 ký tự / token, 0 cho chuỗi rỗng hoặc toàn khoảng trắng."""

    stripped = (text or "").strip()
    if not stripped:
        return 0
    return max(1, math.ceil(len(stripped) / 4))


# ---------------------------------------------------------------------------
# Persistent profile: User.md
# ---------------------------------------------------------------------------

_SAFE_USER_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def _profile_dir_name(user_id: str) -> str:
    """Tên thư mục cho user hợp lệ.

    Windows/macOS thường không phân biệt hoa/thường, nên `UserA` và `usera` có thể đụng nhau.
    ID có chữ hoa được thêm hậu tố hash sau dấu `.`; dấu `.` không có trong ID hợp lệ nên
    hậu tố này không thể trùng với thư mục của một user khác.
    """

    lowered = user_id.lower()
    if user_id == lowered:
        return user_id
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:10]
    return f"{lowered}.{digest}"


def parse_profile(text: str) -> dict[str, str]:
    """Đọc các dòng `- key: value` có key thuộc `PROFILE_FIELDS`; bỏ qua mọi dòng khác."""

    facts: dict[str, str] = {}
    for line in (text or "").splitlines():
        match = re.match(r"^\s*-\s*([a-z_]+)\s*:\s*(.+?)\s*$", line)
        if match and match.group(1) in PROFILE_FIELDS:
            facts[match.group(1)] = match.group(2)
    return facts


def render_profile(facts: dict[str, str]) -> str:
    lines = [f"- {key}: {facts[key]}" for key in PROFILE_FIELDS if facts.get(key)]
    return PROFILE_HEADER + "".join(line + "\n" for line in lines)


def _split_list(value: str) -> list[str]:
    return [item.strip() for item in (value or "").split(";") if item.strip()]


def merge_profile(old: dict[str, str], updates: dict[str, str]) -> dict[str, str]:
    """Đơn trị: fact mới thay fact cũ. Đa trị: hợp nhất, không trùng (so khớp casefold)."""

    merged = dict(old)
    for key, value in updates.items():
        if not value:
            continue
        if key in MULTI_VALUE_FIELDS:
            items = _split_list(merged.get(key, ""))
            seen = {item.casefold() for item in items}
            for item in _split_list(value):
                if item.casefold() not in seen:
                    items.append(item)
                    seen.add(item.casefold())
            merged[key] = LIST_SEPARATOR.join(items)
        else:
            merged[key] = value
    return merged


@dataclass
class UserProfileStore:
    """Persistent storage: mỗi user một file `<root_dir>/<user>/User.md`."""

    root_dir: Path

    def path_for(self, user_id: str) -> Path:
        if not isinstance(user_id, str) or not _SAFE_USER_ID.fullmatch(user_id):
            raise ValueError(f"Unsafe user id: {user_id!r} (allowed: A-Z a-z 0-9 _ -, max 64)")
        if user_id.lower() in _WINDOWS_RESERVED:
            raise ValueError(f"Reserved user id: {user_id!r}")
        root = Path(self.root_dir)
        path = root / _profile_dir_name(user_id) / "User.md"
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"User id escapes profile root: {user_id!r}")
        return path

    def read_text(self, user_id: str) -> str:
        path = self.path_for(user_id)
        if not path.is_file():
            return ""
        return path.read_bytes().decode("utf-8")

    def write_text(self, user_id: str, content: str) -> Path:
        path = self.path_for(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Ghi bytes để không bị đổi \n -> \r\n trên Windows (file_size phải khớp số byte UTF-8).
        tmp = path.with_suffix(".md.tmp")
        tmp.write_bytes(content.encode("utf-8"))
        os.replace(tmp, path)
        return path

    def edit_text(self, user_id: str, search_text: str, replacement: str) -> bool:
        if not search_text:
            return False
        content = self.read_text(user_id)
        if search_text not in content:
            return False
        self.write_text(user_id, content.replace(search_text, replacement, 1))
        return True

    def file_size(self, user_id: str) -> int:
        path = self.path_for(user_id)
        return path.stat().st_size if path.is_file() else 0

    # -- helpers ----------------------------------------------------------

    def facts(self, user_id: str) -> dict[str, str]:
        return parse_profile(self.read_text(user_id))

    def upsert_facts(self, user_id: str, updates: dict[str, str]) -> bool:
        """Ghi các fact mới vào User.md; trả True nếu file thay đổi.

        Dòng của field đã có được sửa tại chỗ bằng `edit_text` (giữ nguyên ghi chú tự do khác
        trong file); field mới được nối vào cuối.
        """

        if not updates:
            return False
        text = self.read_text(user_id)
        current = parse_profile(text)
        merged = merge_profile(current, updates)
        changed = False
        if not text.strip():
            self.write_text(user_id, PROFILE_HEADER)
        for key in PROFILE_FIELDS:
            if key not in updates or merged.get(key) == current.get(key):
                continue
            new_line = f"- {key}: {merged[key]}\n"
            if key in current and self.edit_text(user_id, f"- {key}: {current[key]}\n", new_line):
                changed = True
                continue
            existing = self.read_text(user_id)
            if existing and not existing.endswith("\n"):
                existing += "\n"
            self.write_text(user_id, existing + new_line)
            changed = True
        return changed

    # -- memory decay (bonus B2) -----------------------------------------------

    def meta_path_for(self, user_id: str) -> Path:
        return self.path_for(user_id).with_name("memory_meta.json")

    def read_meta(self, user_id: str) -> dict[str, dict[str, float]]:
        path = self.meta_path_for(user_id)
        if not path.is_file():
            return {}
        return json.loads(path.read_bytes().decode("utf-8"))

    def _write_meta(self, user_id: str, meta: dict[str, dict[str, float]]) -> None:
        path = self.meta_path_for(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(json.dumps(meta, ensure_ascii=False, sort_keys=True, indent=1).encode("utf-8"))

    def touch_facts(self, user_id: str, keys: Iterable[str], now: float) -> None:
        """Ghi nhận các field vừa được user nhắc lại: hits += 1, last_seen = now."""

        keys = [key for key in keys if key in PROFILE_FIELDS]
        if not keys:
            return
        meta = self.read_meta(user_id)
        for key in keys:
            entry = meta.get(key, {"hits": 0, "first_seen": now})
            entry["hits"] = int(entry.get("hits", 0)) + 1
            entry["last_seen"] = now
            meta[key] = entry
        self._write_meta(user_id, meta)

    def apply_decay(self, user_id: str, policy: "DecayPolicy", now: float) -> list[str]:
        """Xoá khỏi User.md các field có strength < policy.min_strength; trả về danh sách field bị xoá."""

        meta = self.read_meta(user_id)
        if not meta:
            return []
        current = parse_profile(self.read_text(user_id))
        removed: list[str] = []
        for key, value in current.items():
            if key in policy.protected_fields or key not in meta:
                continue  # field bảo vệ hoặc không có metadata (ghi tay) thì không tự quên
            if policy.strength(meta[key], now) >= policy.min_strength:
                continue
            if self.edit_text(user_id, f"- {key}: {value}\n", ""):
                removed.append(key)
                meta.pop(key, None)
        if removed:
            self._write_meta(user_id, meta)
        return removed


@dataclass(frozen=True)
class DecayPolicy:
    """Memory decay xác định (bonus B2).

    strength = 0.5 ** (age / (half_life_seconds * hits)), với age = now - last_seen.
    Fact được nhắc `hits` lần có nửa chu kỳ dài gấp `hits` lần; mỗi lần nhắc lại đặt age về 0.
    Field bị quên khi strength < min_strength. Với min_strength = 0.25, fact sống được
    2 * hits * half_life kể từ lần nhắc cuối. `protected_fields` (mặc định: tên) không bao giờ bị quên.
    """

    half_life_seconds: float
    min_strength: float = 0.25
    protected_fields: tuple[str, ...] = ("name",)

    def strength(self, entry: dict[str, float], now: float) -> float:
        hits = max(1, int(entry.get("hits", 1)))
        age = max(0.0, now - float(entry.get("last_seen", now)))
        return 0.5 ** (age / (self.half_life_seconds * hits))

    @classmethod
    def from_env(cls) -> "DecayPolicy | None":
        """Bật bằng `PROFILE_DECAY_HALF_LIFE_DAYS` (mặc định tắt để benchmark core không đổi)."""

        raw = os.getenv("PROFILE_DECAY_HALF_LIFE_DAYS", "").strip()
        if not raw:
            return None
        days = float(raw)
        return cls(half_life_seconds=days * 86400) if days > 0 else None


# ---------------------------------------------------------------------------
# Fact extraction
# ---------------------------------------------------------------------------

_QUESTION_TAIL = re.compile(r"(?<!\w)(?:gì|không|chưa|đâu|nào|sao|chăng|nhỉ)\s*[.!…]*\s*$", re.IGNORECASE)
# Yêu cầu nhắc lại ở đầu câu hoặc đầu một mệnh đề ("Sang thread mới rồi, nhắc lại giúp mình…").
# Loại trừ "Nhắc lại lần cuối cho chắc: tên …" vì đó là lời khẳng định fact.
_RECALL_REQUEST = re.compile(
    r"(?:^|[,:;]\s*)(?:bạn\s+)?(?:hãy\s+)?(?:thử\s+)?"
    r"(?:nhắc\s+lại|nhớ\s+lại|tóm\s+tắt|cho\s+mình\s+biết|kể\s+lại)(?!\w)(?!\s+lần\s+cuối)",
    re.IGNORECASE,
)
_CONDITIONAL_START = re.compile(r"^(?:nếu|lát\s+nữa|sau\s+đó|sau\s+này|giả\s+sử|biết\s+đâu)\b", re.IGNORECASE)


def is_question(sentence: str) -> bool:
    text = normalize_text(sentence)
    return text.endswith("?") or bool(_QUESTION_TAIL.search(text))


def is_recall_request(sentence: str) -> bool:
    text = normalize_text(sentence)
    return is_question(text) or bool(_RECALL_REQUEST.search(text))


def _words_before(text: str, limit: int = 4) -> list[str]:
    return re.findall(r"[\w'-]+", text.casefold())[-limit:]


def _clean_value(value: str, stop_words: Iterable[str]) -> str:
    value = normalize_text(value)
    lowered = value.casefold()
    cut = len(value)
    for stop in stop_words:
        idx = lowered.find(stop)
        if idx != -1:
            cut = min(cut, idx)
    return value[:cut].strip(" ,.;:!-–")


# --- name -------------------------------------------------------------------

_NAME_PATTERNS = (
    re.compile(r"(?<!\w)(?:mình|tôi|em|tớ)\s+tên\s+là\s+(?P<v>[^,.;:!?()]+)", re.IGNORECASE),
    re.compile(r"(?<!\w)tên\s+(?:của\s+)?(?:mình|tôi|em|tớ)\s+là\s+(?P<v>[^,.;:!?()]+)", re.IGNORECASE),
)
_NAME_STOPS = (" và ", " nhưng ", " hiện ", " đang ", " ở ", " chứ ", " nhé", " nha", " ạ", " còn ", " sống ", " làm ")


def _extract_name(sentence: str) -> str | None:
    found = None
    for pattern in _NAME_PATTERNS:
        for match in pattern.finditer(sentence):
            if "không" in _words_before(sentence[: match.start()], 2):
                continue
            value = _clean_value(match.group("v") + " ", _NAME_STOPS)
            words = value.split()
            if 0 < len(words) <= 4:
                found = " ".join(words)
    return found


# --- location ---------------------------------------------------------------

_LOCATION_CUES = {"ở", "tại", "sang", "về", "là", "đến"}
_LOCATION_REJECT_BEFORE = (
    "không", "chưa", "từ", "nhắc", "nói", "trước", "từng", "cũ", "quê",
    "họp", "công", "tác", "du", "lịch", "thăm", "ghé", "bay",
)
_LOCATION_REJECT_AFTER = ("chỉ là", "họp", "không phải nơi", "công tác", "du lịch", "là quê", "ví dụ")


def _extract_location(sentence: str) -> str | None:
    found = None
    prev_end = 0
    for name, start in find_known_locations(sentence):
        text = normalize_text(sentence)
        end = start + len(name)
        clause_start = max(prev_end, max(text.rfind(",", 0, start), text.rfind(":", 0, start), text.rfind(";", 0, start)) + 1)
        before = _words_before(text[clause_start:start], 4)
        after = text[end:end + 30].casefold()
        after_clause = re.split(r"[,;.]", after, maxsplit=1)[0]
        prev_end = end
        if not before or before[-1] not in _LOCATION_CUES:
            continue
        if before[-1] == "là" and not ({"ở", "sống"} & set(before)):
            continue
        if any(word in _LOCATION_REJECT_BEFORE for word in before):
            continue
        if any(marker in after_clause for marker in _LOCATION_REJECT_AFTER):
            continue
        found = name
    return found


# --- profession -------------------------------------------------------------

_ROLE_PATTERN = re.compile(
    r"(?<!\w)((?:(?!(?:sang|cho|con|anh|ban|nghe|theo|hay|va|la|ra|vao|nay|thanh|team)\s)"
    r"[A-Za-z][A-Za-z0-9+#.-]*\s+){0,2}"
    r"(?:engineer|manager|developer|scientist|designer|analyst|architect|researcher|consultant|tester))(?!\w)",
    re.IGNORECASE,
)
_ROLE_REJECT_BEFORE = ("không", "từ", "cũ", "trước", "từng", "đồng", "bạn", "sếp", "anh", "chị", "đừng", "nói", "hay")
_ROLE_REJECT_AFTER = ("chỉ là", "đùa", "nữa", "cũ", "trước đây")


def _extract_profession(sentence: str) -> str | None:
    text = normalize_text(sentence)
    joking = "đùa" in text.casefold()
    found = None
    prev_end = 0
    for match in _ROLE_PATTERN.finditer(text):
        role = match.group(1).strip()
        # Bỏ từ nối tiếng Anh/Việt lọt vào đầu cụm (ví dụ "a backend engineer").
        role = re.sub(r"^(?:a|an|the|as)\s+", "", role, flags=re.IGNORECASE)
        clause_start = max(prev_end, text.rfind(",", 0, match.start()) + 1)
        before = _words_before(text[clause_start:match.start()], 4)
        after_clause = re.split(r"[,;.]", text[match.end():match.end() + 30].casefold(), maxsplit=1)[0]
        prev_end = match.end()
        if any(word in _ROLE_REJECT_BEFORE for word in before):
            continue
        if any(marker in after_clause for marker in _ROLE_REJECT_AFTER):
            continue
        if joking and "vẫn" not in before:
            continue
        found = role
    return found


# --- style / interests / favourites -----------------------------------------

_STYLE_TRIGGERS = ("trả lời", "style", "giải thích", "trình bày")
_STYLE_KEYWORDS = (
    ("ngắn gọn", "ngắn gọn"),
    ("rõ ý", "rõ ý"),
    ("có cấu trúc", "có cấu trúc"),
    ("ví dụ thực tế", "ví dụ thực tế"),
    ("ví dụ thực chiến", "ví dụ thực chiến"),
    ("trade-off", "trade-off"),
)

_INTEREST_TRIGGERS = ("thích", "quan tâm", "đam mê", "đang học", "hứng thú")
_INTEREST_KEYWORDS = (
    (re.compile(r"(?<!\w)python(?!\w)", re.IGNORECASE), "Python"),
    (re.compile(r"(?<!\w)AI(?!\w)"), "AI"),
    (re.compile(r"(?<!\w)MLOps(?!\w)", re.IGNORECASE), "MLOps"),
    (re.compile(r"(?<!\w)RAG(?!\w)"), "RAG"),
    (re.compile(r"(?<!\w)LLM(?!\w)"), "LLM"),
    (re.compile(r"(?<!\w)machine learning(?!\w)", re.IGNORECASE), "machine learning"),
    (re.compile(r"(?<!\w)data(?: engineering| science)?(?!\w)", re.IGNORECASE), "data"),
    (re.compile(r"(?<!\w)(?:Rust|Golang|JavaScript|TypeScript|Java|Kotlin)(?!\w)"), None),
)

_DRINK_PATTERNS = (
    re.compile(r"(?:đồ|thức)\s+uống\s+(?:yêu\s+thích|ruột)(?:\s+của\s+(?:mình|tôi))?\s+(?:vẫn\s+)?là\s+(?P<v>[^,.;!?]+)", re.IGNORECASE),
    re.compile(r"(?<!không )thích\s+uống\s+(?P<v>[^,.;!?]+)", re.IGNORECASE),
)
_FOOD_PATTERNS = (
    re.compile(r"món(?:\s+ăn)?\s+(?:yêu\s+thích|ruột)(?:\s+của\s+(?:mình|tôi))?\s+(?:vẫn\s+)?là\s+(?P<v>[^,.;!?]+)", re.IGNORECASE),
    re.compile(r"(?<!không )thích\s+ăn\s+(?P<v>[^,.;!?]+)", re.IGNORECASE),
)
_PET_PATTERN = re.compile(
    r"(?<!không )nuôi\s+(?:một\s+|1\s+|hai\s+|2\s+)?(?:bé\s+|con\s+|chú\s+|em\s+)?(?P<v>[^,.;!?]+)", re.IGNORECASE
)
_VALUE_STOPS = (" và ", " nhưng ", " vì ", " để ", " nhé", " nha", " như cũ", " mỗi ", " khi ")


def _extract_style(sentence: str) -> str | None:
    lowered = sentence.casefold()
    if not any(trigger in lowered for trigger in _STYLE_TRIGGERS):
        return None
    items: list[str] = []
    bullets = re.findall(r"(?<!\w)(\d+)\s+bullet", lowered)
    items.extend(f"{count} bullet" for count in bullets)
    if not bullets and "bullet" in lowered:
        items.append("bullet")
    items.extend(label for keyword, label in _STYLE_KEYWORDS if keyword in lowered)
    return LIST_SEPARATOR.join(items) if items else None


def _extract_interests(sentence: str) -> str | None:
    lowered = sentence.casefold()
    if "không thích" in lowered or not any(trigger in lowered for trigger in _INTEREST_TRIGGERS):
        return None
    hits: list[tuple[int, str]] = []
    for pattern, label in _INTEREST_KEYWORDS:
        for match in pattern.finditer(sentence):
            hits.append((match.start(), label or match.group(0)))
    seen: list[str] = []
    for _, label in sorted(hits):
        if label not in seen:
            seen.append(label)
    return LIST_SEPARATOR.join(seen) if seen else None


# --- confidence (bonus B1) ----------------------------------------------------

# Độ tin cậy gốc khi một field được bắt bằng mẫu khẳng định rõ ràng.
BASE_CONFIDENCE = {
    "name": 0.95,
    "location": 0.9,
    "profession": 0.9,
    "response_style": 0.85,
    "interests": 0.8,
    "favorite_drink": 0.9,
    "favorite_food": 0.9,
    "pet": 0.85,
}
# Mẫu yếu hơn (ví dụ "thích uống X" thay vì "đồ uống yêu thích là X").
WEAK_PATTERN_CONFIDENCE = 0.75
# Câu có từ rào đón / dự định tương lai: fact chưa chắc là hiện tại -> nhân hệ số này.
HEDGE_FACTOR = 0.5
_HEDGE = re.compile(
    # "khi/nếu có thể" = "khi nào được thì…" (lịch sự), không phải rào đón về độ thật của fact.
    r"(?<!\w)(?:có lẽ|hình như|chắc là|chắc sẽ|không chắc|(?<!khi )(?<!nếu )có thể|có khi|dự định|định(?!\s+cư)|sắp|sẽ|"
    r"cân nhắc|đang tính|biết đâu|nghe nói|đoán là)(?!\w)",
    re.IGNORECASE,
)
# Ngưỡng mặc định khi tóm tắt (CompactMemoryManager không nhận config).
SUMMARY_MIN_CONFIDENCE = 0.7


def _first_value_scored(patterns: Iterable[re.Pattern[str]], sentence: str, base: float) -> tuple[str, float] | None:
    for index, pattern in enumerate(patterns):
        match = pattern.search(sentence)
        if match:
            value = _clean_value(match.group("v") + " ", _VALUE_STOPS)
            if value:
                return value, (base if index == 0 else min(base, WEAK_PATTERN_CONFIDENCE))
    return None


def extract_profile_candidates(message: str) -> list[tuple[str, str, float]]:
    """Danh sách `(field, value, confidence)` theo thứ tự xuất hiện trong message.

    - Bỏ câu hỏi và câu yêu cầu nhắc lại (không lưu câu hỏi thành fact).
    - Câu điều kiện ("Nếu…", "Lát nữa…") chỉ được dùng cho preference style, không cho fact nhận dạng.
    - Correction: trong một câu, địa danh/nghề bị phủ định ("không còn ở", "từ … sang") bị loại,
      giá trị hợp lệ cuối cùng thắng.
    - Nhiễu: địa danh gắn với "đi họp", "chỉ là…", nghề trong câu đùa bị loại.
    - Confidence = BASE_CONFIDENCE (hoặc WEAK_PATTERN_CONFIDENCE), nhân HEDGE_FACTOR nếu câu có
      từ rào đón/dự định ("có lẽ", "sẽ", "đang tính"…).
    """

    candidates: list[tuple[str, str, float]] = []
    for sentence in split_sentences(message):
        if is_recall_request(sentence):
            continue
        factor = HEDGE_FACTOR if _HEDGE.search(sentence) else 1.0
        scored: list[tuple[str, tuple[str, float] | None]] = []
        style = _extract_style(sentence)
        scored.append(("response_style", (style, BASE_CONFIDENCE["response_style"]) if style else None))
        if not _CONDITIONAL_START.search(sentence):
            for key, extractor in (
                ("name", _extract_name),
                ("location", _extract_location),
                ("profession", _extract_profession),
                ("interests", _extract_interests),
            ):
                value = extractor(sentence)
                scored.append((key, (value, BASE_CONFIDENCE[key]) if value else None))
            scored.append(("favorite_drink", _first_value_scored(_DRINK_PATTERNS, sentence, BASE_CONFIDENCE["favorite_drink"])))
            scored.append(("favorite_food", _first_value_scored(_FOOD_PATTERNS, sentence, BASE_CONFIDENCE["favorite_food"])))
            scored.append(("pet", _first_value_scored((_PET_PATTERN,), sentence, BASE_CONFIDENCE["pet"])))
        for key, item in scored:
            if item:
                candidates.append((key, item[0], round(item[1] * factor, 3)))
    return candidates


def extract_profile_updates(message: str, min_confidence: float = 0.0) -> dict[str, str]:
    """Chuyển lời người dùng thành fact ổn định dạng `{field: value}` (key thuộc `PROFILE_FIELDS`).

    Chỉ giữ ứng viên có confidence >= `min_confidence` (mặc định 0 = giữ tất cả), sau đó gộp theo
    thứ tự: field đơn trị lấy giá trị sau cùng, field đa trị hợp nhất. Xem `extract_profile_candidates`.
    """

    updates: dict[str, str] = {}
    for key, value, confidence in extract_profile_candidates(message):
        if confidence >= min_confidence:
            updates = merge_profile(updates, {key: value})
    return updates


def rejected_candidates(message: str, min_confidence: float) -> list[tuple[str, str, float]]:
    """Ứng viên bị loại vì confidence thấp — trả về để log/giải thích."""

    return [item for item in extract_profile_candidates(message) if item[2] < min_confidence]


# ---------------------------------------------------------------------------
# Offline response composer (dùng chung cho Baseline và Advanced)
# ---------------------------------------------------------------------------

_FIELD_QUERIES = (
    ("name", re.compile(r"(?<!\w)tên(?!\w)")),
    ("location", re.compile(r"ở đâu|nơi ở|đang sống|sống ở|(?<!\w)ở(?!\w)|(?<!\w)sống(?!\w)")),
    ("profession", re.compile(r"nghề|công việc|làm gì|(?<!\w)job(?!\w)")),
    ("response_style", re.compile(r"style|kiểu trả lời|cách trả lời|trả lời")),
    ("interests", re.compile(r"quan tâm|sở thích|thích gì|interest")),
    ("favorite_drink", re.compile(r"đồ uống|thức uống|uống gì")),
    ("favorite_food", re.compile(r"món ăn|ăn gì|món ruột")),
    ("pet", re.compile(r"nuôi|thú cưng|con gì")),
)
_IDENTITY_QUERY = re.compile(r"là ai|tóm tắt|giới thiệu|về mình")
_IDENTITY_FIELDS = ("name", "profession", "location", "interests")


def requested_fields(message: str) -> list[str]:
    text = normalize_text(message).casefold()
    fields = [key for key, pattern in _FIELD_QUERIES if pattern.search(text)]
    if _IDENTITY_QUERY.search(text):
        fields.extend(key for key in _IDENTITY_FIELDS if key not in fields)
    return [key for key in PROFILE_FIELDS if key in fields]


def compose_offline_response(facts: dict[str, str], message: str, updated: Iterable[str] = ()) -> str:
    """Câu trả lời xác định. Không bao giờ lặp lại câu của user; chỉ nêu giá trị hiện tại."""

    asking = any(is_recall_request(sentence) for sentence in split_sentences(message))
    if asking:
        fields = requested_fields(message)
        if not fields:
            return "Mình chưa đủ thông tin để trả lời câu này."
        known = [f"{PROFILE_FIELDS[key]}: {facts[key]}" for key in fields if facts.get(key)]
        missing = [PROFILE_FIELDS[key].lower() for key in fields if not facts.get(key)]
        parts = []
        if known:
            parts.append("; ".join(known) + ".")
        if missing:
            parts.append("Mình chưa có thông tin về " + ", ".join(missing) + ".")
        return " ".join(parts)
    updated = [PROFILE_FIELDS[key].lower() for key in PROFILE_FIELDS if key in set(updated)]
    if updated:
        return "Đã ghi nhận: " + ", ".join(updated) + "."
    return "Đã ghi nhận."


# ---------------------------------------------------------------------------
# Compact memory
# ---------------------------------------------------------------------------

_SNIPPET_CHARS = 80
_ACK_PREFIX = "Đã ghi nhận"
_FACTS_PREFIX = "Facts: "
_EARLIER_PREFIX = "Earlier:"


def _parse_summary(summary: str) -> tuple[dict[str, str], list[str]]:
    facts: dict[str, str] = {}
    snippets: list[str] = []
    for line in (summary or "").splitlines():
        if line.startswith(_FACTS_PREFIX):
            for chunk in line[len(_FACTS_PREFIX):].split(" | "):
                key, sep, value = chunk.partition("=")
                if sep and key.strip() in PROFILE_FIELDS:
                    facts[key.strip()] = value.strip()
        elif line.startswith("- "):
            snippets.append(line[2:])
    return facts, snippets


def summary_facts(summary: str) -> dict[str, str]:
    return _parse_summary(summary)[0]


def _snippet(role: str, content: str) -> str:
    sentences = split_sentences(content)
    text = sentences[0] if sentences else normalize_text(content)
    if len(text) > _SNIPPET_CHARS:
        text = text[:_SNIPPET_CHARS].rstrip() + "…"
    return f"{role}: {text}"


def summarize_messages(messages: list[dict[str, str]], max_items: int = 6) -> str:
    """Tóm tắt heuristic, có giới hạn kích thước.

    - `Facts:` fact ổn định trích từ message user (kế thừa từ summary cũ nếu có message role
      `summary` ở đầu danh sách) — không bị cắt khi nén nhiều lần.
    - `Earlier:` tối đa `max_items` snippet ngắn (câu đầu, ≤80 ký tự) của các message gần nhất.
    """

    facts: dict[str, str] = {}
    snippets: list[str] = []
    for message in messages:
        role = message.get("role", "")
        content = message.get("content", "")
        if role == "summary":
            old_facts, old_snippets = _parse_summary(content)
            facts = merge_profile(facts, old_facts)
            snippets.extend(old_snippets)
            continue
        if role == "user":
            facts = merge_profile(facts, extract_profile_updates(content, SUMMARY_MIN_CONFIDENCE))
        if role == "assistant" and content.startswith(_ACK_PREFIX):
            continue  # câu xác nhận không mang thông tin, không tốn chỗ trong summary
        if content.strip():
            snippets.append(_snippet(role, content))
    lines = []
    if facts:
        lines.append(_FACTS_PREFIX + " | ".join(f"{key}={facts[key]}" for key in PROFILE_FIELDS if key in facts))
    kept = snippets[-max_items:] if max_items > 0 else []
    if kept:
        lines.append(_EARLIER_PREFIX)
        lines.extend(f"- {item}" for item in kept)
    return "\n".join(lines)


@dataclass
class CompactMemoryManager:
    """Compact memory cho thread dài: giữ nguyên `keep_messages` message gần nhất, nén phần cũ."""

    threshold_tokens: int
    keep_messages: int
    state: dict[str, dict[str, object]] = field(default_factory=dict)
    summary_items: int = 6

    def _thread(self, thread_id: str) -> dict[str, object]:
        return self.state.setdefault(thread_id, {"messages": [], "summary": "", "compactions": 0})

    def context_tokens(self, thread_id: str) -> int:
        ctx = self.context(thread_id)
        return estimate_tokens(ctx["summary"]) + sum(estimate_tokens(m["content"]) for m in ctx["messages"])

    def append(self, thread_id: str, role: str, content: str) -> None:
        thread = self._thread(thread_id)
        thread["messages"].append({"role": role, "content": content})
        self._maybe_compact(thread_id)

    def _maybe_compact(self, thread_id: str) -> None:
        thread = self._thread(thread_id)
        messages: list[dict[str, str]] = thread["messages"]
        keep = max(0, int(self.keep_messages))
        if self.context_tokens(thread_id) <= self.threshold_tokens or len(messages) <= keep:
            return
        split = len(messages) - keep
        old, recent = messages[:split], messages[split:]
        prior = [{"role": "summary", "content": thread["summary"]}] if thread["summary"] else []
        thread["summary"] = summarize_messages(prior + old, max_items=self.summary_items)
        thread["messages"] = recent
        thread["compactions"] = int(thread["compactions"]) + 1

    def context(self, thread_id: str) -> dict[str, object]:
        thread = self.state.get(thread_id)
        if thread is None:
            return {"messages": [], "summary": "", "compactions": 0}
        return {
            "messages": [dict(message) for message in thread["messages"]],
            "summary": str(thread["summary"]),
            "compactions": int(thread["compactions"]),
        }

    def compaction_count(self, thread_id: str) -> int:
        thread = self.state.get(thread_id)
        return int(thread["compactions"]) if thread else 0
