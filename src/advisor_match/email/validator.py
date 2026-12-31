"""claim–evidence 校验器：无据陈述不进草稿。

规则（对齐幻灯片 5 "诚实"）：
- 每个事实性句子必须携带 ``ledger_refs``，且每个 ref 都能在台账里查到；
- 提取句中的硬事实——数字、英文实体、作者角色、发表状态、否定词——并要求
  它们在证据原文的上下文中成立，防止“数字都在但对应错了”“第一作者写成
  共同第一作者”“没有获得写成获得”这类关系错误；
- 其余实词在台账记录中查找；模型只引用了部分记录时，缺失内容能在其他台账
  记录里找到就补全引用，找不到才整句丢弃；
- 不含事实主张的寒暄句/意向句放行，但一旦出现发表、获奖、GPA 等事实信号，
  就必须按事实句校验，不能靠 ``kind=intent`` 绕过。

被丢弃的句子要留存，用于评估"模型想编多少"，但不进入学生对外的草稿。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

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
STATUS_PATTERN_MAP: dict[str, re.Pattern[str]] = dict(STATUS_PATTERNS)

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
        # 连接词、叙述性虚词，不承载可核验的事实内容
        "此外", "同期", "同时", "期间", "担任", "作为", "目前", "接下来",
        "主要", "集中于", "集中", "了解", "补读", "补修", "结合", "结合点",
        "已有", "用起来", "顺利", "身体", "健康", "抽出", "时间", "阅读",
        "参考", "附上", "随信", "提供", "供", "其后", "随后",
        "就读", "就读于", "预计", "另一", "另一篇", "该论文", "本文", "上述",
        "一篇", "两篇", "三篇", "多篇", "数篇",
        "我以", "我在", "我曾", "我也", "我将", "我还", "我是", "我作为", "本人",
        "我于", "我曾在", "预计于", "毕业",
        "面向", "这篇", "那篇", "该篇", "此篇",
    }
)

#: 中文词形变化：这几个后缀不改变事实内核（本科生≈本科、研究者≈研究）。
_TERM_SUFFIXES = ("生", "者", "员", "们", "了", "过", "的", "地", "得")
#: 常见同义说法：模型把“学分绩”写成 GPA 或反之，不应因此把有据句删掉。
_TERM_SYNONYMS: dict[str, tuple[str, ...]] = {
    "gpa": ("学分绩", "绩点", "成绩"),
    "学分绩": ("gpa", "绩点", "成绩"),
    "学分": ("gpa", "学分绩", "绩点", "成绩"),
    "绩点": ("gpa", "学分绩", "成绩"),
    "成绩": ("gpa", "学分绩", "绩点"),
}
_ACADEMIC_IS = re.compile(r"(学分绩|绩点|GPA)\s*为", re.I)

#: 数字声明：匹配 91.7%、2027、1.2、1/197 中的每个数字片段。
_NUMBER = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)")
#: 英文实体/缩写：EqC、ICLR、MiniCPM-SALA、Code-TIR、AIME 等。
_ENTITY = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[.\-+#_][A-Za-z0-9]+)*")
_ENTITY_STOP = frozenset(
    {
        "the", "and", "of", "for", "with", "in", "on", "to", "a", "an", "is", "are",
        "was", "were", "by", "from", "as", "at", "via", "using", "based", "our",
        "this", "that", "these", "those", "will", "can", "not", "be",
    }
)
#: 作者角色。先匹配“共同第一作者”，避免被“第一作者”吞掉。
_ROLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("co_first", re.compile(r"共同第一作者|共同一作|共一|co[-\s]?first|equal contribution", re.I)),
    (
        "first",
        re.compile(r"(?<!共同)第一作者|(?<!共同)(?<!第)一作|(?<!co-)(?<!co )first author", re.I),
    ),
    ("second", re.compile(r"第二作者|二作|second author", re.I)),
)
#: 否定声明：句子说“没有/并未…”时，证据原文也必须出现同样的否定，不能把有说成无。
_NEGATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"没有"),
    re.compile(r"并未"),
    re.compile(r"尚未"),
    re.compile(r"从未"),
    re.compile(r"并非"),
    re.compile(r"不是"),
    re.compile(r"暂无"),
    re.compile(r"缺乏"),
    re.compile(r"未曾"),
    re.compile(r"未(?:发表|参与|获得|完成|录用|获奖)"),
)


@dataclass(frozen=True)
class NumberBinding:
    """一个数字声明及其前面的上下文词，用于防止数字与对象错配。"""

    value: str
    context_terms: tuple[str, ...]


@dataclass(frozen=True)
class Claims:
    """一句话里抽取出的可核验声明。"""

    terms: frozenset[str]
    numbers: tuple[NumberBinding, ...]
    entities: tuple[str, ...]
    roles: tuple[str, ...]
    negations: tuple[str, ...]


def _is_boilerplate(text: str) -> bool:
    return any(pattern.search(text) for pattern in GREETING_PATTERNS)


def _terms(text: str) -> set[str]:
    """提取需要被台账支持的实词：去掉标点、停用词与单字。"""
    terms: set[str] = set()
    # “学分绩为 GPA…” 里的“为”会把“学分绩”切成“学分/绩为”，先去掉这个动词。
    normalized = _ACADEMIC_IS.sub(lambda match: match.group(1), text)
    for word in jieba.lcut(normalized):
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


def _term_in_support(term: str, support: str) -> bool:
    if term in support:
        return True
    for alt in _TERM_SYNONYMS.get(term, ()):
        if alt in support:
            return True
    for suffix in _TERM_SUFFIXES:
        if term.endswith(suffix) and len(term) > len(suffix) + 1:
            if term[: -len(suffix)] in support:
                return True
    return False


def _claimed_status(text: str) -> str | None:
    for status, pattern in STATUS_PATTERNS:
        if pattern.search(text):
            return status
    return None


def _status_supported(claimed: str, refs: list[str], ledger: dict[str, LedgerRecord]) -> bool:
    records = [ledger[ref] for ref in refs]
    paper_records = [record for record in records if record.kind == "paper"]
    declared = {record.status for record in paper_records if record.status is not None}
    if declared:
        return claimed in declared
    # 没有结构化 status 时（旧数据或按行解析的 other 记录），要求原文里出现
    # 对应的状态表达，不能凭空升级。
    support_records = paper_records or records
    support = "\n".join(_record_text(record) for record in support_records)
    if STATUS_PATTERN_MAP[claimed].search(support):
        return True
    return any(word.lower() in support for word in STATUS_WORDS[claimed])


def _extract_entities(text: str) -> tuple[str, ...]:
    found: list[str] = []
    for match in _ENTITY.finditer(text):
        token = match.group(0).lower()
        if len(token) < 2 or token in _ENTITY_STOP or token in found:
            continue
        found.append(token)
    return tuple(found)


def _extract_roles(text: str) -> tuple[str, ...]:
    return tuple(name for name, pattern in _ROLE_PATTERNS if pattern.search(text))


def _extract_negations(text: str) -> tuple[str, ...]:
    found: list[str] = []
    for pattern in _NEGATION_PATTERNS:
        match = pattern.search(text)
        if match and match.group(0) not in found:
            found.append(match.group(0))
    return tuple(found)


def _extract_number_bindings(text: str) -> tuple[NumberBinding, ...]:
    bindings: list[NumberBinding] = []
    for match in _NUMBER.finditer(text):
        value = match.group(1)
        prefix = text[max(0, match.start() - 20) : match.start()]
        # 只取同一分句里的标签，避免把上一个逗号前的内容当成这个数字的标签。
        prefix = re.split(r"[，,；;。.!！?？、\n（(]", prefix)[-1]
        context = tuple(
            sorted(
                term
                for term in _terms(prefix)
                if not re.search(r"\d", term)
            )
        )
        bindings.append(NumberBinding(value=value, context_terms=context))
    return tuple(bindings)


def _extract_claims(text: str) -> Claims:
    return Claims(
        terms=frozenset(_terms(text)),
        numbers=_extract_number_bindings(text),
        entities=_extract_entities(text),
        roles=_extract_roles(text),
        negations=_extract_negations(text),
    )


def _number_bindings_supported(
    bindings: tuple[NumberBinding, ...], support_texts: list[str]
) -> bool:
    """数字必须出现在证据上下文中：数字附近的标签词要与句子里的标签一致。

    这样“EqC 平均成功率为 91.7%，G0.5 基线为 63.3%”写成
    “EqC 平均成功率为 63.3%”会被拦截。
    """
    for binding in bindings:
        if not binding.context_terms:
            continue
        pattern = re.compile(r"(?<![\d.])" + re.escape(binding.value) + r"(?![\d.])")
        matched = False
        for text in support_texts:
            for match in pattern.finditer(text):
                # 标签在数字前面，只检查数字之前的一小段上下文，避免把另一个
                # 数字的标签借过来（如 91.7% / 63.3% 互换）。
                window = text[max(0, match.start() - 16) : match.start()]
                if any(_term_in_support(term, window) for term in binding.context_terms):
                    matched = True
                    break
            if matched:
                break
        if not matched:
            return False
    return True


def _missing_terms(text: str, refs: list[str], ledger: dict[str, LedgerRecord]) -> list[str]:
    terms = _terms(text)
    if not terms:
        return []
    support = "\n".join(_record_text(ledger[ref]) for ref in refs)
    return [term for term in terms if not _term_in_support(term, support)]


def _hard_claims_supported(claims: Claims, support_texts: list[str]) -> bool:
    union = "\n".join(support_texts)
    for entity in claims.entities:
        if not _term_in_support(entity, union):
            return False
    for role in claims.roles:
        pattern = dict(_ROLE_PATTERNS)[role]
        if not pattern.search(union):
            return False
    for negation in claims.negations:
        if negation not in union:
            return False
    return _number_bindings_supported(claims.numbers, support_texts)


def _supported_refs(
    sentence: EmailSentence, ledger: dict[str, LedgerRecord]
) -> list[str] | None:
    """返回能支持该句的台账 ID 列表；无法被台账覆盖时返回 None。

    模型常把一件事拆到多条记录里却只引用了其中一条（例如“面壁智能实习”在
    一条、“MiniCPM-SALA”在另一条）。如果缺失的内容都能在其他台账记录里找到，
    就补全引用，而不是把一句本来有据的话整句删掉。找不到的仍会整句丢弃。
    """
    refs = list(sentence.ledger_refs)
    if not refs or any(ref not in ledger for ref in refs):
        return None
    claims = _extract_claims(sentence.text)
    support_texts = [_record_text(ledger[ref]) for ref in refs]

    def add_record(record_id: str) -> None:
        if record_id not in refs:
            refs.append(record_id)
            support_texts.append(_record_text(ledger[record_id]))

    # 1) 英文实体缺失时，先补引用包含该实体的记录
    for entity in claims.entities:
        union = "\n".join(support_texts)
        if _term_in_support(entity, union):
            continue
        match = next(
            (
                rid
                for rid, record in ledger.items()
                if _term_in_support(entity, _record_text(record))
            ),
            None,
        )
        if match is None:
            return None
        add_record(match)

    # 2) 其余实词缺失时，在台账里查找可支持它的记录并补引用
    while True:
        union = "\n".join(support_texts)
        missing = [
            term for term in claims.terms if not _term_in_support(term, union)
        ]
        if not missing:
            break
        term = missing[0]
        match = next(
            (
                rid
                for rid, record in ledger.items()
                if _term_in_support(term, _record_text(record))
            ),
            None,
        )
        if match is None or match in refs:
            return None
        add_record(match)

    # 3) 数字与上下文标签必须在同一证据窗口内成立；失败时尝试补充一条记录
    if not _number_bindings_supported(claims.numbers, support_texts):
        fixed = False
        for rid in ledger:
            if rid in refs:
                continue
            if _number_bindings_supported(
                claims.numbers, [*support_texts, _record_text(ledger[rid])]
            ):
                add_record(rid)
                fixed = True
                break
        if not fixed:
            return None

    # 4) 角色、否定、实体等硬声明
    if not _hard_claims_supported(claims, support_texts):
        return None

    # 5) 论文状态不能升级/编造
    claimed = _claimed_status(sentence.text)
    if claimed is not None and not _status_supported(claimed, refs, ledger):
        return None
    return refs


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

            supported_refs = _supported_refs(sentence, ledger)
            if supported_refs is not None:
                sentence = sentence.model_copy(update={"ledger_refs": supported_refs})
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
    "Claims",
    "NumberBinding",
    "audit_refs",
    "sentence_origin",
    "validate_draft",
]
