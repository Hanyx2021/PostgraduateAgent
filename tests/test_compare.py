"""多导师对比分析测试：模型解析、脱敏与失败降级。"""

from __future__ import annotations

import json

from advisor_match.guards.injection import UNTRUSTED_OPEN
from advisor_match.guards.placeholders import PlaceholderVault
from advisor_match.ranking.compare import compare_advisors
from advisor_match.schemas import (
    Advisor,
    AdvisorMatch,
    Gap,
    LedgerRecord,
    MatchPoint,
    Paper,
    SourceRef,
    StudentProfile,
)


def make_matches() -> list[AdvisorMatch]:
    return [
        AdvisorMatch(
            advisor=Advisor(
                name="李老师",
                research_tags=["信息检索"],
                recent_papers=[Paper(title="Neural Retrieval", venue="SIGIR", year=2024)],
                email="li@example.edu.cn",
            ),
            tier="core",
            match_points=[
                MatchPoint(
                    dimension="direction",
                    statement="你的检索项目与李老师的信息检索方向相关",
                    student_ledger_refs=["L-0001"],
                    advisor_refs=[SourceRef(doc_id="p", locator="研究领域", quote="信息检索")],
                )
            ],
            gaps=[Gap(statement="缺少大规模实验经验", student_ledger_refs=["L-0001"])],
        ),
        AdvisorMatch(
            advisor=Advisor(
                name="王老师",
                research_tags=["数据库"],
                email="wang@example.edu.cn",
            ),
            tier="adjacent",
            match_points=[
                MatchPoint(
                    dimension="method",
                    statement="你的 SQL 课程项目与王老师的数据库方向相关",
                    student_ledger_refs=["L-0001"],
                    advisor_refs=[SourceRef(doc_id="p", locator="研究领域", quote="数据库")],
                )
            ],
        ),
    ]


def make_ledger() -> dict[str, LedgerRecord]:
    return {
        "L-0001": LedgerRecord(
            id="L-0001",
            kind="course_project",
            statement="完成 GPA 4.0/4.0 的检索与数据库课程项目",
            evidence=[SourceRef(doc_id="r", locator="p1", quote="检索与数据库课程项目")],
        )
    }


class FakeLLM:
    def __init__(self, response: str) -> None:
        self.response = response
        self.calls: list[dict] = []

    def complete(self, *, system: str, user: str, temperature: float = 0.0) -> str:
        self.calls.append({"system": system, "user": user})
        return self.response


def valid_response() -> str:
    return json.dumps(
        {
            "overview": "两位导师各有侧重。",
            "advisors": [
                {
                    "name": "李老师",
                    "fit_summary": "检索方向直接匹配。",
                    "strengths": ["有检索课程项目"],
                    "gaps": ["缺少大规模实验"],
                    "best_for": "想继续做检索的同学",
                },
                {
                    "name": "王老师",
                    "fit_summary": "数据库方法可迁移。",
                    "strengths": ["SQL 项目相关"],
                    "gaps": ["数据库系统基础"],
                    "best_for": "对数据库系统感兴趣的同学",
                },
            ],
            "recommendation": "优先联系李老师，其次王老师。",
            "next_steps": ["先读 Neural Retrieval", "补充数据库系统基础"],
        },
        ensure_ascii=False,
    )


def test_llm_compare_returns_structured_analysis() -> None:
    ledger = make_ledger()
    profile = StudentProfile(ledger=[ledger["L-0001"]], target_directions=["信息检索"])
    vault = PlaceholderVault({"[学分绩]": "4.0/4.0"})
    llm = FakeLLM(valid_response())
    result = compare_advisors(
        make_matches(), profile=profile, ledger=ledger, llm=llm, vault=vault
    )

    assert result.used_llm is True
    assert [item.name for item in result.advisors] == ["李老师", "王老师"]
    assert result.advisors[0].strengths == ["有检索课程项目"]
    assert "李老师" in result.recommendation
    prompt = llm.calls[-1]["user"]
    assert UNTRUSTED_OPEN in prompt
    assert "[学分绩]" in prompt
    assert "4.0/4.0" not in prompt


def test_compare_without_llm_falls_back_to_deterministic() -> None:
    result = compare_advisors(make_matches(), ledger=make_ledger())
    assert result.used_llm is False
    assert result.advisors
    assert "李老师" in result.recommendation
    assert any("Neural Retrieval" in step for step in result.next_steps)


def test_invalid_llm_compare_falls_back() -> None:
    llm = FakeLLM("不是 JSON")
    result = compare_advisors(make_matches(), ledger=make_ledger(), llm=llm)
    assert result.used_llm is False
    assert result.advisors
