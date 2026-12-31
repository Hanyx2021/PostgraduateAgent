"""生成四段式自荐邮件草稿。

四段：问候与来意 / 契合点 / 差距与补充 / 收尾。

两条硬约束写在接口上：
- 返回值是 ``EmailDraft``，调用方**无法**把它变成已发送状态（schema 没有该状态）；
- 每个事实句必须带 ``ledger_refs``，由 ``validator.validate_draft`` 二次把关。

默认走确定性模板（不需要模型、不联网、可复现）；传入 ``llm`` 时尝试模型改写，
模型输出不可解析或缺少依据时自动退回模板，而不是把异常抛给学生。
"""

from __future__ import annotations

import json
import re

from advisor_match.guards.injection import wrap_untrusted
from advisor_match.guards.placeholders import (
    PlaceholderVault,
    build_vault,
    mask_model_text,
)
from advisor_match.llm import prompts
from advisor_match.llm.client import LLMClient
from advisor_match.schemas import (
    AdvisorContact,
    AdvisorMatch,
    EmailDraft,
    EmailParagraph,
    EmailSentence,
    LedgerRecord,
)

DIMENSION_LABELS = {
    "direction": "研究方向",
    "method": "技术路线",
    "experience": "项目经历",
    "resource": "资源条件",
}

#: 可作为邮件事实依据的台账类型；包含教育/获奖记录，便于写出个人成绩。
EMAIL_LEDGER_KINDS = {"education", "paper", "course_project", "internship", "award", "skill", "other"}

SIGNATURE_PLACEHOLDER = "（请在发送前填写您的姓名、院系与联系方式）"

#: 成绩类台账记录（GPA/学分绩/排名），模板与模型草稿都必须写出。
_ACADEMIC_RECORD = re.compile(
    r"(?:GPA|绩点|学分绩|平均分|成绩排名|年级排名|专业排名|排名)\s*(?:[:：]|为)?\s*\d",
    re.I,
)


def _academic_records(ledger: dict[str, LedgerRecord]) -> list[LedgerRecord]:
    return [
        record
        for record in ledger.values()
        if record.kind == "education" and _ACADEMIC_RECORD.search(record.statement)
    ]


