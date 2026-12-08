"""端到端流水线（对齐幻灯片 6 的五步）。

    材料结构化 → 候选召回 → 证据化重排 → 分档呈现 → 邮件与核验
                                                    ↑ 学生在这里做决定

第 4、5 步的"学生决定"体现在接口上：``run_matching`` 只产出 ``MatchResult``，
``run_email`` 只产出 ``EmailDraft``（status=draft），两者都没有副作用。
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from advisor_match.email.draft import build_draft
from advisor_match.email.validator import validate_draft
from advisor_match.guards.recipient import RecipientIssue, check_recipient
from advisor_match.config import settings
from advisor_match.guards.sensitive import assert_no_sensitive_fields
from advisor_match.ingest.advisors import load_advisors
from advisor_match.llm.client import LLMClient
from advisor_match.ranking.rerank import recall_only_match, rerank_one
from advisor_match.ranking.tiers import assemble, selected_count, tier_label
from advisor_match.retrieval.index import AdvisorIndex
from advisor_match.retrieval.recall import recall
from advisor_match.retrieval.vector import LockedEmbedding, load_embedding
from advisor_match.schemas import (
    Advisor,
    AdvisorContact,
    AdvisorMatch,
    EmailDraft,
    LedgerRecord,
    MatchResult,
    SourceRef,
    StudentProfile,
    ValidationReport,
)


@dataclass
class StageLog:
    stage: str
    input_count: int
    output_count: int
    note: str = ""


@dataclass
class EmailResult:
    """草稿 + 校验报告。没有"已发送"字段，也不应该有。"""

    draft: EmailDraft
    report: ValidationReport


class RecipientMismatch(ValueError):
    """收件人核对未通过。必须硬阻塞，不能降级为警告。"""

    def __init__(self, issues: list[RecipientIssue]) -> None:
        self.issues = issues
        super().__init__("；".join(issue.message for issue in issues))


def run_matching(
    profile: StudentProfile,
    index: AdvisorIndex,
    *,
    advisor_source_text: dict[str, dict[str, str]] | None = None,
    keep_k: int | None = None,
    llm: LLMClient | None = None,
    llm_rerank_top: int | None = None,
    rerank_mode: str = "llm",
) -> tuple[MatchResult, list[StageLog]]:
    """执行第 2–4 步。入口处强制检查画像不含敏感字段。

    ``advisor_source_text`` 可选，键为导师姓名；缺省时使用导师自带的 sources。
    """
    assert_no_sensitive_fields(profile)

    candidates = recall(profile, index)
    logs = [StageLog("recall", len(index.advisors), len(candidates))]

    top = settings.llm_rerank_top if llm_rerank_top is None else llm_rerank_top
    embedding = LockedEmbedding(index.embedding) if index.embedding is not None else None

    def rerank(advisor: Advisor, use_llm: bool) -> AdvisorMatch | None:
        sources = advisor_source_text.get(advisor.name) if advisor_source_text else None
        return rerank_one(
            profile,
            advisor,
            advisor_source_text=sources,
            embedding=embedding,
            llm=llm if use_llm else None,
            rerank_mode=rerank_mode,
        )

    if llm is not None and top > 0 and candidates:
        head, tail = candidates[:top], candidates[top:]
        workers = max(1, min(settings.llm_rerank_workers, len(head)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            head_results = list(pool.map(lambda advisor: rerank(advisor, True), head))
        results = [*head_results, *(rerank(advisor, False) for advisor in tail)]
    else:
        results = [rerank(advisor, False) for advisor in candidates]

    matches = [match for match in results if match is not None]
    logs.append(StageLog("rerank", len(candidates), len(matches)))

    result = assemble(
        matches,
        keep_k=keep_k,
        rule_first=rerank_mode == "hybrid",
    )

    selected_names = {
        match.advisor.name
        for tier in ("core", "adjacent", "needs_support")
        for match in getattr(result, tier)
    }
    matched_by_name = {match.advisor.name: match for match in matches}
    others: list[AdvisorMatch] = []
    for advisor in candidates:
        if advisor.name in selected_names:
            continue
        others.append(matched_by_name.get(advisor.name) or recall_only_match(advisor))
        if len(others) >= settings.recall_only_slots:
            break
    result.recall_only = others
    logs.append(StageLog("tiers", len(matches), selected_count(result)))
    return result, logs


def run_email(
    match: AdvisorMatch,
    contact: AdvisorContact,
    ledger: dict[str, LedgerRecord],
    *,
    student_points: list[str] | None = None,
    student_signature: str | None = None,
    llm: LLMClient | None = None,
) -> EmailResult:
    """执行第 5 步的前半段：生成 + 校验草稿。不确认、不发送。

    顺序固定：先生成，再删无据句，最后核对收件人。收件人不一致时抛异常，
    因为"点一下复制"之后就没有第二次拦截机会了。
    """
    if not student_points or not any(point.strip() for point in student_points):
        raise ValueError("草稿必须包含学生自写主张；请先写下至少一句你自己的话")
    draft = build_draft(
        match,
        contact,
        ledger,
        student_voice_samples=student_points,
        student_signature=student_signature,
        llm=llm,
    )
    draft, report = validate_draft(draft, ledger)
    issues = check_recipient(
        draft,
        contact,
        expected_name=match.advisor.name,
        expected_email=match.advisor.email,
    )
    if issues:
        raise RecipientMismatch(issues)
    return EmailResult(draft=draft, report=report)


def _demo_ledger(statements: list[str]) -> dict[str, LedgerRecord]:
    ledger: dict[str, LedgerRecord] = {}
    for index, statement in enumerate(statements, start=1):
        record_id = f"L-{index:04d}"
        ledger[record_id] = LedgerRecord(
            id=record_id,
            kind="other",
            statement=statement,
            evidence=[SourceRef(doc_id="demo", locator="命令行输入", quote=statement)],
        )
    return ledger


def _print_result(result: MatchResult, logs: list[StageLog]) -> None:
    for log in logs:
        print(f"[{log.stage}] {log.input_count} -> {log.output_count}")
    print()

    for tier in ("core", "adjacent", "needs_support"):
        matches = getattr(result, tier)
        if not matches:
            continue
        print(f"{tier_label(tier)}（{len(matches)} 位）")
        for match in matches:
            flag = " [探索位]" if match.advisor.name in result.exploration else ""
            print(f"  - {match.advisor.name}{flag}：{len(match.match_points)} 条依据")
            for point in match.match_points:
                print(f"      · {point.statement}")
            for gap in match.gaps:
                print(f"      ? {gap.statement}")
        print()

    if result.excluded:
        print("未列入：")
        for name, reason in result.excluded.items():
            print(f"  - {name}：{reason}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="运行召回 → 重排 → 分档")
    parser.add_argument(
        "--advisors",
        type=Path,
        default=Path("data/processed/advisors.jsonl"),
        help="导师主表 jsonl",
    )
    parser.add_argument("--target", default="", help="目标方向，逗号分隔")
    parser.add_argument("--interest", default="", help="研究兴趣，逗号分隔")
    parser.add_argument(
        "--statement",
        action="append",
        default=[],
        help="演示用学生成果陈述，可重复；正式使用应传入台账文件",
    )
    parser.add_argument("--top", type=int, default=None, help="主榜人数，默认取配置值")
    args = parser.parse_args(argv)

    if not args.statement:
        parser.error("至少提供一条 --statement，否则画像没有可核验材料")

    advisors = load_advisors(args.advisors)
    embedding = load_embedding()
    index = AdvisorIndex.build(advisors, embedding=embedding)
    profile = StudentProfile(
        ledger=list(_demo_ledger(args.statement).values()),
        target_directions=[item.strip() for item in args.target.split(",") if item.strip()],
        interests=[item.strip() for item in args.interest.split(",") if item.strip()],
    )

    result, logs = run_matching(profile, index, keep_k=args.top)
    print(
        f"索引导师 {len(index.advisors)} 位，跳过无研究方向 {len(index.skipped)} 位，"
        f"向量召回 {'开' if embedding else '关'}"
    )
    _print_result(result, logs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "run_matching",
    "run_email",
    "EmailResult",
    "RecipientMismatch",
    "StageLog",
    "main",
]
