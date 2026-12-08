"""claim–evidence 校验器：无据陈述不进草稿。

规则（对齐幻灯片 5 "诚实"）：
- 每个事实性句子必须携带 ``ledger_refs``，且每个 ref 都能在台账里查到；
- 句子中的命名实体/数字/发表状态必须能在被引用的台账原文中找到，
  不能只凭一个存在的 ID 就把无关主张带进邮件；
- 查不到证据的句子**整段丢弃**，不是加个黄标留着——标签会被人忽略；
- 不含事实主张的寒暄句/意向句放行，但一旦出现发表、获奖、GPA 等事实信号，
  就必须按事实句校验，不能靠 ``kind=intent`` 绕过。

被丢弃的句子要留存，用于评估"模型想编多少"，但不进入学生对外的草稿。
"""

from __future__ import annotations

import re

import jieba

from advisor_match.schemas import (
    EmailDraft,
    EmailSentence,
    LedgerRecord,
    ValidationReport,
)

#: 允许不含事实依据的礼节性句子。
GREETING_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^(尊敬的|您好|老师您好|感谢|祝|此致|顺颂|期待)"),
    re.compile(r"(打扰|冒昧)"),
)

#: 意图/问候句里出现这些信号时，必须按事实句校验，防止模型用 kind 绕过台账。
FACT_MARKERS = re.compile(
    r"(已|曾|共)\s*(发表|投稿|接收|录用)|发表过|发表了|"
    r"\d+\s*篇|Nature|Science|SCI|EI|CCF|一作|二作|第一作者|第二作者|"
    r"GPA|绩点|学分绩|排名|获奖|获得[^\n]{0,12}(奖|荣誉|称号)|专利|"
    r"已[^\n]{0,6}(录取|保研|毕业|学位)|获得[^\n]{0,4}录取",
    re.I,
)

#: 论文状态声明。声明必须与被引用论文记录的 status / 原文一致。
STATUS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "published",
        re.compile(
            r"(已发表|已经发表|发表过|发表了|已刊出|见刊|published|"
            r"(已|曾|已经|共)[^\n]{0,15}(发表|刊出|见刊)|"
            r"在[^，。\n]{0,15}发表)",
            re.I,
        ),
    ),
    ("accepted", re.compile(r"(已接收|已录用|录用|accepted)", re.I)),
    ("in_submission", re.compile(r"(在投|审稿中|投稿中|已投稿|under review|submitted)", re.I)),
    ("in_progress", re.compile(r"(撰写中|在写|进行中|working paper)", re.I)),
)
STATUS_WORDS: dict[str, tuple[str, ...]] = {
    "published": ("已发表", "发表过", "发表了", "刊出", "见刊", "published"),
    "accepted": ("已接收", "已录用", "录用", "accepted"),
    "in_submission": ("在投", "投稿", "审稿", "submitted", "under review"),
    "in_progress": ("撰写", "在写", "进行中", "working paper"),
}

#: 这些词太泛，不能作为“句子内容被台账支持”的证据。
STOP_TERMS = frozenset(
    {
        "我们", "你们", "他们", "自己", "我的", "你的", "他的", "她的",
        "可以", "能够", "已经", "正在", "希望", "期待", "感谢", "尊敬",
        "老师", "教授", "研究员", "同学", "课题组", "导师", "方向", "研究",
        "领域", "成果", "工作", "经历", "项目", "课程", "实验", "经验",
        "能力", "背景", "申请", "学习", "学校", "大学", "学院", "专业",
        "年级", "计算机", "科学", "技术", "工程", "系统", "方法", "数据",
        "模型", "结果", "内容", "方面", "论文", "发表", "获得", "参与",
        "完成", "负责", "使用", "基于", "相关", "进行", "推免", "本科",
        "硕士", "博士", "研究生", "招生", "祝好", "此致", "敬礼", "顺颂",
        "您好", "简介", "介绍", "简单", "详细", "相符", "吻合", "契合",
        "接近", "一致", "而言", "这个", "该组", "具体",
    }
)


def _is_boilerplate(text: str) -> bool:
    return any(pattern.search(text) for pattern in GREETING_PATTERNS)


def _terms(text: str) -> set[str]:
    """提取需要被台账支持的实词：去掉标点、停用词与单字。"""
    terms: set[str] = set()
    for word in jieba.lcut(text):
        token = word.strip().lower()
        if len(token) < 2 or token in STOP_TERMS:
            continue
        if token.endswith(("老师", "教授", "研究员", "导师")):
            continue
        if not re.search(r"[一-龥A-Za-z0-9]", token):
            continue
        terms.add(token)
    return terms


