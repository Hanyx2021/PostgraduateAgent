"""用模型把原始材料整理成成果台账。

流程：脱敏 → 包成不可信数据块 → 模型输出 JSON → 逐条校验引文 → 编号。
任何一条引文在原文里找不到就丢弃；模型整体失败时退回按行解析。

隐私：身份证、电话、住址、医疗记录等与推研无关的信息在发送前移除；
性别、籍贯、民族、政治面貌等人口属性不进入模型；姓名、邮箱、学分绩等用
占位符替换后再发送，模型返回后在本地还原；本模块不落盘任何 prompt。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from advisor_match.guards.injection import wrap_untrusted
from advisor_match.guards.placeholders import build_vault, mask_model_text
from advisor_match.guards.sensitive import redact_sensitive_text
from advisor_match.ledger.build import quote_is_grounded
from advisor_match.llm import prompts
from advisor_match.llm.client import LLMClient
from advisor_match.product.materials import (
    extract_academic_info,
    extract_signature,
    is_basic_info_line,
    redact_material,
    statements_from_text,
)
from advisor_match.schemas import LedgerRecord, SourceRef

KINDS = {"education", "course_project", "paper", "internship", "skill", "award", "other"}
STATUSES = {"published", "accepted", "in_submission", "in_progress", "coursework"}
MAX_RECORDS = 15


@dataclass
class ExtractionResult:
    records: list[LedgerRecord] = field(default_factory=list)
    directions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _extract_json(raw: str) -> dict:
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型输出中没有 JSON 对象")
    return json.loads(raw[start : end + 1])


def extract_records(
    text: str,
    llm: LLMClient,
    *,
    doc_id: str = "upload",
    max_records: int = MAX_RECORDS,
) -> ExtractionResult:
    cleaned, warnings = redact_material(text)
    warnings = list(warnings)
    cleaned, sensitive_hits = redact_sensitive_text(cleaned)
    if sensitive_hits:
        warnings.append(f"{len(sensitive_hits)} 处敏感信息已移除")

    signature = extract_signature(cleaned)
    name = signature.split("　")[0].strip() if signature else None
    vault = build_vault(cleaned, name=name)
    model_text, placeholder_hits = mask_model_text(cleaned, vault)
    if placeholder_hits:
        warnings.append(f"{len(placeholder_hits)} 处身份/成绩信息已用占位符替换")

    user = prompts.EXTRACTION_USER.format(
        doc_id=doc_id,
        content=wrap_untrusted(model_text, source=doc_id),
    )
    data = None
    for _ in range(2):
        try:
            parsed_data = _extract_json(llm.complete(system=prompts.EXTRACTION_SYSTEM, user=user))
            if not isinstance(parsed_data, dict):
                raise ValueError("模型输出的 JSON 不是对象")
            data = parsed_data
            break
        except Exception:  # noqa: BLE001 - 模型不可用/输出异常都进入重试
            continue

    records: list[LedgerRecord] = []
    directions: list[str] = []
    rejected = 0
    if data is not None:
        raw_directions = data.get("directions", [])
        if isinstance(raw_directions, list):
            directions = [str(item).strip() for item in raw_directions if str(item).strip()][:4]
        raw_records = data.get("records", [])
        if not isinstance(raw_records, list):
            warnings.append("模型返回的 records 不是列表，已忽略")
            raw_records = []
        seen: set[str] = set()
        for item in raw_records[:max_records]:
            if not isinstance(item, dict):
                continue
            quote = vault.restore(str(item.get("quote", "")).strip())
            statement = vault.restore(str(item.get("statement", "")).strip())
            if not quote or not statement or len(statement) > 300:
                rejected += 1
                continue
            if is_basic_info_line(statement):
                continue
            if not quote_is_grounded(quote, cleaned):
                rejected += 1
                continue
            key = re.sub(r"\s+", "", statement)
            if key in seen:
                continue
            seen.add(key)

            kind = item.get("kind")
            if kind not in KINDS:
                kind = "other"
            status = item.get("status")
            if kind != "paper" or status not in STATUSES:
                status = None

            records.append(
                LedgerRecord(
                    id=f"L-{len(records) + 1:04d}",
                    kind=kind,
                    statement=statement,
                    status=status,
                    evidence=[
                        SourceRef(
                            doc_id=doc_id,
                            locator=str(item.get("locator") or "模型抽取"),
                            quote=quote[:800],
                        )
                    ],
                )
            )
        if rejected:
            warnings.append(f"{rejected} 条引文在原文中找不到，已丢弃")

    if not records:
        statements, line_warnings = statements_from_text(cleaned)
        warnings.extend(line_warnings)
        records = [
            LedgerRecord(
                id=f"L-{index:04d}",
                kind="other",
                statement=statement,
                evidence=[SourceRef(doc_id=doc_id, locator="按行解析", quote=statement)],
            )
            for index, statement in enumerate(statements[:max_records], start=1)
        ]
        warnings.append("模型未给出可用条目，已退回按行解析")

    # 邮件必须包含个人成绩；模型常按要求忽略教育背景，这里从本地原文补一条成绩记录。
    academic = extract_academic_info(cleaned)
    if academic is not None:
        statement, quotes = academic
        # 只看各记录的 statement：如果模型把成绩只放在 quote 里、没写进陈述，
        # 邮件模板/模型仍然看不到成绩，所以仍要补一条专门的成绩记录。
        # 比较时忽略空格与中英文冒号，避免“GPA 3.96/4.00”和“GPA：3.96/4.00”
        # 被当成两条不同成绩而重复补录。
        def _normalize(text: str) -> str:
            return re.sub(r"[\s:：,，。]+", "", text).lower()

        existing_norm = _normalize("\n".join(record.statement for record in records))
        missing_metrics = [
            metric
            for metric in statement.split("，")
            if metric and _normalize(metric) not in existing_norm
        ]
        if missing_metrics:
            academic_record = LedgerRecord(
                id="L-0000",
                kind="education",
                statement="，".join(missing_metrics)[:300],
                evidence=[
                    SourceRef(doc_id=doc_id, locator="教育背景 / 成绩", quote=quote)
                    for quote in quotes
                ],
            )
            # 和教育背景记录排在一起，而不是丢到台账最后一条。
            education_positions = [
                index for index, record in enumerate(records) if record.kind == "education"
            ]
            insert_at = education_positions[-1] + 1 if education_positions else 0
            records.insert(insert_at, academic_record)
            records = [
                record.model_copy(update={"id": f"L-{index:04d}"})
                for index, record in enumerate(records, start=1)
            ]

    return ExtractionResult(records=records, directions=directions, warnings=warnings)


__all__ = ["ExtractionResult", "extract_records"]
