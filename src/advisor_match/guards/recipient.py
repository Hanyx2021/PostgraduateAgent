"""发信前收件人核对。

系统没有发信权限，但草稿会被学生复制到邮件客户端。误发的主要原因是
收件人串行 / 正文称呼与收件人不一致，这里只做确定性检查，不依赖模型。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from advisor_match.schemas import AdvisorContact, EmailDraft


@dataclass(frozen=True)
class RecipientIssue:
    code: str
    message: str


def _surname(display_name: str) -> str:
    """中文姓名取首字作姓；其他形式退回完整显示名。"""
    name = display_name.strip()
    if re.fullmatch(r"[一-龥]{2,4}", name):
        return name[0]
    return name


def check_recipient(
    draft: EmailDraft,
    contact: AdvisorContact,
    *,
    expected_name: str | None = None,
    expected_email: str | None = None,
) -> list[RecipientIssue]:
    """检查草稿与"当前选中的联系人/导师"是否一致。

    ``expected_name`` / ``expected_email`` 用于把"这次要写的导师"与联系人分开校验；
    只传 ``contact`` 时，草稿的收件人就是同一个对象，姓名/邮箱两项会恒等，
    无法发现"拿 A 的匹配结果写 B 的收件人"。
    返回空列表才允许进入逐句确认。调用方必须把它做成硬阻塞，而不是警告。
    """
    issues: list[RecipientIssue] = []

    if expected_name is not None and contact.display_name.strip() != expected_name.strip():
        issues.append(
            RecipientIssue("advisor_mismatch", "当前联系人与本次匹配的导师不是同一位")
        )
    if (
        expected_email is not None
        and contact.email.strip().lower() != expected_email.strip().lower()
    ):
        issues.append(
            RecipientIssue("email_mismatch", "当前联系人邮箱与导师档案邮箱不一致")
        )

    if draft.recipient.display_name != contact.display_name:
        issues.append(
            RecipientIssue("advisor_mismatch", "草稿收件人与当前联系人不是同一位导师")
        )
    if draft.recipient.email.lower() != contact.email.lower():
        issues.append(
            RecipientIssue("email_mismatch", "草稿收件邮箱与当前联系人邮箱不一致")
        )

    # 正文首段必须出现导师称呼，否则视为模板未替换。
    # 完整姓名优先；只有姓氏时，姓氏后面必须紧跟职称/称呼。
    first_paragraph = "".join(s.text for s in draft.paragraphs[0].sentences)
    full_name = contact.display_name.strip()
    if full_name and full_name in first_paragraph:
        return issues

    surname = _surname(contact.display_name)
    title_pattern = r"(?:副教授|老师|教授|研究员)"
    if re.search(rf"{re.escape(surname)}\s*{title_pattern}", first_paragraph):
        return issues

    salutation = re.search(rf"([一-龥]{{1,6}})\s*{title_pattern}", first_paragraph)
    if salutation is not None:
        captured = salutation.group(1)
        issues.append(
            RecipientIssue(
                "wrong_salutation",
                f"正文称呼「{captured}」与联系人「{contact.display_name}」不一致",
            )
        )
    else:
        issues.append(
            RecipientIssue("missing_salutation", f"正文开头未出现导师姓名「{contact.display_name}」")
        )

    return issues