def _record_text(record: LedgerRecord) -> str:
    parts = [record.statement, *(item.quote for item in record.evidence)]
    return "\n".join(parts).lower()


def _claimed_status(text: str) -> str | None:
    for status, pattern in STATUS_PATTERNS:
        if pattern.search(text):
            return status
    return None


def _status_supported(claimed: str, refs: list[str], ledger: dict[str, LedgerRecord]) -> bool:
    paper_records = [ledger[ref] for ref in refs if ledger[ref].kind == "paper"]
    if not paper_records:
        return False
    declared = {record.status for record in paper_records if record.status is not None}
    if declared:
        return claimed in declared
    # 旧数据可能没有 status；退一步要求原文里出现同一状态词，不能凭空升级。
    support = "\n".join(_record_text(record) for record in paper_records).lower()
    return any(word.lower() in support for word in STATUS_WORDS[claimed])


def _content_supported(text: str, refs: list[str], ledger: dict[str, LedgerRecord]) -> bool:
    terms = _terms(text)
    if not terms:
        # 只剩泛词时无法证伪，保留；它至少已经绑定了存在的台账 ID。
        return True
    support = "\n".join(_record_text(ledger[ref]) for ref in refs)
    return all(term in support for term in terms)


def _validate_claim(
    sentence: EmailSentence, ledger: dict[str, LedgerRecord]
) -> bool:
    """事实句是否被引用的台账记录支持。"""
    if not sentence.ledger_refs:
        return False
    missing = [ref for ref in sentence.ledger_refs if ref not in ledger]
    if missing:
        return False
    if not _content_supported(sentence.text, sentence.ledger_refs, ledger):
        return False
    claimed = _claimed_status(sentence.text)
    if claimed is not None and not _status_supported(claimed, sentence.ledger_refs, ledger):
        return False
    return True


def validate_draft(
    draft: EmailDraft, ledger: dict[str, LedgerRecord]
) -> tuple[EmailDraft, ValidationReport]:
    """返回（清理后的草稿, 校验报告）。

    ``ledger`` 必须覆盖草稿引用的所有记录；缺失的 ref 视同无据。
    """
    report = ValidationReport()

    for paragraph in draft.paragraphs:
        kept: list[EmailSentence] = []
        for sentence in paragraph.sentences:
            if sentence.kind in {"intent", "greeting"} and not FACT_MARKERS.search(sentence.text):
                # 意向句与礼节句不含事实主张，允许没有台账依据。
                kept.append(sentence)
                report.kept.append(sentence.text)
                continue

            if sentence.kind in {"intent", "greeting"}:
                # 标成 intent/greeting 但包含事实信号：按事实句校验，并改回 fact。
                sentence = sentence.model_copy(update={"kind": "fact"})

            if _validate_claim(sentence, ledger):
                kept.append(sentence)
                report.kept.append(sentence.text)
            elif not FACT_MARKERS.search(sentence.text) and _is_boilerplate(sentence.text):
                # 兼容旧数据：未标 kind 的寒暄句按白名单放行；
                # 带事实信号的句子不能借“感谢/期待”开头逃过校验。
                kept.append(sentence)
                report.kept.append(sentence.text)
            else:
                report.dropped.append(sentence.text)

        # 整段被清空时保留一个占位段，提示学生自己补写，而不是静默消失。
        if not kept:
            kept = [
                EmailSentence(
                    text="【此处原句因缺少材料依据已被删除，请依据台账自行补写】",
                    kind="intent",
                    ledger_refs=[],
                )
            ]
        paragraph.sentences = kept

    return draft, report


def audit_refs(draft: EmailDraft, ledger: dict[str, LedgerRecord]) -> list[str]:
    """列出草稿中引用到的台账 ID，供"每句可核对"界面展示。"""
    refs: list[str] = []
    for paragraph in draft.paragraphs:
        for sentence in paragraph.sentences:
            for ref in sentence.ledger_refs:
                if ref in ledger and ref not in refs:
                    refs.append(ref)
    return refs


def sentence_origin(sentence: EmailSentence, ledger: dict[str, LedgerRecord]) -> list[LedgerRecord]:
    """把一句话映射回台账记录，供 UI 点击查看原文。"""
    return [ledger[ref] for ref in sentence.ledger_refs if ref in ledger]


__all__ = [
    "validate_draft",
    "audit_refs",
    "sentence_origin",
]
