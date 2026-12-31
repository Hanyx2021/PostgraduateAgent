"""校验器测试：无据陈述必须整段丢弃。"""

from __future__ import annotations

from advisor_match.email.validator import audit_refs, validate_draft
from advisor_match.schemas import (
    AdvisorContact,
    EmailDraft,
    EmailParagraph,
    EmailSentence,
    LedgerRecord,
    SourceRef,
)

LEDGER = {
    "L-0001": LedgerRecord(
        id="L-0001",
        kind="paper",
        statement="以二作身份发表 ACL Findings 2025 论文《X》",
        status="published",
        evidence=[SourceRef(doc_id="resume", locator="p.1", quote="ACL Findings 2025（二作）")],
    )
}


def make_draft() -> EmailDraft:
    contact = AdvisorContact(display_name="李老师", email="li@example.edu.cn")
    return EmailDraft(
        recipient=contact,
        subject="推免自荐",
        paragraphs=[
            EmailParagraph(
                role="greeting",
                sentences=[
                    EmailSentence(text="李老师您好，我是计算机系的学生，冒昧打扰。", ledger_refs=[]),
                ],
            ),
            EmailParagraph(
                role="fit",
                sentences=[
                    EmailSentence(
                        text="我以二作身份发表了 ACL Findings 2025 的论文。",
                        ledger_refs=["L-0001"],
                    ),
                    EmailSentence(
                        text="我已在 Nature 上发表三篇一作论文。",
                        ledger_refs=[],  # 无依据
                    ),
                    EmailSentence(
                        text="我还获得过图灵奖。",
                        ledger_refs=["L-9999"],  # 台账中不存在
                    ),
                ],
            ),
        ],
    )


def test_unsupported_sentences_are_dropped() -> None:
    draft, report = validate_draft(make_draft(), LEDGER)
    kept_text = "".join(s.text for p in draft.paragraphs for s in p.sentences)

    assert "ACL Findings 2025" in kept_text
    assert "Nature" not in kept_text
    assert "图灵奖" not in kept_text
    assert len(report.dropped) == 2


def test_boilerplate_without_refs_is_allowed() -> None:
    _, report = validate_draft(make_draft(), LEDGER)
    assert any("李老师您好" in text for text in report.kept)


def test_every_kept_factual_sentence_has_resolvable_ref() -> None:
    draft, _ = validate_draft(make_draft(), LEDGER)
    for paragraph in draft.paragraphs:
        for sentence in paragraph.sentences:
            for ref in sentence.ledger_refs:
                assert ref in LEDGER


def test_audit_refs_deduplicates() -> None:
    draft, _ = validate_draft(make_draft(), LEDGER)
    assert audit_refs(draft, LEDGER) == ["L-0001"]


def sentence_draft(text: str, refs: list[str], *, kind: str = "fact") -> EmailDraft:
    contact = AdvisorContact(display_name="李老师", email="li@example.edu.cn")
    return EmailDraft(
        recipient=contact,
        subject="推免自荐",
        paragraphs=[
            EmailParagraph(
                role="fit",
                sentences=[EmailSentence(text=text, kind=kind, ledger_refs=refs)],  # type: ignore[arg-type]
            )
        ],
    )


def paper_ledger(status: str, statement: str) -> dict[str, LedgerRecord]:
    return {
        "L-0002": LedgerRecord(
            id="L-0002",
            kind="paper",
            statement=statement,
            status=status,  # type: ignore[arg-type]
            evidence=[SourceRef(doc_id="resume", locator="p.2", quote=statement)],
        )
    }


def test_fact_with_unrelated_ref_is_dropped() -> None:
    ledger = paper_ledger("published", "以二作身份发表 ACL Findings 2025 论文")
    draft, report = validate_draft(
        sentence_draft("我在 Nature 发表三篇一作论文。", ["L-0002"]), ledger
    )

    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert "Nature" not in text
    assert report.dropped


def test_status_upgrade_is_dropped() -> None:
    ledger = paper_ledger("in_submission", "ACL Findings 2025 论文在投")
    draft, report = validate_draft(
        sentence_draft("我已在 ACL Findings 发表论文。", ["L-0002"]), ledger
    )

    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert "已...发表" not in text
    assert "发表" not in text
    assert report.dropped


