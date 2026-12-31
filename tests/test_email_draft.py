"""邮件草稿生成测试：四段式、依据绑定、学生自写要点映射。"""

from __future__ import annotations

from advisor_match.email.draft import (
    SIGNATURE_PLACEHOLDER,
    build_draft,
    match_student_points,
)
from advisor_match.email.validator import validate_draft
from advisor_match.schemas import (
    Advisor,
    AdvisorContact,
    AdvisorMatch,
    EmailDraft,
    Gap,
    LedgerRecord,
    MatchPoint,
    SourceRef,
)


def make_ledger() -> dict[str, LedgerRecord]:
    return {
        "L-0001": LedgerRecord(
            id="L-0001",
            kind="paper",
            statement="以二作身份发表 ACL Findings 2025 论文",
            status="published",
            evidence=[SourceRef(doc_id="resume", locator="p.1", quote="ACL Findings 2025 二作")],
        ),
        "L-0002": LedgerRecord(
            id="L-0002",
            kind="course_project",
            statement="完成多模态检索增强生成的课程项目",
            evidence=[SourceRef(doc_id="resume", locator="p.2", quote="多模态检索增强生成课程项目")],
        ),
    }


def make_contact(name: str = "李老师", email: str = "li@example.edu.cn") -> AdvisorContact:
    return AdvisorContact(display_name=name, email=email)


def make_match() -> AdvisorMatch:
    return AdvisorMatch(
        advisor=Advisor(name="李老师", research_tags=["信息检索"]),
        tier="core",
        match_points=[
            MatchPoint(
                dimension="direction",
                statement="课题组的方向与我的多模态检索经历相符",
                student_ledger_refs=["L-0001", "L-0002"],
                advisor_refs=[SourceRef(doc_id="profile", locator="研究领域", quote="信息检索")],
            )
        ],
        gaps=[Gap(statement="缺少大规模实验经验", student_ledger_refs=["L-0002"])],
    )


def test_template_has_four_paragraphs() -> None:
    draft = build_draft(make_match(), make_contact(), make_ledger())
    assert [paragraph.role for paragraph in draft.paragraphs] == ["greeting", "fit", "gap", "closing"]


def test_every_fact_sentence_has_resolvable_refs() -> None:
    ledger = make_ledger()
    draft = build_draft(make_match(), make_contact(), ledger)
    for paragraph in draft.paragraphs:
        for sentence in paragraph.sentences:
            if sentence.kind == "fact":
                assert sentence.ledger_refs
                assert all(ref in ledger for ref in sentence.ledger_refs)


def test_greeting_contains_advisor_name_and_signature() -> None:
    draft = build_draft(make_match(), make_contact(), make_ledger(), student_signature="张三")
    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert "李老师" in text
    assert "张三" in text


def test_teacher_suffix_is_not_duplicated() -> None:
    draft = build_draft(make_match(), make_contact("李老师"), make_ledger())
    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert "老师老师" not in text
    assert "尊敬的李老师" in text
    assert "老师" in draft.subject and "老师老师" not in draft.subject


def test_name_without_suffix_gets_teacher_title() -> None:
    draft = build_draft(make_match(), make_contact("李涓子"), make_ledger())
    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert "尊敬的李涓子老师" in text


def test_student_point_sentence_ends_with_period() -> None:
    draft = build_draft(
        make_match(),
        make_contact(),
        make_ledger(),
        student_voice_samples=["我做过多模态检索增强生成的课程项目"],
    )
    fit = next(p for p in draft.paragraphs if p.role == "fit")
    assert all(sentence.text.endswith(("。", "！", "？")) for sentence in fit.sentences)


def test_missing_signature_uses_placeholder() -> None:
    draft = build_draft(make_match(), make_contact(), make_ledger())
    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert SIGNATURE_PLACEHOLDER in text


def test_student_point_is_kept_only_when_grounded() -> None:
    ledger = make_ledger()
    points = ["我做过多模态检索增强生成的课程项目", "我曾经获得图灵奖"]
    matched = match_student_points(points, ledger)
    assert matched == [("我做过多模态检索增强生成的课程项目", "L-0002")]

    draft = build_draft(
        make_match(), make_contact(), ledger, student_voice_samples=points
    )
    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert "多模态检索增强生成" in text
    assert "图灵奖" not in text


def test_validator_keeps_whole_template_draft() -> None:
    draft, report = validate_draft(build_draft(make_match(), make_contact(), make_ledger()), make_ledger())
    assert report.dropped == []
    assert report.kept