def _academic_sentence_text(statement: str) -> str:
    """把台账里“GPA：3.93，年级排名：22/178”写成有主语的自然句子。"""
    label = r"(GPA|绩点|学分绩|平均分|成绩排名|年级排名|专业排名|排名)"

    def with_wei(match: re.Match[str]) -> str:
        name = match.group(1)
        return f"{name} 为 " if name.isascii() else f"{name}为 "

    raw = statement.strip().rstrip("。")
    # 教育记录 + 成绩写在同一句里时，组织成“我本科就读于……专业，GPA 为……”，
    # 避免出现“我清华大学……本科”这种生硬拼接。
    education = re.match(
        r"^(?P<school>.+?)(?P<degree>本科|硕士|博士|研究生)\s*[，,]\s*(?P<rest>.+)$", raw
    )
    if education:
        school = education.group("school").strip()
        degree = education.group("degree")
        rest = education.group("rest")
        if not school.endswith(("专业", "系", "学院", "大学")):
            school = f"{school}专业"
        # 处理日期段：“2024.8–2028.6（预计）” → “（2024.8–2028.6，预计毕业）”
        rest = re.sub(
            r"(\d{4}\.\d{1,2}\s*[–\-—~至]+\s*\d{4}\.\d{1,2})（预计）",
            r"（\1，预计毕业）",
            rest,
        )
        # 处理中文日期段：“2024 年9 月-2028 年6 月（预计）”
        rest = re.sub(
            r"(\d{4}\s*年\s*\d{1,2}\s*月\s*[–\-—~至]+\s*\d{4}\s*年\s*\d{1,2}\s*月)（预计）",
            r"（\1，预计毕业）",
            rest,
        )
        rest = re.sub(label + r"\s*[:：]\s*", with_wei, rest, flags=re.I)
        rest = re.sub(label + r"\s+(?=\d)", with_wei, rest, flags=re.I)
        rest = re.sub(r"\s+", " ", rest).strip()
        joiner = "" if rest.startswith(("（", "(")) else "，"
        return _with_period(f"我{degree}就读于{school}{joiner}{rest}")

    text = re.sub(label + r"\s*[:：]\s*", with_wei, raw, flags=re.I)
    text = re.sub(label + r"\s+(?=\d)", with_wei, text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip()
    if not text.startswith("我"):
        if "本科" in text:
            text = f"我{text}"
        else:
            text = f"我本科期间 {text}"
    return _with_period(text)


def _plain_key(text: str) -> str:
    """去掉空白/冒号/逗号/句号/“为”，用于判断两条成绩陈述是否重复。"""
    return re.sub(r"[\s:：，,。为]+", "", text).lower()


def ensure_academic(draft: EmailDraft, ledger: dict[str, LedgerRecord]) -> EmailDraft:
    """保证邮件里一定有个人成绩，并放在 fit 段开头（紧接问候，不埋在结尾）。"""
    academic = _academic_records(ledger)
    if not academic:
        return draft
    academic_ids = {record.id for record in academic}
    academic_by_id = {record.id: record for record in academic}

    def naturalize(sentence: EmailSentence) -> EmailSentence:
        """模板/模型若直接抄了台账原句（GPA：3.93），改成自然表述。"""
        for ref in sentence.ledger_refs:
            record = academic_by_id.get(ref)
            if record is None:
                continue
            raw_sentence = re.sub(r"\s*[:：]\s*", " ", sentence.text.strip().rstrip("。"))
            raw_statement = re.sub(r"\s*[:：]\s*", " ", record.statement.strip().rstrip("。"))
            if raw_sentence == raw_statement:
                return sentence.model_copy(
                    update={"text": _academic_sentence_text(record.statement)}
                )
        return sentence

    # 1) 把已有的成绩句从各段取出；如果某段只有这一句，则保留在原段。
    academic_sentences: list[EmailSentence] = []
    for paragraph in draft.paragraphs:
        if paragraph.role == "fit":
            continue
        kept = []
        for sentence in paragraph.sentences:
            if set(sentence.ledger_refs) & academic_ids and len(paragraph.sentences) > 1:
                academic_sentences.append(naturalize(sentence))
            else:
                kept.append(sentence)
        paragraph.sentences = kept

    fit = next((paragraph for paragraph in draft.paragraphs if paragraph.role == "fit"), None)
    fit_sentences = list(fit.sentences) if fit is not None else []
    ordered: list[EmailSentence] = []
    rest: list[EmailSentence] = []
    for sentence in fit_sentences:
        if set(sentence.ledger_refs) & academic_ids:
            ordered.append(naturalize(sentence))
        else:
            rest.append(sentence)
    ordered.extend(academic_sentences)

    # 2) 旧数据/模型可能留下多条成绩句（例如两条 education 都写了 GPA）；
    #    只保留第一条真正带成绩数值的句子，避免邮件里 GPA 重复出现。
    deduped: list[EmailSentence] = []
    kept_academic_value = False
    for sentence in ordered:
        pure_academic = bool(set(sentence.ledger_refs) & academic_ids) and set(
            sentence.ledger_refs
        ) <= academic_ids
        if pure_academic and _ACADEMIC_RECORD.search(sentence.text):
            if kept_academic_value:
                continue
            kept_academic_value = True
        deduped.append(sentence)
    ordered = deduped

    used_refs = {ref for sentence in ordered for ref in sentence.ledger_refs}
    existing_norm = _plain_key("".join(sentence.text for sentence in ordered))
    for record in academic:
        statement = record.statement.strip()
        if not statement or record.id in used_refs or _plain_key(statement) in existing_norm:
            used_refs.add(record.id)
            continue
        sentence = EmailSentence(
            text=_academic_sentence_text(statement),
            kind="fact",
            ledger_refs=[record.id],
        )
        ordered.append(sentence)
        used_refs.add(record.id)
        existing_norm += _plain_key(sentence.text)

    if fit is not None:
        fit.sentences = ordered + rest
    elif ordered:
        new_fit = EmailParagraph(role="fit", sentences=ordered + rest)
        # 放在问候段之后，保证开头就能看到成绩
        greeting_index = next(
            (index for index, p in enumerate(draft.paragraphs) if p.role == "greeting"), None
        )
        if greeting_index is None:
            draft.paragraphs.insert(0, new_fit)
        else:
            draft.paragraphs.insert(greeting_index + 1, new_fit)
    return draft


def _sentence(text: str, *, kind: str, refs: list[str] | None = None) -> EmailSentence:
    return EmailSentence(text=text, kind=kind, ledger_refs=refs or [])  # type: ignore[arg-type]


def _with_period(text: str) -> str:
    text = text.strip()
    return text if text.endswith(("。", "！", "？", ".", "!", "?")) else f"{text}。"


def _teacher_name(name: str) -> str:
    """称呼拼接：已经是"X老师"的不再补一次，避免"李老师老师"。"""
    return name if name.endswith("老师") else f"{name}老师"


def _bigrams(text: str) -> set[str]:
    cleaned = re.sub(r"[\s，。；：、,.;:!?（）()]", "", text)
    return {cleaned[index : index + 2] for index in range(len(cleaned) - 1)}


def match_student_points(
    points: list[str], ledger: dict[str, LedgerRecord]
) -> list[tuple[str, str]]:
    """把学生自写的句子映射到台账记录，返回（句子, 台账 ID）。

    只做字面重合匹配，不做语义推断；对不上的句子直接丢弃，宁可少写一句，
    也不让没有出处的自述进入邮件。
    """
    matched: list[tuple[str, str]] = []
    for point in points:
        point_grams = _bigrams(point)
        best_id, best_score = "", 0
        for record in ledger.values():
            score = len(point_grams & _bigrams(record.statement))
            if score > best_score:
                best_id, best_score = record.id, score
        if best_id and best_score >= 2:
            matched.append((point, best_id))
    return matched


def _template_draft(
    match: AdvisorMatch,
    contact: AdvisorContact,
    ledger: dict[str, LedgerRecord],
    *,
    signature: str,
    student_points: list[str] | None,
) -> EmailDraft:
    greeting = EmailParagraph(
        role="greeting",
        sentences=[
            _sentence(f"尊敬的{_teacher_name(contact.display_name)}：您好！", kind="greeting"),
            _sentence("我是准备申请推免的本科生，冒昧写信向您请教。", kind="greeting"),
            _sentence(
                "我认真了解了您的研究方向，希望能有机会向您进一步学习和请教。", kind="intent"
            ),
        ],
    )

    fit_sentences: list[EmailSentence] = []
    for point_text, record_id in match_student_points(student_points or [], ledger):
        fit_sentences.append(
            _sentence(_with_period(point_text), kind="fact", refs=[record_id])
        )
    for point in match.match_points:
        prefix = DIMENSION_LABELS.get(point.dimension, "契合点")
        fit_sentences.append(
            _sentence(
                _with_period(f"就{prefix}而言，{point.statement}"),
                kind="fact",
                refs=point.student_ledger_refs,
            )
        )
    # 补充材料里的具体成绩与经历，避免邮件只有一两句泛泛的契合结论。
    priority = ["education", "paper", "internship", "course_project", "award", "skill", "other"]
    ordered_records = sorted(
        ledger.values(), key=lambda record: priority.index(record.kind) if record.kind in priority else 99
    )
    existing_text = "".join(sentence.text for sentence in fit_sentences)
    added = 0
    for record in ordered_records:
        if added >= 6:
            break
        statement = record.statement.strip()
        if not statement or statement.rstrip("。") in existing_text:
            continue
        fit_sentences.append(
            _sentence(_with_period(statement), kind="fact", refs=[record.id])
        )
        added += 1
    if not fit_sentences:
        fit_sentences.append(
            _sentence("我认真读过您近期的研究工作，希望有机会进一步了解课题组的方向。", kind="intent")
        )
    fit = EmailParagraph(role="fit", sentences=fit_sentences)

    gap_sentences = [
        _sentence(
            _with_period(f"我也注意到，{gap.statement.rstrip('。')}，这方面我希望在研究生阶段继续加强"),
            kind="intent",
        )
        for gap in match.gaps[:2]
    ]
    if not gap_sentences:
        gap_sentences.append(_sentence("我也希望了解您对申请者背景的具体期待。", kind="intent"))
    gap_sentences.append(
        _sentence("这些方面我会在后续学习中继续补强，也期待能得到您的指导。", kind="intent")
    )
    gap = EmailParagraph(role="gap", sentences=gap_sentences)

    closing = EmailParagraph(
        role="closing",
        sentences=[
            _sentence("随信附上简历与成绩单，期待您的回复。", kind="intent"),
            _sentence("感谢您在百忙之中阅读此信。", kind="greeting"),
            _sentence("如有机会，我非常愿意向您进一步介绍上述工作。", kind="intent"),
            _sentence(f"祝好！\n{signature}", kind="greeting"),
        ],
    )

    return EmailDraft(
        recipient=contact,
        subject=f"推免自荐｜{_teacher_name(contact.display_name)}",
        paragraphs=[greeting, fit, gap, closing],
    )


_MULTI_SPACE = re.compile(r"[ 　\t]+")
_SPACE_BETWEEN_CJK = re.compile(r"(?<=[一-鿿])\s+(?=[一-鿿])")
_SPACE_BEFORE_PUNCT = re.compile(r"\s+(?=[，。；：！？、）])")
_SIGNATURE_PLACEHOLDER = re.compile(r"^(学生|姓名|署名|签名)\s*[：:]\s*[—\-_＿\s]*$")


def _clean_text(text: str, *, keep_newlines: bool = False) -> str:
    """清理模型输出里的多余空格与断行，但保留段落内的必要换行。"""
    sentinel = chr(0)
    # 全角空格常用于"姓名　单位"这类分隔，先保护起来
    text = text.replace("　", sentinel)
    text = text.replace(chr(13), "")
    if not keep_newlines:
        text = text.replace(chr(10), " ")
    text = _MULTI_SPACE.sub(" ", text)
    text = _SPACE_BETWEEN_CJK.sub("", text)
    text = _SPACE_BEFORE_PUNCT.sub("", text)
    text = re.sub(r"（\s+", "（", text)
    return text.replace(sentinel, "　").strip()


def _is_signature_placeholder(text: str) -> bool:
    return bool(_SIGNATURE_PLACEHOLDER.match(text.strip()))


def _extract_json(raw: str) -> dict:
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型输出中没有 JSON 对象")
    return json.loads(raw[start : end + 1])


def _signature_sentence(closing: EmailParagraph, signature: str) -> EmailSentence:
    """模型常漏署名；已经有祝福语时只补署名，避免"祝您…！祝好！"这类重复寒暄。"""
    closing_text = "".join(sentence.text for sentence in closing.sentences)
    if any(marker in closing_text for marker in ("此致", "敬礼", "祝好", "顺颂")) or re.search(
        r"祝[您你]", closing_text
    ):
        return EmailSentence(text=f"\n{signature}", kind="greeting")
    return EmailSentence(text=f"祝好！\n{signature}", kind="greeting")


def _llm_draft(
    match: AdvisorMatch,
    contact: AdvisorContact,
    ledger: dict[str, LedgerRecord],
    llm: LLMClient,
    *,
    signature: str,
    student_points: list[str] | None,
    vault: PlaceholderVault,
) -> EmailDraft | None:
    # 进入模型的材料先做隐私脱敏并用占位符替换姓名/邮箱/学分绩，同时移除人口属性。
    ledger_payload = []
    for record in ledger.values():
        if record.kind not in EMAIL_LEDGER_KINDS:
            continue
        item = record.model_dump()
        item["statement"] = mask_model_text(record.statement, vault)[0]
        item["evidence"] = [
            {**evidence, "quote": mask_model_text(evidence["quote"], vault)[0]}
            for evidence in item["evidence"]
        ]
        ledger_payload.append(item)
    cleaned_points = [
        mask_model_text(point, vault)[0] for point in (student_points or [])
    ]
    user = prompts.EMAIL_USER.format(
        student_points=wrap_untrusted(
            "\n".join(cleaned_points) or "（学生未提供）",
            source="student_points",
        ),
        ledger_json=wrap_untrusted(
            json.dumps(ledger_payload, ensure_ascii=False),
            source="student_ledger",
        ),
        match_json=wrap_untrusted(match.model_dump_json(), source="advisor_match"),
    )
    # 模型偶尔会漏段或输出非 JSON；重试一次，仍失败才退回模板。
    for _ in range(2):
        try:
            data = _extract_json(llm.complete(system=prompts.EMAIL_SYSTEM, user=user))
            paragraphs = [
                EmailParagraph(
                    role=paragraph["role"],
                    sentences=[
                        EmailSentence(
                            **{
                                **sentence,
                                "text": _clean_text(
                                    vault.restore(str(sentence.get("text", "")))
                                ),
                            }
                        )
                        for sentence in paragraph["sentences"]
                    ],
                )
                for paragraph in data["paragraphs"]
            ]
            # 模型偶尔自己写"学生：——"之类的占位署名，先去掉再统一补。
            for paragraph in paragraphs:
                paragraph.sentences = [
                    sentence
                    for sentence in paragraph.sentences
                    if sentence.text and not _is_signature_placeholder(sentence.text)
                ]
            paragraphs = [paragraph for paragraph in paragraphs if paragraph.sentences]
            if {paragraph.role for paragraph in paragraphs} != {
                "greeting",
                "fit",
                "gap",
                "closing",
            }:
                continue
            if signature not in "".join(
                sentence.text for paragraph in paragraphs for sentence in paragraph.sentences
            ):
                closing = next(
                    paragraph for paragraph in paragraphs if paragraph.role == "closing"
                )
                closing.sentences.append(_signature_sentence(closing, signature))
            subject = _clean_text(vault.restore(str(data["subject"])))
            advisor_name = contact.display_name
            if not (
                (advisor_name in subject or "老师" in subject)
                and any(word in subject for word in ("推免", "自荐"))
            ):
                subject = f"推免自荐｜{_teacher_name(advisor_name)}"
            return EmailDraft(
                recipient=contact,
                subject=subject,
                paragraphs=paragraphs,
            )
        except Exception:  # noqa: BLE001 - 模型不可用/输出异常都进入重试
            continue
    return None


def build_draft(
    match: AdvisorMatch,
    contact: AdvisorContact,
    ledger: dict[str, LedgerRecord],
    *,
    student_voice_samples: list[str] | None = None,
    student_signature: str | None = None,
    llm: LLMClient | None = None,
    vault: PlaceholderVault | None = None,
) -> EmailDraft:
    """生成草稿。

    ``student_voice_samples``：学生先自写的要点。系统只把能对上台账的句子放进去，
    对不上的丢弃；"写什么"的决定权仍在学生手里（幻灯片 5）。
    ``student_signature``：署名由学生在生成时填写，不进入画像、不落库。
    """
    if vault is None:
        text = "\n".join(
            [record.statement for record in ledger.values()]
            + [evidence.quote for record in ledger.values() for evidence in record.evidence]
        )
        vault = build_vault(text)
    signature = (student_signature or "").strip() or SIGNATURE_PLACEHOLDER
    if llm is not None:
        draft = _llm_draft(
            match,
            contact,
            ledger,
            llm,
            signature=signature,
            student_points=student_voice_samples,
            vault=vault,
        )
        if draft is not None:
            return ensure_academic(draft, ledger)
    return ensure_academic(
        _template_draft(
            match,
            contact,
            ledger,
            signature=signature,
            student_points=student_voice_samples,
        ),
        ledger,
    )


def _signature_display_name(signature: str | None) -> str | None:
    """从“王鹏杰　清华大学”这类署名里取姓名部分；英文全名保留完整。"""
    if not signature:
        return None
    sig = signature.strip()
    if not sig or sig.startswith("（请在发送前填写") or sig == SIGNATURE_PLACEHOLDER:
        return None
    if "　" in sig:
        return sig.split("　", 1)[0].strip() or None
    chinese = re.match(r"^([一-龥]{2,4})(?:\s+|$)", sig)
    if chinese:
        return chinese.group(1)
    return sig


def apply_signature_name(
    draft: EmailDraft, signature: str | None, original_name: str | None
) -> EmailDraft:
    """署名里手动改了名字时，把正文/主题中简历里的原名统一替换成新名字。"""
    new_name = _signature_display_name(signature)
    if not new_name or not original_name or new_name == original_name:
        return draft
    pattern = re.compile(re.escape(original_name), re.I)

    def replace(text: str) -> str:
        return pattern.sub(new_name, text)

    draft.subject = replace(draft.subject)
    for paragraph in draft.paragraphs:
        for sentence in paragraph.sentences:
            sentence.text = replace(sentence.text)
    return draft


def render_plain_text(
    draft: EmailDraft, ledger: dict[str, LedgerRecord], *, vault: PlaceholderVault | None = None
) -> str:
    """渲染成可直接粘贴的纯文本。

    逐句确认通过后才应调用；本函数不发送任何东西。若最终文本中仍有占位符，
    在这里用本地映射还原为姓名、邮箱、学分绩等真实内容。
    """
    lines = [f"收件人：{draft.recipient.display_name} <{draft.recipient.email}>", f"主题：{draft.subject}", ""]
    for paragraph in draft.paragraphs:
        if paragraph.role == "greeting":
            # 称呼单独占一行
            text = "\n".join(sentence.text for sentence in paragraph.sentences)
        else:
            text = "".join(sentence.text for sentence in paragraph.sentences)
        if paragraph.role == "closing":
            text = text.replace("。祝好", "。\n祝好").replace("。此致", "。\n此致")
        lines.append(_clean_text(text, keep_newlines=True))
        lines.append("")
    rendered = "\n".join(lines).rstrip() + "\n"
    return vault.restore(rendered) if vault is not None else rendered