def test_matching_status_is_kept() -> None:
    ledger = paper_ledger("in_submission", "ACL Findings 2025 论文在投")
    draft, report = validate_draft(
        sentence_draft("我的 ACL Findings 论文在投。", ["L-0002"]), ledger
    )

    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert "在投" in text
    assert report.dropped == []


def test_intent_labeled_fact_is_dropped() -> None:
    _, report = validate_draft(
        sentence_draft("我在 Nature 发表三篇论文。", [], kind="intent"),
        LEDGER,
    )
    assert report.dropped


def test_intent_labeled_credit_average_is_dropped() -> None:
    _, report = validate_draft(
        sentence_draft("我的学分绩是 3.9。", [], kind="intent"),
        LEDGER,
    )
    assert report.dropped


def test_fabricated_fact_hidden_in_greeting_is_dropped() -> None:
    _, report = validate_draft(
        sentence_draft("感谢您，我已获得图灵奖。", [], kind="greeting"),
        LEDGER,
    )
    assert report.dropped


def test_intent_wish_is_not_treated_as_fact() -> None:
    draft, report = validate_draft(
        sentence_draft("希望有机会被录取。", [], kind="intent"), LEDGER
    )
    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert "希望有机会被录取" in text
    assert report.dropped == []


def test_intent_without_fact_marker_is_kept() -> None:
    draft, report = validate_draft(
        sentence_draft("期待您的回复。", [], kind="intent"), LEDGER
    )
    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert "期待您的回复" in text
    assert report.dropped == []


def test_placeholder_is_not_a_fact_sentence() -> None:
    draft, report = validate_draft(
        sentence_draft("我在 Nature 上发表三篇论文。", []), LEDGER
    )
    sentence = draft.paragraphs[0].sentences[0]
    assert sentence.kind == "intent"
    assert "请依据台账自行补写" in sentence.text
    assert report.dropped


def test_partial_refs_expand_across_related_ledger_records() -> None:
    ledger = {
        "L-0001": LedgerRecord(
            id="L-0001",
            kind="internship",
            statement="面壁智能基础模型组算法研发实习生",
            evidence=[SourceRef(doc_id="resume", locator="p1", quote="面壁智能 基础模型组 算法研发实习生")],
        ),
        "L-0002": LedgerRecord(
            id="L-0002",
            kind="other",
            statement="参与 MiniCPM-SALA 工具调用数据集构建并在技术报告中署名",
            evidence=[SourceRef(doc_id="resume", locator="p2", quote="参与 MiniCPM-SALA 工具调用数据集构建")],
        ),
    }
    draft, report = validate_draft(
        sentence_draft(
            "我在面壁智能实习期间，参与 MiniCPM-SALA 工具调用数据集构建。",
            ["L-0002"],
        ),
        ledger,
    )
    sentence = draft.paragraphs[0].sentences[0]
    assert report.dropped == []
    assert sentence.ledger_refs == ["L-0002", "L-0001"]


def test_academic_synonym_sentence_is_supported() -> None:
    ledger = {
        "L-0002": LedgerRecord(
            id="L-0002",
            kind="education",
            statement="GPA 4.0/4.0，年级排名 1/197",
            evidence=[
                SourceRef(
                    doc_id="resume",
                    locator="p1",
                    quote="GPA 4.0/4.0　　年级排名 1/197　　数理及程序设计类课程均获满绩",
                )
            ],
        )
    }
    draft, report = validate_draft(
        sentence_draft(
            "我的学分绩为 GPA 4.0/4.0（年级排名 1/197），数理及程序设计类课程均获满绩。",
            ["L-0002"],
        ),
        ledger,
    )
    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert "GPA 4.0/4.0" in text
    assert report.dropped == []


