"""确认留痕测试：只记行为，不记正文。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from advisor_match.email.confirm import (
    ConfirmationRecord,
    load_confirmations,
    mark_confirmed,
    save_confirmation,
)
from advisor_match.schemas import AdvisorContact, EmailDraft, EmailParagraph, EmailSentence


def make_draft() -> EmailDraft:
    return EmailDraft(
        recipient=AdvisorContact(display_name="李老师", email="li@example.edu.cn"),
        subject="推免自荐",
        paragraphs=[
            EmailParagraph(
                role="greeting",
                sentences=[EmailSentence(text="李老师您好！", kind="greeting")],
            )
        ],
    )


def test_mark_confirmed_requires_all_sentences() -> None:
    draft = make_draft()
    with pytest.raises(ValueError, match="未确认"):
        mark_confirmed(draft, all_sentences_confirmed=False)
    assert draft.status == "draft"

    mark_confirmed(draft, all_sentences_confirmed=True)
    assert draft.status == "student_confirmed"


def test_save_and_load_confirmation(tmp_path: Path) -> None:
    path = tmp_path / "confirmations.jsonl"
    record = ConfirmationRecord(
        advisor_name="李老师",
        confirmed_at=datetime(2026, 11, 21, 10, 0),
        sentence_count=7,
        refs_used=["L-0001", "L-0002"],
        student_edit_ratio=0.0,
    )
    save_confirmation(record, path)
    save_confirmation(record, path)

    records = load_confirmations(path)
    assert len(records) == 2
    assert records[0]["advisor_name"] == "李老师"
    assert records[0]["sentence_count"] == 7
    assert records[0]["refs_used"] == ["L-0001", "L-0002"]
    # 留痕不含邮件正文
    assert all("text" not in item and "subject" not in item for item in records)


def test_load_missing_log_returns_empty(tmp_path: Path) -> None:
    assert load_confirmations(tmp_path / "missing.jsonl") == []
