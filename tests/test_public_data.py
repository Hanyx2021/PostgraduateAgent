"""公开导师数据快照测试：克隆仓库后无需重建即可加载。"""

from __future__ import annotations

from pathlib import Path

from advisor_match.ingest.advisors import load_advisors
from advisor_match.tag_groups import TAG_TO_DIRECTION, direction_options

PUBLIC_DATA = Path(__file__).parents[1] / "data" / "public" / "advisors_2027.jsonl"


def test_public_advisor_snapshot_is_loadable() -> None:
    assert PUBLIC_DATA.exists()
    advisors = load_advisors(PUBLIC_DATA)
    assert len(advisors) >= 50
    assert all(advisor.name and advisor.admissions for advisor in advisors)
    assert any(advisor.research_tags for advisor in advisors)
    assert any(advisor.recent_papers for advisor in advisors)
    assert any(advisor.email for advisor in advisors)
    assert all(advisor.email or advisor.profile_url or advisor.homepage for advisor in advisors)
    for advisor in advisors:
        for tag in advisor.research_tags:
            assert tag and not any(ch in tag for ch in "（）()，,、；;：:。")
            assert not tag.startswith(("如", "包括", "具体应用包括"))
            assert not tag.endswith(("等", "等。"))

    options = direction_options(advisors)
    assert "数据库" in options
    assert "数据库管理系统" not in options
    assert "自然语言处理" in options
    assert "自然语言处理技术与方法" not in options
    assert len(options) <= 60
    # 当前快照中的标签都应能被独立方向归并覆盖
    all_tags = {tag for advisor in advisors for tag in advisor.research_tags}
    assert all_tags <= set(TAG_TO_DIRECTION)
