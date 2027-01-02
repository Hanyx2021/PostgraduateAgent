"""多导师对比分析：把几位候选导师放在一起，用模型给出有依据的对比。

与单导师匹配一样遵守两条约束：
- 只基于输入中的学生台账、匹配点、导师公开信息，不编造事实；
- 没有模型或模型失败时退回确定性对比，界面仍可用。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from advisor_match.guards.injection import wrap_untrusted
from advisor_match.guards.placeholders import PlaceholderVault, build_vault, mask_model_text
from advisor_match.llm import prompts
from advisor_match.llm.client import LLMClient
from advisor_match.schemas import AdvisorMatch, LedgerRecord, StudentProfile

TIER_LABELS = {"core": "核心契合", "adjacent": "相邻方向", "needs_support": "需要补充"}


@dataclass
class AdvisorComparison:
    name: str
    fit_summary: str
    strengths: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    best_for: str = ""


@dataclass
class ComparisonResult:
    overview: str
    advisors: list[AdvisorComparison] = field(default_factory=list)
    recommendation: str = ""
    next_steps: list[str] = field(default_factory=list)
    used_llm: bool = False


def _extract_json(raw: str) -> dict:
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型输出中没有 JSON 对象")
    return json.loads(raw[start : end + 1])


def _student_payload(
    profile: StudentProfile | None,
    ledger: dict[str, LedgerRecord] | None,
    vault: PlaceholderVault,
) -> dict:
    records = list((ledger or {}).values()) or (profile.ledger if profile else [])
    return {
        "target_directions": profile.target_directions if profile else [],
        "interests": profile.interests if profile else [],
        "ledger": [
            {
                "id": record.id,
                "kind": record.kind,
                "statement": mask_model_text(record.statement, vault)[0],
                "status": record.status,
            }
            for record in records
        ],
    }


def _advisor_payload(match: AdvisorMatch) -> dict:
    advisor = match.advisor
    return {
        "name": advisor.name,
        "tier": TIER_LABELS.get(match.tier, match.tier),
        "research_tags": advisor.research_tags,
        "admissions": [
            {
                "year": admission.year,
                "direction": admission.direction,
                "notes": admission.notes,
            }
            for admission in advisor.admissions
        ],
        "recent_papers": [
            {"title": paper.title, "venue": paper.venue, "year": paper.year}
            for paper in advisor.recent_papers[:5]
        ],
        "match_points": [
            {
                "dimension": point.dimension,
                "statement": point.statement,
                "student_ledger_refs": point.student_ledger_refs,
                "advisor_quote": point.advisor_refs[0].quote if point.advisor_refs else "",
            }
            for point in match.match_points[:5]
        ],
        "gaps": [gap.statement for gap in match.gaps],
    }


def _deterministic_compare(matches: list[AdvisorMatch]) -> ComparisonResult:
    advisors: list[AdvisorComparison] = []
    for match in matches:
        advisor = match.advisor
        strengths = [
            f"{point.statement}（依据：{'、'.join(point.student_ledger_refs)}）"
            for point in match.match_points[:3]
        ]
        gaps = [gap.statement for gap in match.gaps[:2]] or ["暂无明显缺口，可进一步阅读导师近期论文确认"]
        directions = "、".join(advisor.research_tags[:4]) or "未收录"
        advisors.append(
            AdvisorComparison(
                name=advisor.name,
                fit_summary=(
                    f"{TIER_LABELS.get(match.tier, match.tier)}，"
                    f"现有 {len(match.match_points)} 条匹配依据，研究方向：{directions}。"
                ),
                strengths=strengths or ["暂无匹配点，建议先补充成果陈述"],
                gaps=gaps,
                best_for=f"适合希望往 {directions} 方向发展的同学",
            )
        )
    ordered = sorted(
        matches,
        key=lambda match: (
            {"core": 0, "adjacent": 1, "needs_support": 2}.get(match.tier, 3),
            -len(match.match_points),
            match.advisor.name,
        ),
    )
    names = [match.advisor.name for match in ordered]
    recommendation = (
        f"从现有证据看，可优先联系 {names[0]}"
        + (f"，其次 {names[1]}" if len(names) > 1 else "")
        + "；依据数量不代表录取概率，请结合导师方向与本人兴趣判断。"
    )
    next_steps = []
    for match in ordered[:2]:
        papers = match.advisor.recent_papers[:2]
        if papers:
            titles = "、".join(f"《{paper.title}》" for paper in papers)
            next_steps.append(f"先阅读 {match.advisor.name} 的近期论文：{titles}")
        for gap in match.gaps[:1]:
            next_steps.append(f"针对 {match.advisor.name}：{gap.statement}")
    return ComparisonResult(
        overview=f"共对比 {len(matches)} 位导师；以下为基于现有台账与导师公开信息的定性分析。",
        advisors=advisors,
        recommendation=recommendation,
        next_steps=next_steps,
        used_llm=False,
    )


def _restore_result(result: ComparisonResult, vault: PlaceholderVault) -> ComparisonResult:
    result.overview = vault.restore(result.overview)
    result.recommendation = vault.restore(result.recommendation)
    result.next_steps = [vault.restore(item) for item in result.next_steps]
    for item in result.advisors:
        item.fit_summary = vault.restore(item.fit_summary)
        item.best_for = vault.restore(item.best_for)
        item.strengths = [vault.restore(text) for text in item.strengths]
        item.gaps = [vault.restore(text) for text in item.gaps]
    return result


def compare_advisors(
    matches: list[AdvisorMatch],
    *,
    profile: StudentProfile | None = None,
    ledger: dict[str, LedgerRecord] | None = None,
    llm: LLMClient | None = None,
    vault: PlaceholderVault | None = None,
) -> ComparisonResult:
    """对比若干导师；有模型时尝试模型分析，失败或没有模型时退回规则对比。"""
    if not matches:
        return ComparisonResult(overview="没有可对比的导师。", used_llm=False)
    if vault is None:
        text = "\n".join(
            [record.statement for record in (ledger or {}).values()]
            + (
                [record.statement for record in profile.ledger]
                if profile is not None
                else []
            )
        )
        vault = build_vault(text)
    fallback = _deterministic_compare(matches)
    if llm is None:
        return fallback

    student = _student_payload(profile, ledger, vault)
    advisor_payloads = [_advisor_payload(match) for match in matches]
    user = prompts.COMPARE_USER.format(
        names="、".join(match.advisor.name for match in matches),
        targets="、".join(student["target_directions"]) or "（未填写）",
        interests="、".join(student["interests"]) or "（未填写）",
        ledger_json=wrap_untrusted(
            json.dumps(student["ledger"], ensure_ascii=False), source="student_ledger"
        ),
        matches_json=wrap_untrusted(
            json.dumps(advisor_payloads, ensure_ascii=False), source="advisor_matches"
        ),
    )
    allowed_names = {match.advisor.name for match in matches}
    fallback_by_name = {item.name: item for item in fallback.advisors}
    for _ in range(2):
        try:
            data = _extract_json(llm.complete(system=prompts.COMPARE_SYSTEM, user=user))
            raw_items = data.get("advisors")
            if not isinstance(raw_items, list):
                continue
            parsed: dict[str, AdvisorComparison] = {}
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).strip()
                if name not in allowed_names:
                    continue
                parsed[name] = AdvisorComparison(
                    name=name,
                    fit_summary=str(item.get("fit_summary", "")).strip(),
                    strengths=[
                        str(text).strip()
                        for text in (item.get("strengths") or [])
                        if str(text).strip()
                    ],
                    gaps=[
                        str(text).strip()
                        for text in (item.get("gaps") or [])
                        if str(text).strip()
                    ],
                    best_for=str(item.get("best_for", "")).strip(),
                )
            if not parsed:
                continue
            advisors = [
                parsed.get(name, fallback_by_name[name])
                for name in (match.advisor.name for match in matches)
            ]
            result = ComparisonResult(
                overview=str(data.get("overview", "")).strip() or fallback.overview,
                advisors=advisors,
                recommendation=str(data.get("recommendation", "")).strip()
                or fallback.recommendation,
                next_steps=[
                    str(text).strip()
                    for text in (data.get("next_steps") or [])
                    if str(text).strip()
                ]
                or fallback.next_steps,
                used_llm=True,
            )
            return _restore_result(result, vault)
        except Exception:  # noqa: BLE001 - 模型失败时退回确定性对比
            continue
    return fallback


__all__ = ["AdvisorComparison", "ComparisonResult", "compare_advisors"]