def test_connective_words_and_morphological_variants_are_allowed() -> None:
    ledger = {
        "L-0001": LedgerRecord(
            id="L-0001",
            kind="education",
            statement="清华大学计算机科学与技术系本科，预计2028年毕业",
            evidence=[SourceRef(doc_id="resume", locator="p1", quote="清华大学 计算机科学与技术系 本科 预计 2028 年毕业")],
        )
    }
    draft, report = validate_draft(
        sentence_draft("此外，我是清华大学计算机科学与技术系本科生，预计2028年毕业。", ["L-0001"]),
        ledger,
    )
    assert report.dropped == []
    assert "本科生" in draft.paragraphs[0].sentences[0].text


def test_swapped_number_is_dropped() -> None:
    ledger = {
        "L-0002": LedgerRecord(
            id="L-0002",
            kind="other",
            statement="EqC 平均成功率为 91.7%，G0.5 基线为 63.3%。",
            evidence=[
                SourceRef(
                    doc_id="resume",
                    locator="p1",
                    quote="EqC 平均成功率为 91.7%，G0.5 基线为 63.3%。",
                )
            ],
        )
    }
    draft, report = validate_draft(
        sentence_draft("EqC 平均成功率为 63.3%。", ["L-0002"]), ledger
    )
    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert report.dropped
    assert "63.3" not in text

    kept_draft, kept_report = validate_draft(
        sentence_draft("EqC 平均成功率为 91.7%。", ["L-0002"]), ledger
    )
    kept_text = "".join(s.text for p in kept_draft.paragraphs for s in p.sentences)
    assert kept_report.dropped == []
    assert "91.7" in kept_text


def test_negated_claim_is_dropped() -> None:
    ledger = {
        "L-0002": LedgerRecord(
            id="L-0002",
            kind="award",
            statement="获国家奖学金",
            evidence=[SourceRef(doc_id="resume", locator="p1", quote="获国家奖学金")],
        )
    }
    _, report = validate_draft(
        sentence_draft("我没有获得国家奖学金。", ["L-0002"]), ledger
    )
    assert report.dropped


def test_entity_mismatch_is_dropped() -> None:
    ledger = {
        "L-0002": LedgerRecord(
            id="L-0002",
            kind="other",
            statement="参与 MiniCPM-SALA 工具调用数据集构建",
            evidence=[SourceRef(doc_id="resume", locator="p1", quote="参与 MiniCPM-SALA 工具调用数据集构建")],
        )
    }
    _, report = validate_draft(
        sentence_draft("我参与了 MiniCPM-2B 工具调用数据集构建。", ["L-0002"]), ledger
    )
    assert report.dropped


def test_author_role_upgrade_is_dropped() -> None:
    ledger = paper_ledger("accepted", "EqC 论文录用，共同第一作者")
    _, report = validate_draft(
        sentence_draft("EqC 论文录用，我是第一作者。", ["L-0002"]), ledger
    )
    assert report.dropped


def test_other_kind_publication_record_keeps_status() -> None:
    ledger = {
        "L-0002": LedgerRecord(
            id="L-0002",
            kind="other",
            statement="以二作身份在 CHI 2025 发表《Haptic Cues for Wearable Navigation》",
            evidence=[
                SourceRef(
                    doc_id="resume",
                    locator="p1",
                    quote="以二作身份在 CHI 2025 发表《Haptic Cues for Wearable Navigation》",
                )
            ],
        )
    }
    draft, report = validate_draft(
        sentence_draft(
            "以二作身份在 CHI 2025 发表《Haptic Cues for Wearable Navigation》。",
            ["L-0002"],
        ),
        ledger,
    )
    text = "".join(s.text for p in draft.paragraphs for s in p.sentences)
    assert "CHI 2025" in text
    assert report.dropped == []


def test_empty_paragraph_is_replaced_with_prompt() -> None:
    contact = AdvisorContact(display_name="李老师", email="li@example.edu.cn")
    draft = EmailDraft(
        recipient=contact,
        subject="推免自荐",
        paragraphs=[
            EmailParagraph(
                role="fit",
                sentences=[EmailSentence(text="我在 Nature 上发表了三篇论文。", ledger_refs=[])],
            )
        ],
    )
    cleaned, _ = validate_draft(draft, LEDGER)
    text = "".join(s.text for s in cleaned.paragraphs[0].sentences)
    assert "Nature" not in text
    assert "请依据台账自行补写" in text
