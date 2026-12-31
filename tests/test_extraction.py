"""模型整理台账的测试：证据校验、脱敏、兜底。"""

from __future__ import annotations

import json

from advisor_match.product.extraction import extract_records

RESUME = """韩宇轩
邮箱：han@example.com
电话：13800138000
教育背景
完成多模态检索增强生成的课程项目
以二作身份发表 ACL Findings 2025 论文
"""


class FakeLLM:
    def __init__(self, response: str) -> None:
        self.response = response
        self.user = ""

    def complete(self, *, system: str, user: str, temperature: float = 0.0) -> str:
        self.user = user
        return self.response


def response(records: list[dict], *, directions: list[str] | None = None) -> str:
    return json.dumps(
        {"directions": directions or [], "records": records}, ensure_ascii=False
    )


def test_keeps_grounded_records_and_drops_fabricated_quote() -> None:
    llm = FakeLLM(
        response(
            [
                {
                    "kind": "course_project",
                    "statement": "完成多模态检索增强生成的课程项目",
                    "status": None,
                    "locator": "第5行",
                    "quote": "完成多模态检索增强生成的课程项目",
                },
                {
                    "kind": "paper",
                    "statement": "以二作身份发表 ACL Findings 2025 论文",
                    "status": "published",
                    "locator": "第6行",
                    "quote": "以二作身份发表 ACL Findings 2025 论文",
                },
                {
                    "kind": "skill",
                    "statement": "编造的技能",
                    "status": None,
                    "locator": "无",
                    "quote": "原文中不存在这句话",
                },
            ]
        )
    )
    result = extract_records(RESUME, llm)

    assert [record.id for record in result.records] == ["L-0001", "L-0002"]
    assert result.records[1].status == "published"
    assert all(record.evidence for record in result.records)
    assert any("引文在原文中找不到" in warning for warning in result.warnings)


def test_returns_suggested_directions() -> None:
    llm = FakeLLM(
        response(
            [
                {
                    "kind": "course_project",
                    "statement": "完成多模态检索增强生成的课程项目",
                    "status": None,
                    "locator": "第5行",
                    "quote": "完成多模态检索增强生成的课程项目",
                }
            ],
            directions=["信息检索", "多模态学习"],
        )
    )
    result = extract_records(RESUME, llm)
    assert result.directions == ["信息检索", "多模态学习"]


def test_redacts_phone_and_uses_placeholders_before_sending() -> None:
    llm = FakeLLM(response([]))
    extract_records(RESUME, llm)

    assert "[姓名]" in llm.user
    assert "[邮箱]" in llm.user
    assert "han@example.com" not in llm.user
    assert "13800138000" not in llm.user
    assert "韩宇轩" not in llm.user


def test_model_input_keeps_school_but_masks_applicant_info() -> None:
    text = (
        "姓名：韩宇轩\n"
        "性别：女\n"
        "籍贯：江苏\n"
        "学校：清华大学\n"
        "GPA：3.9\n"
        "身份证号：110101199001011234\n"
        "家庭住址：北京市海淀区示例路 1 号\n"
        "病历：曾患哮喘，长期用药\n"
        "电话：13800138000\n"
        "完成多模态检索增强生成的课程项目"
    )
    llm = FakeLLM(response([]))

    extract_records(text, llm)

    assert "[姓名]" in llm.user
    assert "[学分绩]" in llm.user
    assert "清华大学" in llm.user
    # 标签（GPA）保留给模型理解上下文，具体数值 3.9 被占位符替换
    assert "GPA" in llm.user
    for value in (
        "韩宇轩",
        "女",
        "江苏",
        "3.9",
        "110101199001011234",
        "北京市海淀区示例路 1 号",
        "曾患哮喘",
        "13800138000",
    ):
        assert value not in llm.user
    assert "多模态检索增强生成" in llm.user


def test_extraction_restores_placeholders_before_grounding() -> None:
    llm = FakeLLM(
        response(
            [
                {
                    "kind": "other",
                    "statement": "[姓名]的联系邮箱是 [邮箱]",
                    "status": None,
                    "locator": "页尾",
                    "quote": "[姓名]",
                }
            ]
        )
    )
    result = extract_records(RESUME, llm)

    assert "[姓名]" in llm.user
    assert "韩宇轩" not in llm.user
    assert result.records[0].statement == "韩宇轩的联系邮箱是 han@example.com"
    assert result.records[0].evidence[0].quote == "韩宇轩"


