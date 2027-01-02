"""界面冒烟测试：真实数据 → 匹配 → 草稿 → 留痕，且没有发送入口。"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from advisor_match.schemas import AdmissionEntry, Advisor, SourceRef

APP = Path(__file__).parents[1] / "app" / "streamlit_app.py"


def admission(direction: str) -> AdmissionEntry:
    return AdmissionEntry(
        year=2027,
        program_code="081200",
        program_name="计算机科学与技术",
        program_type="学术学位",
        direction_code="01",
        direction=direction,
        source="https://yzbm.example.edu.cn/catalog",
    )


@pytest.fixture()
def advisors_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    advisors = [
        Advisor(
            name="李老师",
            email="li@example.edu.cn",
            research_tags=["信息检索", "多模态学习"],
            research_summary="研究信息检索与多模态学习。",
            fetched_at=date(2026, 11, 21),
            admissions=[admission("信息检索")],
            profile_url="https://www.cs.example.edu.cn/info/li.htm",
            sources=[SourceRef(doc_id="p-li", locator="研究领域", quote="信息检索，多模态学习")],
        ),
        Advisor(
            name="王老师",
            email="wang@example.edu.cn",
            research_tags=["数据库", "数据管理"],
            research_summary="研究数据库系统。",
            fetched_at=date(2026, 11, 21),
            admissions=[admission("数据工程与知识工程")],
            sources=[SourceRef(doc_id="p-wang", locator="研究领域", quote="数据库，数据管理")],
        ),
        Advisor(
            name="赵老师",
            email=None,
            research_tags=["信息检索"],
            sources=[SourceRef(doc_id="p-zhao", locator="研究领域", quote="信息检索")],
        ),
        Advisor(
            name="钱老师",
            email="not-an-email",
            research_tags=["信息检索"],
            sources=[SourceRef(doc_id="p-qian", locator="研究领域", quote="信息检索")],
        ),
    ]
    path = tmp_path / "advisors.jsonl"
    path.write_text(
        "\n".join(advisor.model_dump_json() for advisor in advisors) + "\n", encoding="utf-8"
    )
    monkeypatch.setenv("AM_ADVISORS_PATH", str(path))
    monkeypatch.setenv("AM_CONFIRMATIONS_PATH", str(tmp_path / "confirmations.jsonl"))
    monkeypatch.setenv("AM_DISABLE_VECTOR", "1")
    monkeypatch.setenv("AM_DISABLE_LLM", "1")
    return path


def goto(app: AppTest, label: str) -> AppTest:
    app.radio(key="section").set_value(label).run()
    return app


def accept_privacy_notice(app: AppTest) -> None:
    """勾选上传前的隐私确认门禁。"""
    app.checkbox(key="privacy_ack").check()


def run_matching_flow(
    app: AppTest, target: str = "信息检索", statement: str = "完成信息检索方向的课程项目"
) -> AppTest:
    # 测试里关掉向量模型，避免加载 95MB 模型
    app.run()
    accept_privacy_notice(app)
    app.text_input(key="targets").set_value(target)
    app.text_area(key="statements").set_value(statement)
    app.button(key="run_matching").click().run()
    return goto(app, "② 导师匹配")


def acknowledge_all(app: AppTest) -> None:
    """逐段勾选「已核对本段」，满足确认门禁。"""
    for checkbox in list(app.checkbox):
        if checkbox.key and checkbox.key.startswith("ack-"):
            checkbox.check()
    app.run()


def set_student_points(app: AppTest) -> None:
    """填写学生自写主张（可选，用于测试带自写要点的生成）。"""
    app.text_area(key="points").set_value("我完成过多模态检索增强生成的课程项目")


def test_app_renders_without_exception(advisors_file: Path) -> None:
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    assert not app.exception
    assert app.radio(key="section").options == [
        "① 材料与台账",
        "② 导师匹配",
        "③ 邮件草稿",
    ]
    # 首屏不加载导师索引，提示与页面同时出现
    assert any("开始匹配" in info.value for info in app.info)
    # 顶部展示导师库数据状态，右上有独立入口
    assert any("导师库：" in caption.value and "2027 招生目录" in caption.value for caption in app.caption)
    assert any(button.key == "open_library" for button in app.button)


def test_advisor_library_is_a_separate_page(advisors_file: Path) -> None:
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    app.button(key="open_library").click().run()
    assert not app.exception
    assert any("筛选结果：4 位导师" in caption.value for caption in app.caption)
    assert any("李老师" in item.label for item in app.expander)
    # 独立页面不显示主流程的三段导航
    assert not any(radio.key == "section" for radio in app.radio)

    app.text_input(key="library_query").set_value("数据库").run()
    assert any("筛选结果：1 位导师" in caption.value for caption in app.caption)
    assert any("王老师" in item.label for item in app.expander)
    app.button(key="close_library").click().run()
    assert any(radio.key == "section" for radio in app.radio)


def test_library_returns_to_previous_section(advisors_file: Path) -> None:
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    app.radio(key="section").set_value("③ 邮件草稿").run()
    app.button(key="open_library").click().run()
    assert not any(radio.key == "section" for radio in app.radio)
    app.button(key="close_library").click().run()
    assert app.radio(key="section").value == "③ 邮件草稿"


def test_library_filter_uses_canonical_directions(advisors_file: Path) -> None:
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    app.button(key="open_library").click().run()
    options = next(
        item.options for item in app.multiselect if item.key == "library_tags"
    )
    assert "数据库" in options
    assert "数据库管理系统" not in options
    assert "信息系统" not in options


def test_matching_shows_tiers_and_provenance(advisors_file: Path) -> None:
    app = run_matching_flow(AppTest.from_file(str(APP), default_timeout=30).run())
    assert not app.exception
    captions = [caption.value for caption in app.caption]
    assert any("核心契合" in item.value for item in app.markdown)
    # 召回/重排的内部计数不再展示给学生
    assert not any(caption.startswith(("[recall]", "[rerank]", "[tiers]")) for caption in captions)
    assert not any("索引导师" in caption for caption in captions)
    # 招生状态只写资格，不写名额
    assert any("名额未公布" in caption for caption in captions)
    assert any("信息截止" in caption for caption in captions)


def test_multi_advisor_comparison_analysis_falls_back_without_llm(
    advisors_file: Path,
) -> None:
    app = run_matching_flow(
        AppTest.from_file(str(APP), default_timeout=30).run(),
        target="信息检索,数据库",
        statement="完成信息检索与数据库方向的课程项目",
    )
    goto(app, "② 导师匹配")
    assert any(button.key == "generate_comparison" for button in app.button)
    app.button(key="generate_comparison").click().run()
    assert not app.exception
    markdown = [item.value for item in app.markdown]
    assert any("对比分析结论" in text for text in markdown)
    assert any("优先联系顺序与理由" in text or "李老师" in text for text in markdown)
    # 改变对比对象后，旧的对比结果必须失效，新结果只包含当前选中的导师
    options = app.multiselect(key="compare_advisors").options
    chosen = options[:1]
    app.multiselect(key="compare_advisors").set_value(chosen).run()
    app.button(key="generate_comparison").click().run()
    assert not app.exception
    saved = app.session_state["comparison_analysis"]
    assert saved["names"] == chosen
    assert [item.name for item in saved["result"].advisors] == chosen


def test_generating_draft_shows_evidence_and_confirmation(advisors_file: Path) -> None:
    app = run_matching_flow(AppTest.from_file(str(APP), default_timeout=30).run())
    goto(app, "③ 邮件草稿")
    app.selectbox(key="advisor_select").set_value("李老师").run()
    app.text_input(key="signature").set_value("张三　计算机系 2023 级")
    set_student_points(app)
    app.button(key="generate_draft").click().run()

    assert not app.exception
    captions = [caption.value for caption in app.caption]
    assert any("校验：保留" in caption for caption in captions)
    assert any(caption.startswith("依据：") for caption in captions)

    acknowledge_all(app)
    app.button(key="confirm_draft").click().run()

    assert not app.exception
    assert any("已留痕" in message.value for message in app.toast)
    log = Path(os.environ["AM_CONFIRMATIONS_PATH"])
    assert log.exists() and log.read_text(encoding="utf-8").strip()


def test_confirmation_requires_each_sentence_acknowledged(advisors_file: Path) -> None:
    app = run_matching_flow(AppTest.from_file(str(APP), default_timeout=30).run())
    goto(app, "③ 邮件草稿")
    set_student_points(app)
    app.button(key="generate_draft").click().run()

    app.button(key="confirm_draft").click().run()

    assert not app.exception
    assert any("逐段勾选" in error.value for error in app.error)
    log = Path(os.environ["AM_CONFIRMATIONS_PATH"])
    assert not log.exists() or not log.read_text(encoding="utf-8").strip()


def test_confirmation_rechecks_recipient_after_edit(advisors_file: Path) -> None:
    app = run_matching_flow(AppTest.from_file(str(APP), default_timeout=30).run())
    goto(app, "③ 邮件草稿")
    set_student_points(app)
    app.button(key="generate_draft").click().run()

    editors = [item for item in app.text_area if item.key and item.key.startswith("edit-")]
    editors[0].set_value("尊敬的王老师：您好！")
    app.run()
    acknowledge_all(app)
    app.button(key="confirm_draft").click().run()

    assert not app.exception
    assert any("收件人核对未通过" in error.value for error in app.error)
    log = Path(os.environ["AM_CONFIRMATIONS_PATH"])
    assert not log.exists() or not log.read_text(encoding="utf-8").strip()


def test_confirmation_blocks_unsupported_fact_after_edit(advisors_file: Path) -> None:
    app = run_matching_flow(AppTest.from_file(str(APP), default_timeout=30).run())
    goto(app, "③ 邮件草稿")
    set_student_points(app)
    app.button(key="generate_draft").click().run()

    fit = next(
        item
        for item in app.text_area
        if item.key and item.key.startswith("edit-") and "-fit-" in item.key
    )
    fit.set_value("我在 Nature 发表三篇一作论文。")
    app.run()
    acknowledge_all(app)
    app.button(key="confirm_draft").click().run()

    assert not app.exception
    assert any("缺少可核验依据" in error.value for error in app.error)
    log = Path(os.environ["AM_CONFIRMATIONS_PATH"])
    assert not log.exists() or not log.read_text(encoding="utf-8").strip()


def test_sentence_editing_and_deletion(advisors_file: Path) -> None:
    app = run_matching_flow(AppTest.from_file(str(APP), default_timeout=30).run())
    goto(app, "③ 邮件草稿")
    app.selectbox(key="advisor_select").set_value("李老师").run()
    set_student_points(app)
    app.button(key="generate_draft").click().run()

    editors = [item for item in app.text_area if item.key and item.key.startswith("edit-")]
    assert len(editors) >= 4
    # 保留称呼，避免被“编辑后收件人复核”正确拦截。
    editors[0].set_value("尊敬的李老师：您好！我改写后的第一句。")
    deleters = [item for item in app.checkbox if item.key and item.key.startswith("del-")]
    deleters[1].check()
    app.run()
    acknowledge_all(app)
    app.button(key="confirm_draft").click().run()

    assert not app.exception
    values = [item.value for item in app.text_area if item.key and item.key.startswith("edit-")]
    assert "尊敬的李老师：您好！我改写后的第一句。" in values
    assert len(values) == len(editors) - 1

    assert any("已留痕" in message.value for message in app.toast)
    log = Path(os.environ["AM_CONFIRMATIONS_PATH"])
    record = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert record["student_edit_ratio"] > 0


def test_switching_advisors_keeps_each_draft(advisors_file: Path) -> None:
    app = run_matching_flow(
        AppTest.from_file(str(APP), default_timeout=30).run(),
        target="信息检索,数据库",
        statement="完成信息检索与数据库方向的课程项目",
    )
    goto(app, "③ 邮件草稿")
    app.selectbox(key="advisor_select").set_value("李老师").run()
    set_student_points(app)
    app.button(key="generate_draft").click().run()
    assert any("推免自荐｜李老师" in item.value for item in app.markdown)

    # 切到王老师：还没有草稿，不应显示李老师的草稿
    goto(app, "③ 邮件草稿")
    app.selectbox(key="advisor_select").set_value("王老师").run()
    editors = [item for item in app.text_area if item.key and item.key.startswith("edit-")]
    assert editors == []
    set_student_points(app)
    app.button(key="generate_draft").click().run()
    assert any("推免自荐｜王老师" in item.value for item in app.markdown)

    # 切回李老师：草稿还在
    goto(app, "③ 邮件草稿")
    app.selectbox(key="advisor_select").set_value("李老师").run()
    assert any("推免自荐｜李老师" in item.value for item in app.markdown)
    assert [item for item in app.text_area if item.key and item.key.startswith("edit-")]


def test_regenerating_draft_resets_widget_state(advisors_file: Path) -> None:
    app = run_matching_flow(AppTest.from_file(str(APP), default_timeout=30).run())
    goto(app, "③ 邮件草稿")
    set_student_points(app)
    app.button(key="generate_draft").click().run()

    editors = [item for item in app.text_area if item.key and item.key.startswith("edit-")]
    editors[0].set_value("我改过的句子。")
    app.run()

    # 重新生成同一导师的草稿：旧的编辑不能带过来
    set_student_points(app)
    app.button(key="generate_draft").click().run()
    values = [item.value for item in app.text_area if item.key and item.key.startswith("edit-")]
    assert "我改过的句子。" not in values


def test_clear_draft_removes_only_that_advisor(advisors_file: Path) -> None:
    app = run_matching_flow(AppTest.from_file(str(APP), default_timeout=30).run())
    goto(app, "③ 邮件草稿")
    app.selectbox(key="advisor_select").set_value("李老师").run()
    set_student_points(app)
    app.button(key="generate_draft").click().run()
    assert [item for item in app.text_area if item.key and item.key.startswith("edit-")]

    app.button(key="clear_draft").click().run()
    assert not [item for item in app.text_area if item.key and item.key.startswith("edit-")]
    assert not any("已保存草稿" in caption.value for caption in app.caption)


def test_generation_without_student_points(advisors_file: Path) -> None:
    app = run_matching_flow(AppTest.from_file(str(APP), default_timeout=30).run())
    goto(app, "③ 邮件草稿")
    app.selectbox(key="advisor_select").set_value("李老师").run()

    app.button(key="generate_draft").click().run()

    assert not app.exception
    assert not app.error
    assert any("推免自荐｜李老师" in item.value for item in app.markdown)


def test_missing_email_blocks_draft(advisors_file: Path) -> None:
    app = run_matching_flow(AppTest.from_file(str(APP), default_timeout=30).run())
    goto(app, "③ 邮件草稿")
    app.selectbox(key="advisor_select").set_value("赵老师").run()
    set_student_points(app)
    app.button(key="generate_draft").click().run()
    assert any("邮箱未收录" in error.value for error in app.error)


def test_invalid_advisor_email_blocks_draft(advisors_file: Path) -> None:
    app = run_matching_flow(AppTest.from_file(str(APP), default_timeout=30).run())
    goto(app, "③ 邮件草稿")
    app.selectbox(key="advisor_select").set_value("钱老师").run()
    set_student_points(app)
    app.button(key="generate_draft").click().run()

    assert not app.exception
    assert any("邮箱格式" in error.value for error in app.error)


def test_overlong_manual_statement_is_rejected(advisors_file: Path) -> None:
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    app.run()
    accept_privacy_notice(app)
    app.text_area(key="statements").set_value("长" * 301)
    app.button(key="run_matching").click().run()

    assert not app.exception
    assert any("超过 300 字" in error.value for error in app.error)


def test_privacy_notice_blocks_matching_without_ack(advisors_file: Path) -> None:
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    app.run()
    app.text_area(key="statements").set_value("完成信息检索方向的课程项目")

    app.button(key="run_matching").click().run()

    assert not app.exception
    assert any("隐私提示" in error.value for error in app.error)
    assert "result" not in app.session_state


def test_uploaded_text_shows_redaction_summary(advisors_file: Path) -> None:
    content = (
        "姓名：张三\n"
        "性别：女\n"
        "学校：示例大学\n"
        "电话：13800138000\n"
        "完成信息检索方向的课程项目"
    ).encode("utf-8")
    app = upload(AppTest.from_file(str(APP), default_timeout=30).run(), "resume.txt", content)

    assert not app.exception
    captions = [caption.value for caption in app.caption]
    assert any("脱敏检查" in caption for caption in captions)

    preview = app.session_state["privacy_preview"]
    assert "[姓名]" in preview
    assert "张三" not in preview
    assert "性别" not in preview
    assert "13800138000" not in preview
    assert "示例大学" in preview
    assert "完成信息检索方向的课程项目" in preview
    assert app.session_state["placeholder_vault"]["[姓名]"] == "张三"

    statements = app.text_area(key="statements").value
    assert "13800138000" not in statements
    assert "完成信息检索方向的课程项目" in statements


def test_missing_resume_and_statements_shows_error(advisors_file: Path) -> None:
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    app.run()
    accept_privacy_notice(app)
    app.button(key="run_matching").click().run()
    assert any("请先上传简历" in error.value for error in app.error)


def test_target_direction_is_optional(advisors_file: Path) -> None:
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    app.run()
    accept_privacy_notice(app)
    app.text_area(key="statements").set_value("完成信息检索方向的课程项目")
    app.button(key="run_matching").click().run()
    assert not app.exception
    assert not any("目标方向" in error.value for error in app.error)
    result = app.session_state["result"]
    assert result.core or result.adjacent or result.needs_support


def test_no_match_shows_warning(advisors_file: Path) -> None:
    app = run_matching_flow(
        AppTest.from_file(str(APP), default_timeout=30).run(),
        target="量子计算",
        statement="完成量子计算方向的课程项目",
    )
    assert not app.exception
    assert any("召回没有候选" in info.value for info in app.info)
    goto(app, "③ 邮件草稿")
    assert any("当前没有可写的导师" in warning.value for warning in app.warning)


def test_ui_has_no_send_button(advisors_file: Path) -> None:
    app = run_matching_flow(AppTest.from_file(str(APP), default_timeout=30).run())
    goto(app, "③ 邮件草稿")
    labels = [button.label for button in app.button]
    assert "开始匹配" in labels and "生成草稿" in labels
    assert all("发送" not in label for label in labels)


def make_pdf(path: Path, lines: list[str] | None = None) -> bytes:
    import fitz

    doc = fitz.open()
    page = doc.new_page()
    for index, line in enumerate(lines or []):
        page.insert_text((50, 60 + index * 18), line, fontsize=10)
    doc.save(path)
    doc.close()
    return path.read_bytes()


def upload(app: AppTest, name: str, content: bytes) -> AppTest:
    app.file_uploader(key="materials_upload").set_value(
        (name, content, "application/pdf")
    )
    app.run()
    return app


def test_uploaded_pdf_fills_statements(advisors_file: Path, tmp_path: Path) -> None:
    content = make_pdf(tmp_path / "resume.pdf", ["Information retrieval course project"])
    app = upload(AppTest.from_file(str(APP), default_timeout=30).run(), "resume.pdf", content)

    assert not app.exception
    assert "Information retrieval course project" in app.text_area(key="statements").value
    assert any("按行解析" in caption.value for caption in app.caption)


def test_library_switch_preserves_uploaded_file(advisors_file: Path, tmp_path: Path) -> None:
    content = make_pdf(tmp_path / "resume.pdf", ["Information retrieval course project"])
    app = upload(AppTest.from_file(str(APP), default_timeout=30).run(), "resume.pdf", content)
    statements_before = app.text_area(key="statements").value

    app.button(key="open_library").click().run()
    assert not app.exception
    assert app.file_uploader(key="materials_upload").value is not None

    app.button(key="close_library").click().run()
    assert not app.exception
    assert app.file_uploader(key="materials_upload").value is not None
    assert app.text_area(key="statements").value == statements_before


def test_new_upload_replaces_ledger_and_invalidates_match(
    advisors_file: Path, tmp_path: Path
) -> None:
    app = run_matching_flow(
        AppTest.from_file(str(APP), default_timeout=30).run(),
        target="信息检索",
        statement="完成信息检索方向的课程项目",
    )
    assert app.session_state["result"] is not None

    content = make_pdf(tmp_path / "new.pdf", ["Database course project"])
    upload(app, "new.pdf", content)

    # 新材料立刻替换台账，旧的推荐与草稿作废，等学生重新匹配
    assert "Database course project" in app.text_area(key="statements").value
    goto(app, "① 材料与台账")
    assert any("Database course project" in item.value for item in app.markdown)
    goto(app, "② 导师匹配")
    assert any("材料已更新" in info.value for info in app.info)


def test_matching_after_new_upload_does_not_crash(
    advisors_file: Path, tmp_path: Path
) -> None:
    """上传新材料后再次匹配，不能因为清理了导师索引状态而崩溃。"""
    app = run_matching_flow(
        AppTest.from_file(str(APP), default_timeout=30).run(),
        target="信息检索",
        statement="完成信息检索方向的课程项目",
    )
    assert app.session_state["result"] is not None

    content = make_pdf(tmp_path / "new.pdf", ["Database course project"])
    upload(app, "new.pdf", content)
    app.button(key="run_matching").click().run()

    assert not app.exception
    assert app.session_state["result"] is not None


def test_uploaded_english_pdf_is_parsed(advisors_file: Path, tmp_path: Path) -> None:
    lines = [
        "Alex Chen   Phone: +86 138 0000 0004   Email: alex.chen@example.com",
        "EDUCATION",
        "Example University, B.Eng. in Computer Science, 2022-2026",
        "PROJECTS",
        "Real-time object detection on edge devices",
    ]
    content = make_pdf(tmp_path / "en.pdf", lines)
    app = upload(AppTest.from_file(str(APP), default_timeout=30).run(), "en.pdf", content)

    value = app.text_area(key="statements").value
    assert "Real-time object detection" in value
    assert "EDUCATION" not in value
    assert "Example University" not in value
    assert app.session_state["suggested_signature"] == "Alex Chen　Example University"


def test_pdf_without_text_names_the_file(advisors_file: Path, tmp_path: Path) -> None:
    content = make_pdf(tmp_path / "scan.pdf")
    app = upload(AppTest.from_file(str(APP), default_timeout=30).run(), "scan.pdf", content)
    accept_privacy_notice(app)
    app.button(key="run_matching").click().run()

    assert not app.exception
    assert any(
        "已收到《scan.pdf》" in error.value and "扫描版" in error.value
        for error in app.error
    )


def test_parse_failure_is_reported(
    advisors_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import advisor_match.product.materials as materials

    def boom(data: bytes) -> tuple[str, list[str]]:
        raise ValueError("boom")

    monkeypatch.setattr(materials, "extract_pdf_text", boom)
    content = make_pdf(tmp_path / "resume.pdf", ["Information retrieval course project"])
    app = upload(AppTest.from_file(str(APP), default_timeout=30).run(), "resume.pdf", content)

    assert not app.exception
    assert any("解析失败" in caption.value for caption in app.caption)
    accept_privacy_notice(app)
    app.button(key="run_matching").click().run()
    assert any("解析失败" in error.value for error in app.error)


def test_missing_data_falls_back_to_demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AM_ADVISORS_PATH", str(tmp_path / "missing.jsonl"))
    monkeypatch.setenv("AM_DISABLE_VECTOR", "1")
    monkeypatch.setenv("AM_DISABLE_LLM", "1")
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    accept_privacy_notice(app)
    app.text_input(key="targets").set_value("信息检索")
    app.text_area(key="statements").set_value("完成信息检索方向的课程项目")
    app.button(key="run_matching").click().run()
    assert not app.exception
    assert any("虚构导师演示" in warning.value for warning in app.warning)