def test_render_plain_text_restores_local_placeholders() -> None:
    from advisor_match.email.draft import render_plain_text
    from advisor_match.guards.placeholders import PlaceholderVault

    draft = build_draft(
        make_match(), make_contact(), make_ledger(), student_signature="张三"
    )
    draft.paragraphs[1].sentences.append(
        draft.paragraphs[1].sentences[0].model_copy(update={"text": "我的邮箱是[邮箱]。"})
    )
    vault = PlaceholderVault({"[邮箱]": "zhangsan@example.com"})
    rendered = render_plain_text(draft, make_ledger(), vault=vault)
    assert "zhangsan@example.com" in rendered
    assert "[邮箱]" not in rendered


def test_combined_education_and_gpa_statement_is_rewritten_naturally() -> None:
    from advisor_match.email.draft import ensure_academic

    ledger = make_ledger()
    ledger["L-0003"] = LedgerRecord(
        id="L-0003",
        kind="education",
        statement="清华大学计算机科学与金融本科，2024.8–2028.6（预计），GPA：3.96/4.00",
        evidence=[
            SourceRef(
                doc_id="resume",
                locator="EDUCATION",
                quote="Tsinghua University B.S. in Computer Science and Finance; GPA: 3.96/4.00 Aug. 2024 – Jun. 2028 (Expected)",
            )
        ],
    )
    draft = ensure_academic(
        validate_draft(build_draft(make_match(), make_contact(), ledger), ledger)[0],
        ledger,
    )
    first = draft.paragraphs[1].sentences[0].text
    assert first == "我本科就读于清华大学计算机科学与金融专业（2024.8–2028.6，预计毕业），GPA 为 3.96/4.00。"


def test_academic_sentence_placed_at_start_of_fit() -> None:
    from advisor_match.email.draft import ensure_academic

    ledger = make_ledger()
    ledger["L-0003"] = LedgerRecord(
        id="L-0003",
        kind="education",
        statement="GPA：3.93，年级排名：22/178（前15%）",
        evidence=[SourceRef(doc_id="resume", locator="p.1", quote="GPA：3.93 年级排名：22/178（前15%）")],
    )
    draft = ensure_academic(
        validate_draft(build_draft(make_match(), make_contact(), ledger), ledger)[0],
        ledger,
    )
    fit = next(paragraph for paragraph in draft.paragraphs if paragraph.role == "fit")
    assert fit.sentences[0].text.startswith("我本科期间 GPA 为 3.93")
    assert "年级排名为 22/178" in fit.sentences[0].text


def test_template_always_includes_academic_record() -> None:
    ledger = make_ledger()
    ledger["L-0003"] = LedgerRecord(
        id="L-0003",
        kind="education",
        statement="GPA 4.0/4.0，年级排名 1/197",
        evidence=[SourceRef(doc_id="resume", locator="p.1", quote="GPA 4.0/4.0 年级排名 1/197")],
    )
    draft, report = validate_draft(
        build_draft(make_match(), make_contact(), ledger), ledger
    )
    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert "我本科期间 GPA 为 4.0/4.0" in text
    assert "年级排名为 1/197" in text
    assert report.dropped == []


def test_signature_name_replaces_original_name_in_body() -> None:
    from advisor_match.email.draft import apply_signature_name

    draft = build_draft(
        make_match(),
        make_contact(),
        make_ledger(),
        student_signature="王鹏杰　清华大学",
    )
    draft.subject = "推免自荐｜李老师｜PENGJIE WANG"
    draft.paragraphs[0].sentences.append(
        draft.paragraphs[0].sentences[0].model_copy(
            update={"text": "我是 PENGJIE WANG，曾与 Pengjie Wang 合作。"}
        )
    )
    apply_signature_name(draft, "王鹏杰　清华大学", "PENGJIE WANG")
    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert "PENGJIE WANG" not in draft.subject
    assert "PENGJIE WANG" not in text
    assert "Pengjie Wang" not in text
    assert text.count("王鹏杰") >= 2


def test_duplicate_academic_records_only_mention_gpa_once() -> None:
    from advisor_match.email.draft import ensure_academic

    ledger = make_ledger()
    ledger["L-0003"] = LedgerRecord(
        id="L-0003",
        kind="education",
        statement="清华大学计算机科学与金融本科，GPA 3.96/4.00",
        evidence=[SourceRef(doc_id="resume", locator="p.1", quote="GPA: 3.96/4.00")],
    )
    ledger["L-0004"] = LedgerRecord(
        id="L-0004",
        kind="education",
        statement="GPA：3.96/4.00",
        evidence=[SourceRef(doc_id="resume", locator="p.1", quote="GPA: 3.96/4.00")],
    )
    draft, _ = validate_draft(build_draft(make_match(), make_contact(), ledger), ledger)
    draft = ensure_academic(draft, ledger)
    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert text.count("3.96") == 1


def test_draft_starts_in_draft_state() -> None:
    draft = build_draft(make_match(), make_contact(), make_ledger())
    assert isinstance(draft, EmailDraft)
    assert draft.status == "draft"
