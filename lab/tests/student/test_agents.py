from __future__ import annotations

import unicodedata
from dataclasses import replace
from pathlib import Path

import pytest

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import CompactMemoryManager, UserProfileStore, estimate_tokens, extract_profile_updates


def make_config(tmp_path: Path):
    """Config cô lập: state nằm trong tmp_path, ngưỡng compact thấp để nén xảy ra sớm."""

    config = load_config(tmp_path)
    return replace(
        config,
        state_dir=tmp_path / "state",
        compact_threshold_tokens=120,
        compact_keep_messages=2,
    )


def norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


# ---------------------------------------------------------------------------
# Bốn test cốt lõi
# ---------------------------------------------------------------------------


def test_user_markdown_read_write_edit(tmp_path: Path) -> None:
    store = UserProfileStore(make_config(tmp_path).state_dir / "profiles")

    # Chưa có file: đọc trả chuỗi rỗng, kích thước 0, không tạo file khi chỉ đọc.
    assert store.read_text("minh") == ""
    assert store.file_size("minh") == 0
    assert not store.path_for("minh").exists()

    # Ghi rồi đọc lại bằng một instance mới (dữ liệu nằm trên đĩa, không phải RAM).
    path = store.write_text("minh", "- location: Cần Thơ\n- note: Cần Thơ mùa nước nổi\n")
    assert path == store.path_for("minh") and path.name == "User.md"
    reopened = UserProfileStore(store.root_dir)
    assert reopened.read_text("minh") == "- location: Cần Thơ\n- note: Cần Thơ mùa nước nổi\n"

    # Edit chỉ thay lần xuất hiện ĐẦU TIÊN; chuỗi không có trả False và không đổi file.
    assert reopened.edit_text("minh", "Cần Thơ", "Vũng Tàu") is True
    assert reopened.read_text("minh") == "- location: Vũng Tàu\n- note: Cần Thơ mùa nước nổi\n"
    assert reopened.edit_text("minh", "Phú Quốc", "x") is False
    assert reopened.read_text("minh") == "- location: Vũng Tàu\n- note: Cần Thơ mùa nước nổi\n"

    # Kích thước = số byte UTF-8 (không bị đổi \n thành \r\n trên Windows).
    assert reopened.file_size("minh") == len(reopened.read_text("minh").encode("utf-8"))

    # Fact có cấu trúc: correction ghi đè, user khác không bị ảnh hưởng.
    reopened.apply_updates("an", {"location": "Đà Lạt"})
    reopened.apply_updates("an", {"location": "Quy Nhơn"})
    assert reopened.facts("an")["location"] == "Quy Nhơn"
    assert "Đà Lạt" not in reopened.read_text("an")
    assert "Vũng Tàu" in reopened.read_text("minh")