def test_academic_record_is_appended_from_local_text() -> None:
    text = (
        "韩宇轩\n"
        "清华大学 计算机科学与技术系 本科\n"
        "GPA 4.0/4.0　　年级排名 1/197\n"
        "完成多模态检索增强生成的课程项目\n"
    )
    result = extract_records(text, FakeLLM(response([])))

    academic = [record for record in result.records if record.kind == "education"]
    assert academic
    assert "GPA 4.0/4.0" in academic[-1].statement
    assert "年级排名 1/197" in academic[-1].statement
    assert academic[-1].evidence[0].quote


def test_academic_record_not_duplicated_when_statement_already_has_gpa() -> None:
    text = "王鹏杰\nGPA: 3.96/4.00\n完成课程项目\n"
    llm = FakeLLM(
        response(
            [
                {
                    "kind": "education",
                    "statement": "清华大学计算机科学与金融本科，GPA 3.96/4.00。",
                    "status": None,
                    "locator": "教育背景",
                    "quote": "GPA: 3.96/4.00",
                }
            ]
        )
    )
    result = extract_records(text, llm)

    education = [record for record in result.records if record.kind == "education"]
    assert len(education) == 1
    assert education[0].statement.count("3.96") == 1


def test_academic_record_is_placed_next_to_education() -> None:
    text = (
        "韩宇轩\n"
        "清华大学 计算机科学与技术系 本科\n"
        "GPA 4.0/4.0　　年级排名 1/197\n"
        "完成多模态检索增强生成的课程项目\n"
    )
    llm = FakeLLM(
        response(
            [
                {
                    "kind": "education",
                    "statement": "本科就读于清华大学计算机科学与技术系。",
                    "status": None,
                    "locator": "教育背景",
                    "quote": "清华大学 计算机科学与技术系 本科",
                },
                {
                    "kind": "course_project",
                    "statement": "完成多模态检索增强生成的课程项目",
                    "status": None,
                    "locator": "项目",
                    "quote": "完成多模态检索增强生成的课程项目",
                },
            ]
        )
    )
    result = extract_records(text, llm)

    assert [record.kind for record in result.records] == [
        "education",
        "education",
        "course_project",
    ]
    assert "GPA 4.0/4.0" in result.records[1].statement
    assert [record.id for record in result.records] == ["L-0001", "L-0002", "L-0003"]


def test_academic_record_appended_even_when_only_quote_contains_gpa() -> None:
    text = "韩宇轩\n本科：清华大学计算机系 2021.9-2025.6 GPA：3.93 年级排名：22/178\n完成课程项目\n"
    llm = FakeLLM(
        response(
            [
                {
                    "kind": "education",
                    "statement": "本科就读于清华大学计算机系，2025年9月起攻读博士。",
                    "status": None,
                    "locator": "教育背景",
                    "quote": "本科：清华大学计算机系 2021.9-2025.6 GPA：3.93 年级排名：22/178",
                }
            ]
        )
    )
    result = extract_records(text, llm)

    academic = [
        record
        for record in result.records
        if record.kind == "education" and "3.93" in record.statement
    ]
    assert academic
    assert "22/178" in academic[0].statement


def test_invalid_llm_output_falls_back_to_line_parser() -> None:
    llm = FakeLLM("这不是 JSON")
    result = extract_records(RESUME, llm)

    statements = [record.statement for record in result.records]
    assert "完成多模态检索增强生成的课程项目" in statements
    assert all(record.kind == "other" for record in result.records)
    assert any("退回按行解析" in warning for warning in result.warnings)


def test_non_list_records_fall_back_to_line_parser() -> None:
    llm = FakeLLM(json.dumps({"directions": ["信息检索"], "records": {"bad": True}}, ensure_ascii=False))
    result = extract_records(RESUME, llm)

    statements = [record.statement for record in result.records]
    assert "完成多模态检索增强生成的课程项目" in statements
    assert any("records 不是列表" in warning for warning in result.warnings)
    assert any("退回按行解析" in warning for warning in result.warnings)


def test_duplicate_statements_are_removed() -> None:
    item = {
        "kind": "other",
        "statement": "完成课程项目",
        "status": None,
        "locator": "第5行",
        "quote": "完成多模态检索增强生成的课程项目",
    }
    result = extract_records(RESUME, FakeLLM(response([item, item])))
    assert len(result.records) == 1
