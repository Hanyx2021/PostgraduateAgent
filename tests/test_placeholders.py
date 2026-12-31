"""模型输入占位符测试：本地保留真实值，模型只看到占位符与脱敏后文本。"""

from __future__ import annotations

from advisor_match.guards.placeholders import (
    PlaceholderVault,
    build_vault,
    mask_model_text,
)


def test_build_vault_collects_name_email_and_academic_values() -> None:
    text = (
        "姓名：韩宇轩\n"
        "邮箱：han@example.com\n"
        "学校：清华大学\n"
        "GPA：3.9/4.0\n"
        "学分绩：92.4/100\n"
    )
    vault = build_vault(text, name="韩宇轩")

    assert vault.values["[姓名]"] == "韩宇轩"
    assert vault.values["[邮箱]"] == "han@example.com"
    assert "3.9/4.0" in vault.values.values()
    assert "92.4/100" in vault.values.values()


def test_mask_model_text_removes_demographics_and_uses_placeholders() -> None:
    text = (
        "姓名：韩宇轩\n"
        "性别：女\n"
        "籍贯：江苏\n"
        "民族：汉族\n"
        "政治面貌：中共党员\n"
        "学校：清华大学\n"
        "邮箱：han@example.com\n"
        "GPA：3.9/4.0\n"
        "电话：13800138000\n"
        "完成信息检索方向的课程项目"
    )
    vault = build_vault(text, name="韩宇轩")
    masked, hits = mask_model_text(text, vault)

    assert "姓名：[姓名]" in masked
    assert "邮箱：[邮箱]" in masked
    assert "[学分绩]" in masked
    assert "清华大学" in masked
    assert "完成信息检索方向的课程项目" in masked
    for hidden in ("韩宇轩", "han@example.com", "3.9", "女", "江苏", "汉族", "中共党员", "13800138000"):
        assert hidden not in masked
    assert hits


def test_restore_puts_local_values_back() -> None:
    vault = PlaceholderVault({"[姓名]": "韩宇轩", "[邮箱]": "han@example.com"})
    restored = vault.restore("我是[姓名]，邮箱是[邮箱]。")
    assert restored == "我是韩宇轩，邮箱是han@example.com。"


def test_vault_round_trip_for_session_state() -> None:
    vault = build_vault("GPA：3.9\n邮箱：a@b.com")
    clone = PlaceholderVault.from_dict(vault.to_dict())
    assert clone.values == vault.values


def test_academic_ranking_is_masked() -> None:
    vault = build_vault("年级排名：1/197\n成绩排名：5/180")
    masked, _ = vault.mask("年级排名：1/197\n成绩排名：5/180")
    assert "1/197" not in masked
    assert "5/180" not in masked
    assert vault.restore(masked) == "年级排名：1/197\n成绩排名：5/180"


def test_english_full_name_is_masked_as_a_whole() -> None:
    text = "Alex Chen Phone: +86 138 0000 0004 Email: alex.chen@example.com"
    vault = build_vault(text, name="Alex Chen")
    masked, _ = mask_model_text(text, vault)
    assert "[姓名]" in masked
    assert "Alex" not in masked
    assert "Chen" not in masked
    assert "[邮箱]" in masked


def test_english_demographics_and_address_removed_but_email_kept() -> None:
    text = (
        "Name: Alex Chen\n"
        "Gender: Male\n"
        "Nationality: China\n"
        "Email Address: alex.chen@example.com\n"
        "Address: 123 Main St\n"
        "Built a vision model for object detection"
    )
    vault = build_vault(text, name="Alex Chen")
    masked, _ = mask_model_text(text, vault)

    assert "[邮箱]" in masked
    assert "[姓名]" in masked
    assert "Built a vision model" in masked
    for hidden in ("alex.chen@example.com", "Male", "China", "123 Main St"):
        assert hidden not in masked