def test_compact_trigger(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    manager = CompactMemoryManager(config.compact_threshold_tokens, config.compact_keep_messages)

    manager.append("long", "user", "Mình tên là Hoàng Yến.")
    manager.append("long", "user", "Mình đang sống ở Vũng Tàu.")
    assert manager.compaction_count("long") == 0  # chưa vượt ngưỡng: không nén

    filler = [f"Nhật ký sprint số {i}: " + "cập nhật pipeline, review PR, sửa test flaky. " * 8 for i in range(12)]
    for text in filler:
        manager.append("long", "user", text)

    ctx = manager.context("long")
    # Có nén thật, counter khớp context.
    assert manager.compaction_count("long") >= 2
    assert ctx["compactions"] == manager.compaction_count("long")
    # Recent messages được giữ NGUYÊN VĂN và đúng thứ tự.
    assert ctx["messages"] == [{"role": "user", "content": t} for t in filler[-2:]]
    # Summary kế thừa fact cũ qua nhiều lần nén (không chỉ tóm tắt lần nén cuối).
    assert "hoàng yến" in norm(ctx["summary"]) and "vũng tàu" in norm(ctx["summary"])
    # Summary ngắn hơn hẳn phần lịch sử bị thay thế (không chép nguyên văn).
    replaced = ["Mình tên là Hoàng Yến.", "Mình đang sống ở Vũng Tàu.", *filler[:-2]]
    assert estimate_tokens(ctx["summary"]) < sum(estimate_tokens(t) for t in replaced) / 3

    # Thread khác độc lập hoàn toàn.
    manager.append("other", "user", "xin chào")
    assert manager.compaction_count("other") == 0
    assert manager.context("other") == {"messages": [{"role": "user", "content": "xin chào"}], "summary": "", "compactions": 0}


def test_cross_session_recall(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    advanced = AdvancedAgent(config, force_offline=True)
    baseline = BaselineAgent(config, force_offline=True)
    intro = "Chào bạn, mình tên là Hoàng Yến. Mình đang sống ở Cần Thơ và làm data engineer."
    correction = "Mình không còn ở Cần Thơ nữa, giờ mình chuyển sang sống ở Quy Nhơn."
    noise = "Hải Phòng chỉ là nơi đi họp tuần này thôi."
    for message in (intro, correction, noise, "Mình có còn ở Cần Thơ không?"):
        advanced.reply("yen", "s1", message)
        baseline.reply("yen", "s1", message)

    # Baseline: nhớ trong cùng thread, quên ở thread mới, không tạo file hồ sơ.
    assert "hoàng yến" in norm(baseline.reply("yen", "s1", "Mình tên gì?")["response"])
    assert "hoàng yến" not in norm(baseline.reply("yen", "s2", "Mình tên gì?")["response"])
    assert baseline.memory_file_size("yen") == 0

    # Advanced: instance MỚI + thread MỚI vẫn nhớ, và chỉ nêu giá trị hiện tại.
    restarted = AdvancedAgent(config, force_offline=True)
    answer = norm(restarted.reply("yen", "fresh", "Tên mình là gì, mình đang ở đâu và làm nghề gì?")["response"])
    assert "hoàng yến" in answer and "quy nhơn" in answer and "data engineer" in answer
    assert "cần thơ" not in answer and "hải phòng" not in answer
    assert restarted.memory_file_size("yen") > 0

    # User khác dùng cùng tên thread không thấy hồ sơ hay lịch sử của "yen".
    other = norm(restarted.reply("khoa", "fresh", "Mình tên gì?")["response"])
    assert "hoàng yến" not in other


def test_compact_reduces_prompt_load_on_long_thread(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    baseline = BaselineAgent(config, force_offline=True)
    advanced = AdvancedAgent(config, force_offline=True)
    advanced.reply("reader", "long", "Mình tên là Hoàng Yến.")
    baseline.reply("reader", "long", "Mình tên là Hoàng Yến.")
    for i in range(30):
        text = f"Đoạn tin dài số {i}: " + "bối cảnh vận hành hệ thống, số liệu và nhận xét. " * 8
        baseline.reply("reader", "long", text)
        advanced.reply("reader", "long", text)

    base_load = baseline.prompt_token_usage("long")
    adv_load = advanced.prompt_token_usage("long")
    assert advanced.compaction_count("long") > 0 and baseline.compaction_count("long") == 0
    assert 0 < adv_load < base_load / 2  # nén giảm hơn một nửa prompt load ở thread dài
    # Agent tokens (user + assistant) không phụ thuộc nén: cùng input nên cùng bậc.
    assert advanced.token_usage("long") > 0 and baseline.token_usage("long") > 0
    # Giảm prompt không được làm mất fact: vẫn trả lời đúng trong chính thread dài.
    assert "hoàng yến" in norm(advanced.reply("reader", "long", "Mình tên gì?")["response"])


# ---------------------------------------------------------------------------
# Ca bổ sung ngoài dataset
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message,field,expected,forbidden",
    [
        ("Product designer chỉ là câu đùa thôi, nghề của mình vẫn là data engineer.", "profession", "data engineer", "designer"),
        ("Mình không còn làm data analyst nữa, giờ chuyển sang ML engineer.", "profession", "ML engineer", "analyst"),
        ("Bạn nhớ là nơi ở đã cập nhật từ Hà Nội sang Đà Lạt nhé.", "location", "Đà Lạt", "Hà Nội"),
        ("Mình đang ở Đà Lạt, dù trước đó có nhắc Vinh.", "location", "Đà Lạt", "Vinh"),
    ],
)
def test_extraction_correction_and_noise_outside_dataset(message, field, expected, forbidden) -> None:
    facts = extract_profile_updates(message)
    assert facts.get(field) == expected
    assert forbidden.casefold() not in norm(" ".join(facts.values()))


@pytest.mark.parametrize(
    "message",
    [
        "Mình có sống ở Huế không?",
        "Nghề hiện tại của mình là gì?",
        "Hà Nội chỉ là nơi đi công tác.",
        "Hải Phòng chỉ là nơi đi họp, mình không sống ở đó.",
        "Mình ở Bắc Ninh để họp hai ngày.",
        "Nếu mình chuyển ra Hà Nội thì sao",
    ],
)
def test_questions_noise_and_hypotheticals_are_not_stored(message) -> None:
    facts = extract_profile_updates(message)
    assert "location" not in facts and "profession" not in facts


def test_nfd_input_is_normalized() -> None:
    nfd = unicodedata.normalize("NFD", "Mình đang sống ở Huế.")
    assert extract_profile_updates(nfd).get("location") == "Huế"


@pytest.mark.parametrize("user", ["../escape", "..\\escape", "/abs/path", "C:/x", "Nam:Anh", "CON", "người dùng"])
def test_unsafe_user_ids_stay_inside_root_and_do_not_collide(tmp_path: Path, user: str) -> None:
    store = UserProfileStore(tmp_path / "profiles")
    path = store.path_for(user)
    assert path.resolve().is_relative_to(store.root_dir.resolve())
    store.write_text(user, "x")
    assert store.read_text(user) == "x"
    assert store.read_text(user.lower() + "_") == ""  # ID khác không đọc được file này


def test_case_variant_ids_do_not_share_profile(tmp_path: Path) -> None:
    store = UserProfileStore(tmp_path / "profiles")
    store.write_text("usera", "thường")
    store.write_text("UserA", "hoa")
    assert store.path_for("usera") != store.path_for("UserA")
    assert store.read_text("usera") == "thường" and store.read_text("UserA") == "hoa"
