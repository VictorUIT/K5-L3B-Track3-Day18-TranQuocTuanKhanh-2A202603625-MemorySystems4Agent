from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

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

# Field tích luỹ (gộp giá trị mới với cũ, có giới hạn); các field khác ghi đè (correction).
ACCUMULATING_FIELDS = {"interests": 8, "response_style": 3}
_FIELD_SEPARATOR = {"interests": ", ", "response_style": " | "}


# ---------------------------------------------------------------------------
# Token estimator
# ---------------------------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """Ước lượng token xác định: ~4 ký tự / token sau khi bỏ khoảng trắng đầu/cuối.

    Văn bản rỗng (hoặc chỉ có khoảng trắng) = 0; văn bản khác rỗng luôn >= 1.
    Đây là phép xấp xỉ dùng chung cho cả hai agent, không phải tokenizer của model thật.
    """

    stripped = (text or "").strip()
    if not stripped:
        return 0
    return max(1, math.ceil(len(stripped) / 4))


# ---------------------------------------------------------------------------
# Persistent profile store (User.md)
# ---------------------------------------------------------------------------

_SAFE_USER_ID = re.compile(r"^[a-z0-9_-]{1,64}$")
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}
_FACT_LINE = re.compile(r"^- (\w+): (.*)$")
PROFILE_HEADER = "# User.md\n\n"


@dataclass
class UserProfileStore:
    """Persistent storage: mỗi user một file `<root_dir>/<user>/User.md`.

    - ID chỉ gồm chữ thường/số/`_`/`-` được dùng nguyên văn làm tên thư mục.
    - ID khác (chữ hoa, Unicode, `..`, `/`, `\\`, `:`...) được chuẩn hoá thành slug an toàn
      + 8 ký tự hash của ID gốc: không thoát khỏi root và hai ID khác nhau không dùng chung
      file (kể cả trên hệ thống file không phân biệt hoa/thường như Windows).
    """

    root_dir: Path

    def __post_init__(self) -> None:
        self.root_dir = Path(self.root_dir)

    # -- paths -------------------------------------------------------------
    def _dir_name(self, user_id: str) -> str:
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("user_id must be a non-empty string")
        if _SAFE_USER_ID.match(user_id) and user_id not in _WINDOWS_RESERVED:
            return user_id
        slug = re.sub(r"[^a-z0-9_-]+", "_", user_id.casefold()).strip("_-")[:40] or "user"
        digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:8]
        return f"{slug}-{digest}"

    def path_for(self, user_id: str) -> Path:
        root = self.root_dir.resolve()
        path = (root / self._dir_name(user_id) / "User.md").resolve()
        if not path.is_relative_to(root):  # phòng thủ lớp hai
            raise ValueError(f"Unsafe user id: {user_id!r}")
        return path

    # -- raw CRUD ----------------------------------------------------------
    def read_text(self, user_id: str) -> str:
        path = self.path_for(user_id)
        if not path.exists():
            return ""
        with path.open("r", encoding="utf-8", newline="") as handle:
            return handle.read()

    def write_text(self, user_id: str, content: str) -> Path:
        path = self.path_for(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        # newline="" để không đổi \n thành \r\n trên Windows (file_size phải khớp byte UTF-8).
        with path.open("w", encoding="utf-8", newline="") as handle:
            handle.write(content)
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
        return path.stat().st_size if path.exists() else 0

    # -- structured helpers --------------------------------------------------
    def facts(self, user_id: str) -> dict[str, str]:
        """Đọc các dòng `- key: value` trong User.md thành dict."""

        return parse_profile(self.read_text(user_id))

    def upsert_fact(self, user_id: str, key: str, value: str) -> bool:
        """Ghi/ghi đè một fact; trả True nếu file thay đổi."""

        facts = self.facts(user_id)
        value = _clean_value(value)
        if not value or facts.get(key) == value:
            return False
        facts[key] = value
        self.write_text(user_id, render_profile(facts))
        return True

    def apply_updates(self, user_id: str, updates: dict[str, str]) -> bool:
        """Gộp kết quả `extract_profile_updates` vào hồ sơ theo chính sách từng field."""

        if not updates:
            return False
        facts = self.facts(user_id)
        merged = merge_facts(facts, updates)
        if merged == facts and self.path_for(user_id).exists():
            return False
        self.write_text(user_id, render_profile(merged))
        return True


def _clean_value(value: str) -> str:
    return normalize_text(str(value)).strip(" .,;:")


def parse_profile(text: str) -> dict[str, str]:
    facts: dict[str, str] = {}
    for line in (text or "").splitlines():
        match = _FACT_LINE.match(line.strip())
        if match:
            facts[match.group(1)] = match.group(2).strip()
    return facts


def render_profile(facts: dict[str, str]) -> str:
    ordered = [k for k in PROFILE_FIELDS if k in facts] + sorted(k for k in facts if k not in PROFILE_FIELDS)
    lines = [f"- {key}: {_clean_value(facts[key])}" for key in ordered if _clean_value(facts[key])]
    return PROFILE_HEADER + "\n".join(lines) + ("\n" if lines else "")


def merge_facts(old: dict[str, str], updates: dict[str, str]) -> dict[str, str]:
    """Field thường: giá trị mới ghi đè (correction). Field tích luỹ: gộp, bỏ trùng, giới hạn."""

    merged = dict(old)
    for key, raw in updates.items():
        value = _clean_value(raw)
        if not value:
            continue
        if key in ACCUMULATING_FIELDS and merged.get(key):
            sep = _FIELD_SEPARATOR[key]
            items = [x for x in value.split(sep) if x] + [x for x in merged[key].split(sep) if x]
            unique: list[str] = []
            for item in items:
                folded = item.casefold()
                if not any(folded == u.casefold() or folded in u.casefold() for u in unique):
                    unique.append(item)
            merged[key] = sep.join(unique[: ACCUMULATING_FIELDS[key]])
        else:
            merged[key] = value
    return merged


# ---------------------------------------------------------------------------
# Fact extraction
# ---------------------------------------------------------------------------

_QUESTION_END = re.compile(
    r"(\?|\b(là gì|gì|ở đâu|đâu|nào|ai|bao nhiêu|thế nào|không|chưa|phải không)\s*[.!]*)$", re.IGNORECASE
)
_QUESTION_START = re.compile(r"^(bạn (có )?(thể )?(nhắc|biết|nhớ lại|thử nhớ lại|cho mình biết))", re.IGNORECASE)
_CONDITIONAL = re.compile(r"^(nếu|giả sử|lỡ)\b", re.IGNORECASE)

_NAME_PATTERNS = (
    re.compile(r"(?:mình|tôi|em|tớ)\s+tên\s+là\s+(.+)", re.IGNORECASE),
    re.compile(r"tên\s+(?:của\s+)?(?:mình|tôi|em|tớ)\s+(?:là|vẫn là)\s+(.+)", re.IGNORECASE),
)
_ROLE = re.compile(
    r"(?<![\w-])((?:[A-Za-z][A-Za-z0-9/+.-]*\s+){0,2}(?:engineer|manager|developer|scientist|designer|analyst|researcher|architect))(?![\w-])",
    re.IGNORECASE,
)
_RESIDENCE_CUE = re.compile(r"(?<!\w)(ở|sống|nơi ở|chuyển)(?!\w)", re.IGNORECASE)
_DRINK = re.compile(r"đồ uống (?:yêu thích|ruột)(?: của (?:mình|tôi|em))?\s+(?:vẫn\s+)?là\s+(.+)", re.IGNORECASE)
_FOOD = re.compile(r"món (?:ăn )?(?:yêu thích|ruột)(?: của (?:mình|tôi|em))?\s+(?:vẫn\s+)?là\s+(.+)", re.IGNORECASE)
_PET = re.compile(r"nuôi\s+(?:một\s+|1\s+)?(?:bé|con|chú|em)?\s*([\wÀ-ỹ-]+)(?:\s+tên\s+([\wÀ-ỹ]+))?", re.IGNORECASE)
_LIKE = re.compile(r"(?:^|:\s*|(?<!\w)thì\s+)(?:mình|tôi|em)\s+(?:vẫn\s+|còn\s+|rất\s+|cũng\s+|đang\s+)*(?:thích|quan tâm(?:\s+nhiều)?(?:\s+(?:đến|tới|về))?)\s+(.+)", re.IGNORECASE)
_DRINK_WORDS = re.compile(r"^(cà phê|cafe|trà|sinh tố|nước|bia|sữa|matcha)", re.IGNORECASE)
_STYLE_CUES = re.compile(r"ngắn|gọn|bullet|ví dụ|cấu trúc|lan man|chi tiết|trade-off", re.IGNORECASE)

# Dấu hiệu một giá trị trong mệnh đề là cũ/bị phủ định/nhiễu.
_NEGATING_PREFIX = re.compile(
    r"(không còn|không phải|không sống|không ở|đừng|trước đó|lúc đầu|ban đầu|nhắc lại|có nhắc|từng|đùa|hay là)",
    re.IGNORECASE,
)
_NEGATING_SUFFIX = re.compile(
    r"^\s*(chỉ là|không phải|cũng không|là câu đùa|như ví dụ cũ|là thông tin cũ|nữa\b|để (?:họp|công tác|du lịch)|"
    r"(?:\S+\s+){0,3}(?:đi họp|công tác|du lịch))",
    re.IGNORECASE,
)


def _is_question(sentence: str) -> bool:
    return bool(_QUESTION_END.search(sentence) or _QUESTION_START.search(sentence))


def _clause_prefix(sentence: str, start: int) -> str:
    """Phần mệnh đề đứng trước vị trí `start` (cắt ở dấu phẩy/chấm phẩy/hai chấm gần nhất)."""

    before = sentence[:start]
    cut = max(before.rfind(","), before.rfind(";"), before.rfind(":"))
    return before[cut + 1 :]


def _is_negated(sentence: str, start: int, end: int) -> bool:
    prefix = _clause_prefix(sentence, start)
    if _NEGATING_PREFIX.search(prefix) or re.search(r"(?<!\w)từ\s*$", prefix, re.IGNORECASE):
        return True
    return bool(_NEGATING_SUFFIX.match(sentence[end:]))


def _take_capitalized(text: str, limit: int = 4) -> str:
    words: list[str] = []
    for token in text.split():
        core = token.strip(".,;:!?\"'()")
        if not core or not core[0].isupper():
            break
        words.append(core)
        if len(words) >= limit or token[-1] in ".,;:!?":
            break
    return " ".join(words)


def _cut_clause(text: str, max_len: int = 80) -> str:
    text = re.split(r"[.;!?]|,\s*(?:nhưng|còn|và mình|mình)\b|\s+(?:vì|để|nhưng|như cũ)\s", text, maxsplit=1)[0]
    return text.strip(" ,.:")[:max_len].strip()


def _extract_location(sentence: str) -> str | None:
    if not _RESIDENCE_CUE.search(sentence):
        return None
    chosen = None
    for name, start in find_known_locations(sentence):
        end = start + len(name)
        # `find_known_locations` chuẩn hoá chuỗi trước khi tìm; `sentence` đã được chuẩn hoá nên vị trí khớp.
        if not _is_negated(sentence, start, end):
            chosen = name
    return chosen


def _extract_profession(sentence: str) -> str | None:
    joking = re.search(r"đùa", sentence, re.IGNORECASE)
    chosen = None
    for match in _ROLE.finditer(sentence):
        role = match.group(1)
        # bỏ các từ dẫn tiếng Anh không thuộc chức danh (vd: "is", "a")
        while True:
            stripped = re.sub(r"^(?:a|an|the|is|as|sang|la|lam|va|vs|hay)\s+", "", role, flags=re.IGNORECASE)
            if stripped == role:
                break
            role = stripped
        prefix = _clause_prefix(sentence, match.start())
        affirmed = re.search(r"(vẫn là|nghề(?: nghiệp)?(?: hiện tại)?(?: của mình)?(?: thì)?(?: vẫn)? là|nghề)\s*$", prefix, re.IGNORECASE)
        if joking and not affirmed:
            continue
        if not affirmed and _is_negated(sentence, match.start(), match.end()):
            continue
        chosen = role
    return chosen


def _extract_style(sentence: str) -> str | None:
    if re.search(r"không thích câu trả lời", sentence, re.IGNORECASE) and "hãy" not in sentence.casefold():
        return None
    anchor = None
    for cue in ("trả lời", "style", "giải thích"):
        idx = sentence.casefold().rfind(cue)
        if idx >= 0:
            anchor = idx + len(cue)
            break
    if anchor is None:
        return None
    tail = sentence[anchor:]
    if not _STYLE_CUES.search(tail):
        return None
    if "giải thích" in sentence.casefold() and "trả lời" not in sentence.casefold() and not re.search(r"ngắn|bullet", tail, re.IGNORECASE):
        return None
    tail = re.sub(r"^\s*(?:cũng\s+)?(?:vẫn\s+)?(?:giữ nguyên\s*)?[:,]?\s*", "", tail)
    tail = re.split(r"[.;!?]", tail, maxsplit=1)[0]
    tail = tail.strip(" ,:")[:120]
    return tail if len(tail.split()) >= 2 else None


def _extract_likes(sentence: str) -> tuple[list[str], str | None]:
    """Trả (danh sách mối quan tâm, đồ uống nếu có trong danh sách thích)."""

    match = _LIKE.search(sentence)
    if not match or re.search(r"không\s+(?:còn\s+)?thích", sentence, re.IGNORECASE):
        return [], None
    body = match.group(1)
    if re.match(r"(cách|kiểu|style|câu trả lời)", body, re.IGNORECASE):
        return [], None
    body = re.split(r"[.;!?]|\s+(?:vì|để|hơn là|nhưng)\s", body, maxsplit=1)[0]
    items = [x.strip(" ,.") for x in re.split(r",|\s+và\s+", body) if x.strip(" ,.")]
    interests, drink = [], None
    for item in items:
        if re.match(r"(cách|kiểu)\s", item, re.IGNORECASE):
            continue
        if _DRINK_WORDS.match(item):
            drink = drink or item
        elif len(item) <= 40 and len(item.split()) <= 5:
            interests.append(item)
    return interests, drink


def extract_profile_updates(message: str) -> dict[str, str]:
    """Chuyển lời người dùng thành fact ổn định (dict field → giá trị).

    - Bỏ câu hỏi (dấu `?`, kết thúc bằng "gì/đâu/không"..., "Bạn có thể nhắc...").
    - Bỏ câu điều kiện ("Nếu ...") khi trích nơi ở/nghề để tránh lấy giá trị giả định.
    - Correction: chọn giá trị cuối cùng *không bị phủ định* trong câu
      ("không còn ở X, giờ ở Y" → Y; "từ X sang Y" → Y; "trước đó có nhắc X" → bỏ X).
    - Nhiễu: "X chỉ là nơi đi họp", "Y chỉ là câu đùa" → không ghi.
    Câu sau trong cùng message ghi đè câu trước (thông tin mới hơn thắng).
    """

    updates: dict[str, str] = {}
    interests: list[str] = []
    styles: list[str] = []
    for sentence in split_sentences(message):
        if _is_question(sentence):
            continue
        conditional = bool(_CONDITIONAL.match(sentence))

        for pattern in _NAME_PATTERNS:
            found = pattern.search(sentence)
            if found:
                name = _take_capitalized(found.group(1))
                if name:
                    updates["name"] = name
                break

        if not conditional:
            location = _extract_location(sentence)
            if location:
                updates["location"] = location
            profession = _extract_profession(sentence)
            if profession:
                updates["profession"] = profession

        style = _extract_style(sentence)
        if style:
            styles.append(style)

        drink = _DRINK.search(sentence)
        if drink and _cut_clause(drink.group(1)):
            updates["favorite_drink"] = _cut_clause(drink.group(1))
        food = _FOOD.search(sentence)
        if food and _cut_clause(food.group(1)):
            updates["favorite_food"] = _cut_clause(food.group(1))
        pet = _PET.search(sentence)
        if pet and not conditional:
            species, pet_name = pet.group(1), pet.group(2)
            updates["pet"] = f"{species} tên {pet_name}" if pet_name else species

        likes, liked_drink = _extract_likes(sentence)
        interests.extend(likes)
        if liked_drink and "favorite_drink" not in updates:
            updates["favorite_drink"] = _cut_clause(liked_drink)

    if interests:
        updates["interests"] = ", ".join(dict.fromkeys(interests))
    if styles:
        updates["response_style"] = " | ".join(reversed(list(dict.fromkeys(styles))))
    return {k: v for k, v in updates.items() if isinstance(v, str) and v.strip()}


# ---------------------------------------------------------------------------
# Summary + compact memory
# ---------------------------------------------------------------------------

_SUMMARY_FACTS_HEADER = "Facts:"
_SUMMARY_NOTES_HEADER = "Earlier context:"


def _parse_summary(summary: str) -> tuple[dict[str, str], list[str]]:
    facts: dict[str, str] = {}
    notes: list[str] = []
    section = None
    for line in (summary or "").splitlines():
        line = line.strip()
        if line == _SUMMARY_FACTS_HEADER:
            section = "facts"
        elif line == _SUMMARY_NOTES_HEADER:
            section = "notes"
        elif line.startswith("- ") and section == "facts":
            match = _FACT_LINE.match(line)
            if match:
                facts[match.group(1)] = match.group(2)
        elif line.startswith("- ") and section == "notes":
            notes.append(line[2:])
    return facts, notes


def _snippet(text: str, max_words: int = 12) -> str:
    words = normalize_text(text).split()
    return " ".join(words[:max_words]) + (" …" if len(words) > max_words else "")


def summarize_messages(
    messages: list[dict[str, str]], max_items: int = 6, previous_summary: str = ""
) -> str:
    """Tóm tắt heuristic, có giới hạn kích thước, kế thừa summary trước đó.

    - `Facts:` fact ổn định trích từ lời user (qua `extract_profile_updates`), gộp với fact
      của summary cũ theo cùng chính sách correction → fact cũ không mất qua nhiều lần compact.
    - `Earlier context:` tối đa `max_items` ghi chú ngắn (12 từ đầu) của các lượt user gần nhất.
    Kích thước bị chặn bởi số field + `max_items`, nên không phình theo độ dài lịch sử.
    """

    facts, notes = _parse_summary(previous_summary)
    for message in messages:
        if message.get("role") != "user":
            continue
        content = message.get("content", "")
        facts = merge_facts(facts, extract_profile_updates(content))
        snippet = _snippet(content)
        if snippet:
            notes.append(snippet)
    notes = list(dict.fromkeys(notes))[-max_items:] if max_items > 0 else []

    parts: list[str] = []
    if facts:
        parts.append(_SUMMARY_FACTS_HEADER)
        parts.extend(f"- {k}: {v}" for k, v in facts.items())
    if notes:
        parts.append(_SUMMARY_NOTES_HEADER)
        parts.extend(f"- {n}" for n in notes)
    return "\n".join(parts)


@dataclass
class CompactMemoryManager:
    """Compact memory theo thread.

    Sau mỗi `append`: nếu (summary + toàn bộ message) vượt `threshold_tokens` và còn message
    cũ hơn phần recent, chuyển các message cũ vào summary (kế thừa summary trước) và chỉ giữ
    nguyên văn `keep_messages` message gần nhất. Ngưỡng là điều kiện kích hoạt, không phải trần.
    """

    threshold_tokens: int
    keep_messages: int
    state: dict[str, dict[str, object]] = field(default_factory=dict)

    def _thread(self, thread_id: str) -> dict[str, object]:
        if thread_id not in self.state:
            self.state[thread_id] = {"messages": [], "summary": "", "compactions": 0}
        return self.state[thread_id]

    def context_tokens(self, thread_id: str) -> int:
        thread = self.state.get(thread_id)
        if not thread:
            return 0
        total = estimate_tokens(str(thread["summary"]))
        return total + sum(estimate_tokens(m["content"]) for m in thread["messages"])  # type: ignore[index]

    def append(self, thread_id: str, role: str, content: str) -> None:
        thread = self._thread(thread_id)
        messages: list[dict[str, str]] = thread["messages"]  # type: ignore[assignment]
        messages.append({"role": role, "content": content})

        keep = max(0, int(self.keep_messages))
        if self.context_tokens(thread_id) <= self.threshold_tokens or len(messages) <= keep:
            return
        split = len(messages) - keep
        older, recent = messages[:split], messages[split:]
        thread["summary"] = summarize_messages(older, previous_summary=str(thread["summary"]))
        thread["messages"] = recent
        thread["compactions"] = int(thread["compactions"]) + 1  # type: ignore[arg-type]

    def context(self, thread_id: str) -> dict[str, object]:
        thread = self.state.get(thread_id)
        if not thread:
            return {"messages": [], "summary": "", "compactions": 0}
        return {
            "messages": [dict(m) for m in thread["messages"]],  # type: ignore[union-attr]
            "summary": str(thread["summary"]),
            "compactions": int(thread["compactions"]),  # type: ignore[arg-type]
        }

    def compaction_count(self, thread_id: str) -> int:
        thread = self.state.get(thread_id)
        return int(thread["compactions"]) if thread else 0  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Offline response helper (dùng chung cho Baseline và Advanced)
# ---------------------------------------------------------------------------

# (field, regex chủ đề trong câu hỏi). Thứ tự = thứ tự xuất hiện trong câu trả lời.
_TOPIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("name", re.compile(r"tên|là ai|về mình|tóm tắt", re.IGNORECASE)),
    ("profession", re.compile(r"nghề|làm gì|công việc|là ai|về mình|tóm tắt", re.IGNORECASE)),
    ("location", re.compile(r"ở đâu|nơi ở|(?<!\w)sống(?!\w)|đang ở|còn ở|ở\s+(?-i:[A-ZĐ])", re.IGNORECASE)),
    ("response_style", re.compile(r"style|kiểu trả lời|cách trả lời|trả lời như thế nào", re.IGNORECASE)),
    ("interests", re.compile(r"quan tâm|sở thích|thích gì|là ai|tóm tắt", re.IGNORECASE)),
    ("favorite_drink", re.compile(r"đồ uống|uống gì", re.IGNORECASE)),
    ("favorite_food", re.compile(r"món ăn|ăn gì", re.IGNORECASE)),
    ("pet", re.compile(r"nuôi|thú cưng|con gì", re.IGNORECASE)),
)


def requested_fields(message: str) -> list[str]:
    """Các field mà câu hỏi đang hỏi tới (rỗng nếu không phải câu hỏi recall)."""

    text = normalize_text(message)
    asking = _is_question(text) or re.search(r"\b(nhắc lại|nhớ lại|tóm tắt|cho mình biết)\b", text, re.IGNORECASE)
    if not asking:
        return []
    return [name for name, pattern in _TOPIC_PATTERNS if pattern.search(text)]


def compose_offline_response(facts: dict[str, str], message: str) -> str:
    """Câu trả lời xác định: trả lời đúng các field được hỏi từ `facts`, chỉ giá trị hiện tại."""

    fields = requested_fields(message)
    if not fields:
        return "Đã ghi nhận."
    known = [f"{PROFILE_FIELDS[f]}: {facts[f]}" for f in fields if facts.get(f)]
    missing = [PROFILE_FIELDS[f].lower() for f in fields if not facts.get(f)]
    parts = []
    if known:
        parts.append("; ".join(known) + ".")
    if missing:
        parts.append("Mình chưa có thông tin về " + ", ".join(missing) + ".")
    return " ".join(parts)
