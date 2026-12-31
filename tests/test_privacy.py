"""敏感字段与自由文本脱敏测试。"""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from advisor_match.guards.sensitive import (
    assert_no_sensitive_fields,
    find_sensitive_text,
    redact_sensitive_text,
)


class NestedSensitive(BaseModel):
    phone_number: str


class DictWrapper(BaseModel):
    payload: dict


def test_assert_no_sensitive_fields_catches_variants() -> None:
    with pytest.raises(ValueError, match="phone_number"):
        assert_no_sensitive_fields(NestedSensitive(phone_number="13800138000"))
    with pytest.raises(ValueError, match="email"):
        assert_no_sensitive_fields(DictWrapper(payload={"email": "a@example.com"}))


def test_redacts_labeled_private_fields_but_keeps_applicant_info() -> None:
    text = (
        "姓名：韩宇轩\n"
        "性别：女\n"
        "籍贯：江苏\n"
        "学校：清华大学\n"
        "GPA：3.9\n"
        "身份证号：110101199001011234\n"
        "电话：13800138000\n"
        "邮箱：han@example.com\n"
        "家庭住址：北京市海淀区示例路 1 号\n"
        "病历：曾患哮喘，长期用药\n"
        "完成信息检索方向的课程项目"
    )
    cleaned, hits = redact_sensitive_text(text)

    for value in ("韩宇轩", "女", "江苏", "清华大学", "3.9", "han@example.com"):
        assert value in cleaned
    for value in (
        "110101199001011234",
        "13800138000",
        "北京市海淀区示例路 1 号",
        "曾患哮喘",
        "长期用药",
    ):
        assert value not in cleaned
    assert "完成信息检索方向的课程项目" in cleaned
    assert len(hits) >= 4


def test_redacts_unlabeled_id_and_address_but_keeps_school_and_email() -> None:
    text = "我在清华大学计算机系读书，身份证 110101199001011234，邮箱 a@b.com，家住北京市海淀区示例路 1 号。"
    cleaned, hits = redact_sensitive_text(text)

    assert "清华大学" in cleaned
    assert "a@b.com" in cleaned
    assert "110101199001011234" not in cleaned
    assert "海淀区示例路" not in cleaned
    assert "[证件号已移除]" in cleaned
    assert len(hits) >= 2


def test_redacts_medical_info_but_not_medical_research() -> None:
    text = "健康状况：良好\n我确诊过哮喘，需要长期用药。\n曾参与癌症影像分割研究。"
    cleaned, hits = redact_sensitive_text(text)

    assert "健康状况" not in cleaned
    assert "确诊过哮喘" not in cleaned
    assert "癌症影像分割研究" in cleaned
    assert hits


def test_keeps_credit_average_label() -> None:
    cleaned, hits = redact_sensitive_text("学分绩：3.85\n完成信息检索方向的课程项目")

    assert "学分绩" in cleaned
    assert "3.85" in cleaned
    assert hits == []


def test_does_not_mask_university_student_phrase() -> None:
    cleaned, _ = redact_sensitive_text("全国大学生计算机设计大赛 二等奖")
    assert "全国大学生计算机设计大赛" in cleaned


def test_normal_project_text_is_not_redacted() -> None:
    assert find_sensitive_text("完成信息检索与多模态学习的课程项目") == []


def test_plain_text_phone_line_without_colon_is_cleaned() -> None:
    text = "周沐\n电话 13800000002\n邮箱 zhoumu@example.com\n完成分布式存储项目"
    cleaned, _ = redact_sensitive_text(text)

    assert "13800000002" not in cleaned
    assert "[电话已移除]" not in cleaned
    assert "zhoumu@example.com" in cleaned
    assert "完成分布式存储项目" in cleaned