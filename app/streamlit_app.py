"""Streamlit 界面：真实导师数据 → 匹配 → 草稿 → 逐段确认。

界面只做三件事：展示依据、让学生做决定、生成可粘贴的纯文本。
这里**没有发送按钮**——不是遗漏，是设计。

数据文件默认读 ``data/processed/advisors.jsonl``（本地生成、不入库）；
找不到时退回两位虚构导师，仅用于演示界面，并明确标注。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import streamlit as st
from pydantic import ValidationError

from advisor_match.config import settings
from advisor_match.email.confirm import (
    build_record,
    mark_confirmed,
    save_confirmation,
)
from advisor_match.email.draft import render_plain_text
from advisor_match.email.validator import audit_refs, sentence_origin, validate_draft
from advisor_match.guards.placeholders import (
    PlaceholderVault,
    build_vault,
    mask_model_text,
)
from advisor_match.guards.recipient import check_recipient
from advisor_match.ingest.advisors import load_advisors
from advisor_match.llm.client import get_client
from advisor_match.pipeline import EmailResult, RecipientMismatch, run_email, run_matching
from advisor_match.product.export import confirmation_json, match_result_json
from advisor_match.product.extraction import extract_records
from advisor_match.product.materials import (
    MAX_CHARS,
    decode_material,
    extract_academic_info,
    extract_docx_text,
    extract_pdf_text,
    extract_signature,
    is_academic_statement,
    redact_material,
    statements_from_text,
    upload_token,
)
from advisor_match.ranking.compare import compare_advisors
from advisor_match.retrieval.index import AdvisorIndex
from advisor_match.retrieval.vector import load_embedding
from advisor_match.tag_groups import canonical_directions, direction_options
from advisor_match.schemas import (
    Advisor,
    AdvisorContact,
    LedgerRecord,
    SourceRef,
    StudentProfile,
)

st.set_page_config(page_title="推研导师匹配与自荐邮件 Agent", layout="wide")
st.markdown(
    """
    <style>
    /* 提示框停留约 3 秒后淡出，与 Streamlit 的自动关闭衔接 */
    @keyframes am-toast-fade {
        0%, 70% { opacity: 1; }
        100% { opacity: 0; }
    }
    [data-testid="stToast"] {
        animation: am-toast-fade 4s ease-in forwards;
    }
    /* 侧栏隐私提示与控件正文保持一致，避免提示块字号偏大 */
    [data-testid="stSidebar"] [data-testid="stAlert"] p {
        font-size: 0.875rem;
        line-height: 1.55;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

PROCESSED_DATA = "data/processed/advisors.jsonl"
PUBLIC_DATA = "data/public/advisors_2027.jsonl"


def resolve_data_path() -> tuple[str, str]:
    """默认数据顺序：环境变量 → 本地重建数据 → 随仓库公开快照。"""
    env_path = os.getenv("AM_ADVISORS_PATH")
    if env_path:
        return env_path, "本地数据"
    if Path(PROCESSED_DATA).exists():
        return PROCESSED_DATA, "本地数据"
    if Path(PUBLIC_DATA).exists():
        return PUBLIC_DATA, "公开数据"
    return PUBLIC_DATA, "演示数据"

# 台账解析与草稿生成都是同步阻塞的：先用一次 rerun 渲染“禁用”状态，再执行调用。
BUSY = bool(
    st.session_state.get("pending_generation")
    or st.session_state.get("pending_extract")
    or st.session_state.get("pending_matching")
    or st.session_state.get("pending_comparison")
)

# 解析结果在控件创建之前写入，避免“widget 实例化后不能再改 session_state”。
upload_result = st.session_state.pop("upload_result", None)
if upload_result is not None:
    st.session_state["statements"] = upload_result["statements"]
    if upload_result.get("targets"):
        current_targets = st.session_state.get("targets", "")
        if (
            not current_targets.strip()
            or current_targets == upload_result.get("targets_before")
        ):
            st.session_state["targets"] = upload_result["targets"]

# 能力默认自动启用：有 key 用模型，有本地模型用向量；测试用环境变量关闭。
USE_VECTOR = os.getenv("AM_DISABLE_VECTOR", "0") != "1"
USE_LLM = bool(settings.llm_api_key) and os.getenv("AM_DISABLE_LLM", "0") != "1"
USE_LLM_EXTRACT = USE_LLM
USE_LLM_RERANK = USE_LLM
CONFIRMATION_LOG = Path(
    os.getenv("AM_CONFIRMATIONS_PATH", "data/processed/confirmations.jsonl")
)


def session_vault() -> PlaceholderVault | None:
    """当前材料的本地占位符映射；纯手写材料时从陈述里兜底收集。"""
    data = st.session_state.get("placeholder_vault")
    if data is not None:
        return PlaceholderVault.from_dict(data)
    statements_text = str(st.session_state.get("statements", "") or "")
    return build_vault(statements_text) if statements_text.strip() else None


def render_advisor_meta(advisor) -> None:
    """导师信息必须带来源与截止日期；招生状态只写"具资格"，不写名额。"""
    st.caption(
        f"{advisor.unit or '单位未收录'}　{advisor.title or ''}　"
        f"{advisor.email or '邮箱未收录'}"
    )
    if advisor.fetched_at:
        st.caption(f"信息截止：{advisor.fetched_at.isoformat()}")
    if advisor.admissions:
        st.caption("招生资格：2027 招生目录在列，名额未公布")
        for admission in advisor.admissions[:3]:
            detail = "仅推免" if admission.only_recommendation else ""
            notes = "；".join(admission.notes)
            suffix = "；".join(item for item in (detail, notes) if item)
            st.caption(
                f"· {admission.program_name} / {admission.direction}"
                + (f"（{suffix}）" if suffix else "")
            )
    if advisor.profile_url:
        st.markdown(f"[系内详情页]({advisor.profile_url})")


def render_advisor_papers(advisor: Advisor, *, limit: int = 3) -> None:
    """展示导师近期论文，作为“为什么适合”的具体证据与阅读清单。"""
    if not advisor.recent_papers:
        st.caption("暂未收录近期论文，可查看导师主页了解。")
        return
    st.markdown("**近期论文（建议先读）**")
    for paper in advisor.recent_papers[:limit]:
        meta = " · ".join(
            part
            for part in (
                paper.venue,
                str(paper.year) if paper.year else "",
            )
            if part
        )
        label = f"{paper.title}（{meta}）" if meta else paper.title
        if paper.url:
            st.markdown(f"- [{label}]({paper.url})")
        else:
            st.markdown(f"- {label}")
    if len(advisor.recent_papers) > limit:
        st.caption(f"另有 {len(advisor.recent_papers) - limit} 篇，详见详情页或导师主页。")


@st.cache_data(show_spinner=False)
def load_catalog(path: str, mtime: float) -> list[Advisor]:
    return load_advisors(Path(path))


def demo_advisors() -> list[Advisor]:
    """没有导师数据时的演示对象，全部虚构。"""
    return [
        Advisor(
            name="李老师",
            affiliation="某大学计算机系",
            unit="计算机软件研究所",
            title="教授",
            email="li@example.edu.cn",
            research_tags=["信息检索", "多模态学习"],
            research_summary="研究信息检索与多模态学习。",
            sources=[SourceRef(doc_id="demo-profile", locator="研究领域", quote="信息检索，多模态学习")],
        ),
        Advisor(
            name="王老师",
            affiliation="某大学计算机系",
            unit="计算机软件研究所",
            title="副教授",
            email="wang@example.edu.cn",
            research_tags=["数据库", "数据管理"],
            research_summary="研究数据库系统与数据管理。",
            sources=[SourceRef(doc_id="demo-profile", locator="研究领域", quote="数据库，数据管理")],
        ),
    ]


@st.cache_resource(show_spinner=False)
def load_index(path: str, mtime: float, use_vector: bool) -> tuple[AdvisorIndex, bool]:
    advisors = load_advisors(Path(path))
    embedding = load_embedding() if use_vector else None
    return AdvisorIndex.build(advisors, embedding=embedding), bool(embedding)


@st.cache_data(show_spinner=False)
def read_mtime(path: str) -> float:
    return Path(path).stat().st_mtime


def ensure_index() -> tuple[AdvisorIndex, bool, str]:
    """首次匹配时才加载索引，页面本身不必等向量模型。"""
    if "advisor_index" not in st.session_state:
        data_path, source = resolve_data_path()
        if Path(data_path).exists():
            loaded_index, loaded_vector = load_index(
                data_path, read_mtime(data_path), USE_VECTOR
            )
        else:
            embedding = load_embedding() if USE_VECTOR else None
            loaded_index = AdvisorIndex.build(demo_advisors(), embedding=embedding)
            loaded_vector = bool(embedding)
            source = "演示数据"
        st.session_state["advisor_index"] = loaded_index
        st.session_state["vector_on"] = loaded_vector
        st.session_state["database_source"] = source
    index = st.session_state["advisor_index"]
    return (
        index,
        st.session_state.get("vector_on", bool(index.embedding)),
        st.session_state.get("database_source", "未知数据"),
    )


def build_profile(
    targets: list[str], interests: list[str], statements: list[str]
) -> tuple[StudentProfile, dict[str, LedgerRecord]]:
    ledger: dict[str, LedgerRecord] = {}
    for index, statement in enumerate(statements, start=1):
        record_id = f"L-{index:04d}"
        # 成绩/排名单独归为 education：邮件会写，但不参与匹配排序。
        kind = "education" if is_academic_statement(statement) else "other"
        ledger[record_id] = LedgerRecord(
            id=record_id,
            kind=kind,
            statement=statement,
            evidence=[SourceRef(doc_id="student-input", locator="手动填写", quote=statement)],
        )
    profile = StudentProfile(
        ledger=list(ledger.values()),
        target_directions=targets,
        interests=interests,
    )
    return profile, ledger


def render_advisor_library() -> None:
    """独立导师库页面：无需上传简历即可检索全部导师。"""
    catalog_path, catalog_label = resolve_data_path()
    if Path(catalog_path).exists():
        catalog = load_catalog(catalog_path, read_mtime(catalog_path))
    else:
        catalog = demo_advisors()
        catalog_label = "演示数据"
    st.subheader("导师库浏览")
    st.caption(
        f"数据来源：{catalog_label} · 共 {len(catalog)} 位导师；"
        "无需上传简历即可按方向、论文关键词检索导师。"
    )
    query = st.text_input(
        "搜索导师 / 方向 / 论文关键词",
        placeholder="例如：信息检索、强化学习、数据库、多模态",
        key="library_query",
    )
    all_tags = direction_options(catalog)
    selected_tags = st.multiselect("按研究方向筛选", all_tags, key="library_tags")

    def _matches(advisor: Advisor) -> bool:
        advisor_directions = set(canonical_directions(advisor.research_tags))
        if selected_tags and not set(selected_tags) & advisor_directions:
            return False
        keyword = query.strip().lower()
        if not keyword:
            return True
        haystack = " ".join(
            [
                advisor.name,
                advisor.title or "",
                advisor.unit or "",
                advisor.research_summary or "",
                *advisor.research_tags,
                *advisor_directions,
                *(paper.title for paper in advisor.recent_papers),
                *(admission.direction for admission in advisor.admissions),
            ]
        ).lower()
        return keyword in haystack

    filtered = [advisor for advisor in catalog if _matches(advisor)]
    st.caption(f"筛选结果：{len(filtered)} 位导师")
    if not filtered:
        st.info("没有匹配的导师，可以换一个关键词或清空筛选条件。")
    for advisor in filtered:
        header = " · ".join(
            part for part in (advisor.name, advisor.title or "", advisor.unit or "") if part
        )
        with st.expander(header):
            render_advisor_meta(advisor)
            directions = canonical_directions(advisor.research_tags)
            if directions:
                st.markdown("**研究方向**：" + "、".join(directions))
            if advisor.research_summary:
                st.write(advisor.research_summary[:400])
            if advisor.homepage:
                st.markdown(f"[导师主页]({advisor.homepage})")
            render_advisor_papers(advisor, limit=5)


DATA_PATH, DATA_LABEL = resolve_data_path()
_header_left, _header_right = st.columns([6, 1])
with _header_left:
    st.title("推研导师匹配与自荐邮件 Agent")
    st.caption("依据公开可核验的信息匹配，依据你本人的材料写邮件；判断由你核对。")
    if Path(DATA_PATH).exists():
        _catalog = load_catalog(DATA_PATH, read_mtime(DATA_PATH))
        _years = sorted({entry.year for advisor in _catalog for entry in advisor.admissions})
        _latest = max((advisor.fetched_at for advisor in _catalog if advisor.fetched_at), default=None)
        _year_text = f"{max(_years)} 招生目录" if _years else "导师公开信息"
        _date_text = f" · 信息截止 {_latest.isoformat()}" if _latest else ""
        st.caption(f"导师库：{DATA_LABEL} · {_year_text} · {len(_catalog)} 位导师{_date_text}")
    else:
        st.caption("导师库：演示数据（2 位虚构导师）")
with _header_right:
    if st.session_state.get("show_library"):
        if st.button("← 返回主流程", key="close_library", use_container_width=True):
            st.session_state["show_library"] = False
            st.session_state["section"] = st.session_state.get(
                "return_section", "① 材料与台账"
            )
            st.rerun()
    else:
        if st.button(
            "📚 导师库",
            key="open_library",
            use_container_width=True,
            disabled=BUSY,
        ):
            st.session_state["return_section"] = st.session_state.get(
                "section", "① 材料与台账"
            )
            st.session_state["show_library"] = True
            st.rerun()

# 解析台账时在主区域常驻状态条；解析完成或重跑后自动消失。
upload_status = st.empty()


def process_upload(
    name: str, raw: bytes, token: str, file_key: tuple[str, str]
) -> None:
    """解析上传文件并写入会话状态。

    调用时 ``pending_extract`` 已让分区导航锁定；失败也要清掉该标记，
    否则导航会一直停在不可点击的状态。
    """
    try:
        extra_warnings: list[str] = []
        suffix = name.lower().rsplit(".", 1)[-1]
        if suffix == "pdf":
            text, extra_warnings = extract_pdf_text(raw)
        elif suffix == "docx":
            text, extra_warnings = extract_docx_text(raw)
        else:
            text = decode_material(raw)

        # 本地保留真实材料用于署名与最终文本；展示给模型的内容用占位符并移除人口属性。
        material_clean, material_warnings = redact_material(text)
        suggested_signature = extract_signature(text)
        name = suggested_signature.split("　")[0].strip() if suggested_signature else None
        vault = build_vault(material_clean, name=name)
        preview_text, sensitive_hits = mask_model_text(material_clean, vault)
        st.session_state["placeholder_vault"] = vault.to_dict()
        st.session_state["privacy_preview"] = preview_text[:3000]
        privacy_parts = [*material_warnings]
        if sensitive_hits:
            privacy_parts.append(f"{len(sensitive_hits)} 处身份/成绩信息已替换或移除")
        st.session_state["privacy_summary"] = (
            "脱敏检查：" + "；".join(privacy_parts)
            if privacy_parts
            else "脱敏检查：未发现可识别的隐私信息；无标签自由文本仍可能漏检。"
        )

        st.session_state["suggested_signature"] = suggested_signature
        new_targets: str | None = None
        targets_before: str | None = None

        if USE_LLM_EXTRACT and settings.llm_api_key:
            with upload_status.status(
                "模型正在整理台账，约 10–30 秒，请勿关闭页面…",
                expanded=False,
            ) as status:
                result = extract_records(text, get_client())
                status.update(
                    label=f"台账整理完成：{len(result.records)} 条",
                    state="complete",
                )
            parsed = [record.statement for record in result.records]
            warnings = list(result.warnings)
            summary = f"模型整理完成：{len(result.records)} 条台账，引文已逐条校验"
            st.session_state["uploaded_records"] = [
                record.model_dump(mode="json") for record in result.records
            ]
            st.session_state["uploaded_snapshot"] = parsed

            # 自动填目标方向，但不覆盖用户手改过的内容
            suggested = ", ".join(result.directions)
            if suggested:
                current = st.session_state.get("targets", "")
                previous = st.session_state.get("targets_autofilled", "")
                if not current.strip() or current == previous:
                    new_targets = suggested
                    targets_before = current
                    st.session_state["targets_autofilled"] = suggested
                    st.session_state["targets_note"] = "已根据材料自动填写目标方向，可以直接修改。"
        else:
            # 无模型路径在本地解析：使用隐私脱敏后的真实文本，成果台账存本地原值。
            parsed, warnings = statements_from_text(material_clean)
            academic = extract_academic_info(material_clean)
            if academic is not None and academic[0] not in parsed:
                # 成绩与教育背景放一起，放在台账最前面，而不是最后一条。
                parsed.insert(0, academic[0])
            summary = f"按行解析：{len(parsed)} 条陈述"
            st.session_state.pop("uploaded_records", None)
            st.session_state.pop("uploaded_snapshot", None)
    except Exception as error:  # noqa: BLE001 - 解析失败要留下线索，不能静默留空
        print(f"[upload] parse failed: {type(error).__name__}: {error}", file=sys.stderr)
        st.session_state["upload_summary"] = "上传文件解析失败"
        st.session_state["upload_warnings"] = [
            f"解析失败（{type(error).__name__}），请重新上传，或在左侧手动填写成果陈述"
        ]
        st.session_state["upload_failed"] = file_key
        st.session_state.pop("uploaded_records", None)
        st.session_state.pop("uploaded_snapshot", None)
        st.session_state.pop("privacy_summary", None)
        st.session_state.pop("privacy_preview", None)
        st.session_state.pop("placeholder_vault", None)
    else:
        st.session_state["upload_failed"] = None
        # statements / targets 是控件 key，等下一次运行、控件创建前再写入。
        st.session_state["upload_result"] = {
            "statements": "\n".join(parsed),
            "targets": new_targets,
            "targets_before": targets_before,
        }
        st.session_state["upload_summary"] = summary
        st.session_state["upload_token"] = token
        st.session_state["upload_warnings"] = [*extra_warnings, *warnings]

        # 台账立刻换成新材料；旧的匹配与草稿作废，等学生重新点匹配。
        stored = st.session_state.get("uploaded_records")
        if stored:
            st.session_state["ledger"] = {
                item["id"]: LedgerRecord.model_validate(item) for item in stored
            }
        elif parsed:
            st.session_state["ledger"] = build_profile([], [], parsed)[1]
        else:
            st.session_state["ledger"] = {}
        # 只作废学生材料相关状态；导师索引、向量开关与数据来源属于导师侧，
        # 上传新简历时不应清掉，否则下一次 ensure_index 会拿到缺失的键。
        for stale in (
            "result",
            "profile",
            "index_size",
            "index_skipped",
            "logs",
            "drafts",
            "draft",
            "contact",
            "revision",
            "edited_total",
            "confirmation",
        ):
            st.session_state.pop(stale, None)
    finally:
        st.session_state.pop("pending_extract", None)

with st.sidebar:
    st.subheader("你的材料")
    st.info(
        "**提示：** 上传前请尽量减少与推研无关的隐私信息：身份证号、电话、微信、"
        "家庭住址、病历/健康状况等。姓名、学校、邮箱、专业与成绩属于正常申请材料，会在本地保留；"
        "调用模型前，姓名/邮箱/学分绩会替换为「[姓名]」「[邮箱]」「[学分绩]」占位符，"
        "性别、籍贯、民族、政治面貌等人口属性不发送给模型，最终文本再还原真实信息。"
        "如材料中必须出现隐私信息，建议写成“身份证号：……”“家庭住址：……”"
        "这样的“标签：值”形式，便于系统自动移除；无标签的自由文本仍可能漏检，请在匹配前自行检查。"
    )
    st.checkbox(
        "我已阅读并确认材料中不含不必要的隐私信息",
        key="privacy_ack",
    )
    # 上传控件不置灰：解析期间要保留它的文件状态，其余控件全部禁用。
    uploaded = st.file_uploader(
        "上传简历（必填，PDF / DOCX / txt / md）",
        type=["txt", "md", "pdf", "docx"],
        key="materials_upload",
        help="上传后会解析成台账；PDF 若为扫描版可能没有文字层。",
    )
    if (
        uploaded is not None
        and st.session_state.get("pending_extract") is None
    ):
        token = ""
        try:
            raw = uploaded.getvalue()
            token = upload_token(uploaded.name, uploaded.size, raw)
        except Exception as error:  # noqa: BLE001 - 会话失效时文件读不出来，界面不能崩
            print(f"[upload] read failed: {type(error).__name__}: {error}", file=sys.stderr)
            st.session_state["upload_summary"] = "上传文件读取失败"
            st.session_state["upload_warnings"] = [
                f"读取失败（{type(error).__name__}），请重新上传"
            ]
            st.session_state["upload_token"] = ""
            st.session_state.pop("uploaded_records", None)
            st.session_state.pop("uploaded_snapshot", None)

        # 解析失败后按 file_id 记住，避免每次交互都重试；重新上传同一文件会换 file_id，仍可重试。
        file_key = (getattr(uploaded, "file_id", ""), token)
        if (
            token
            and st.session_state.get("upload_token") != token
            and st.session_state.get("upload_failed") != file_key
        ):
            # 先 rerun 一次渲染禁用状态，再在下一轮解析台账。
            st.session_state["pending_extract"] = {
                "token": token,
                "name": uploaded.name,
                "raw": raw,
                "file_key": file_key,
            }
            st.rerun()

    if st.session_state.get("upload_summary"):
        st.caption(st.session_state["upload_summary"])
    for warning in st.session_state.get("upload_warnings", []):
        st.caption(f"· {warning}")
    if st.session_state.get("privacy_summary"):
        st.caption(st.session_state["privacy_summary"])
    if st.session_state.get("privacy_preview"):
        with st.expander("查看脱敏后文本（模型将看到的内容）"):
            st.text_area(
                "脱敏预览",
                value=st.session_state["privacy_preview"],
                height=180,
                disabled=True,
                label_visibility="collapsed",
            )
    st.caption("上传后会自动整理台账；启用模型时先脱敏，约 10–30 秒。")

    target_text = st.text_input(
        "目标方向（可选，逗号分隔）",
        placeholder="可留空，上传材料后会自动填写",
        key="targets",
        help="用于召回导师；留空时只靠材料陈述召回。上传后可用模型推断。",
    )
    if st.session_state.get("targets_note"):
        st.caption(st.session_state["targets_note"])

    interest_text = st.text_input(
        "研究兴趣（可选，逗号分隔）",
        placeholder="可选，例如：大模型, 检索增强",
        key="interests",
    )

    statement_text = st.text_area(
        "成果陈述（必填，每行一条）",
        placeholder=(
            "每行一条，例如：\n完成多模态检索增强生成的课程项目\n"
            "以二作身份发表 ACL Findings 2025 论文"
        ),
        height=120,
        key="statements",
        help="上传文件会自动填入；也可以直接手写。",
    )

    start = st.button(
        "开始匹配",
        type="primary",
        key="run_matching",
        disabled=BUSY or bool(st.session_state.get("show_library")),
    )

    st.divider()
    st.caption(f"召回上限 {settings.retrieval.recall_k}，主榜 {settings.retrieval.keep_k}")
    st.caption("本应用不具备发信权限。")

# 导师库作为独立页面展示；此时侧栏仍保持挂载，避免文件上传状态被重置。
if st.session_state.get("show_library"):
    render_advisor_library()
    st.stop()

statements = [line.strip() for line in statement_text.splitlines() if line.strip()]
targets = [item.strip() for item in target_text.split(",") if item.strip()]
interests = [item.strip() for item in interest_text.split(",") if item.strip()]

# 匹配、解析台账或生成草稿进行中，只锁住分区导航。
section = st.radio(
    "页面",
    ["① 材料与台账", "② 导师匹配", "③ 邮件草稿"],
    horizontal=True,
    label_visibility="collapsed",
    key="section",
    disabled=bool(start and statements) or BUSY,
)

pending = st.session_state.get("pending_extract")
if pending is not None:
    process_upload(
        pending["name"], pending["raw"], pending["token"], pending["file_key"]
    )
    st.rerun()


if start:
    if not st.session_state.get("privacy_ack"):
        st.error("请先阅读侧栏隐私提示并勾选确认，再开始匹配。")
    elif uploaded is None and not statements:
        st.error("请先上传简历 PDF；如果没有文件，也可以手动填写成果陈述。")
    elif not statements:
        name = uploaded.name if uploaded is not None else "上传的文件"
        summary = st.session_state.get("upload_summary")
        hint = f"（{summary}）" if summary else ""
        st.error(
            f"已收到《{name}》{hint}，但没有解析出陈述。"
            "如果 PDF 是扫描版（没有文字层），请换文字版；"
            "也可以在左侧「成果陈述」里手动补充一条。"
        )
    else:
        too_long = [
            (line_number, len(line))
            for line_number, line in enumerate(statements, start=1)
            if len(line) > MAX_CHARS
        ]
        if too_long:
            detail = "、".join(
                f"第 {line_number} 条（{length} 字）"
                for line_number, length in too_long[:3]
            )
            st.error(f"以下陈述超过 {MAX_CHARS} 字，请拆分或精简后重试：{detail}。")
            st.stop()
        # 先 rerun 一次渲染禁用态（导师库按钮、导航、开始匹配均置灰），再执行匹配。
        st.session_state["pending_matching"] = True
        st.rerun()

if st.session_state.get("pending_matching"):
    try:
        stored = st.session_state.get("uploaded_records")
        snapshot = st.session_state.get("uploaded_snapshot")
        if stored and snapshot and statements == snapshot:
            ledger = {
                item["id"]: LedgerRecord.model_validate(item) for item in stored
            }
            profile = StudentProfile(
                ledger=list(ledger.values()),
                target_directions=targets,
                interests=interests,
            )
        else:
            profile, ledger = build_profile(targets, interests, statements)
        first_run = "advisor_index" not in st.session_state
        if first_run:
            message = (
                "首次匹配：正在加载导师索引并调用模型重排，约 30–90 秒…"
                if USE_LLM_RERANK
                else "首次匹配：正在加载导师索引并召回，约 5–10 秒…"
            )
        elif USE_LLM_RERANK:
            message = "模型重排中，约 30–90 秒，请勿关闭页面…"
        else:
            message = "正在召回与重排…"
        with st.spinner(message):
            index, vector_on, database_source = ensure_index()
            result, logs = run_matching(
                profile,
                index,
                llm=get_client() if USE_LLM_RERANK else None,
                rerank_mode="hybrid",
                vault=session_vault(),
            )
        matched_count = len(result.core) + len(result.adjacent) + len(result.needs_support)
        extra = f"，另有 {len(result.recall_only)} 位仅方向相关" if result.recall_only else ""
        st.session_state["match_toast"] = (
            f"匹配完成：{matched_count} 位导师进入推荐{extra}。"
        )

        st.session_state.update(
            {
                "result": result,
                "ledger": ledger,
                "profile": profile,
                "index_size": len(index.advisors),
                "index_skipped": len(index.skipped),
                "vector_on": vector_on,
                "logs": logs,
                "database_source": database_source,
            }
        )
        st.session_state["drafts"] = {}
        for stale in (
            "draft",
            "contact",
            "revision",
            "edited_total",
            "confirmation",
            "comparison_analysis",
            "pending_comparison",
        ):
            st.session_state.pop(stale, None)
    finally:
        st.session_state.pop("pending_matching", None)
    # 重跑一次：重新渲染已启用的分区导航，并显示上一步准备的完成提示。
    st.rerun()

result = st.session_state.get("result")
ledger = st.session_state.get("ledger") or {}

if result is not None and st.session_state.get("database_source") == "演示数据":
    st.warning("未找到导师数据文件，当前使用两位虚构导师演示。")
if message := st.session_state.pop("match_toast", None):
    st.toast(message, icon="✅")

if section == "① 材料与台账":
    st.subheader("成果台账")
    if ledger:
        lines = ["| ID | 陈述 | 原文 |", "| --- | --- | --- |"]
        for record in ledger.values():
            statement = record.statement.replace("|", chr(92) + "|")
            source = f"{record.evidence[0].doc_id} · {record.evidence[0].locator}".replace("|", chr(92) + "|")
            lines.append(f"| {record.id} | {statement} | {source} |")
        st.markdown("\n".join(lines))
    else:
        st.info("在左侧填写材料并点击「开始匹配」。")

if section == "② 导师匹配":
    if result is None:
        if st.session_state.get("ledger"):
            st.info("材料已更新，请点击左侧「开始匹配」生成推荐。")
        else:
            st.info("尚未开始匹配。")
    else:
        if not (result.core or result.adjacent or result.needs_support):
            stage_logs = {log.stage: log for log in st.session_state.get("logs", [])}
            if stage_logs.get("recall") and stage_logs["recall"].output_count == 0:
                st.info(
                    "召回没有候选：目标方向与导师库的词汇差异太大，或该方向没有导师。"
                    "可以换更常见的方向词，或补充研究兴趣。"
                )
            else:
                rerank_log = stage_logs.get("rerank")
                count = rerank_log.input_count if rerank_log else 0
                st.info(
                    f"召回到 {count} 位导师，但没有任何判断能绑定到你的台账。"
                    "请确认陈述里写到了具体研究方向或项目；系统不会生成没有依据的推荐。"
                )

        for tier, label in (
            ("core", "核心契合"),
            ("adjacent", "相邻方向"),
            ("needs_support", "需要补充"),
        ):
            matches = getattr(result, tier)
            if not matches:
                continue
            st.markdown(f"### {label}（{len(matches)} 位）")
            for match in matches:
                flag = "　`探索位`" if match.advisor.name in result.exploration else ""
                with st.expander(f"{match.advisor.name} · {len(match.match_points)} 条依据{flag}"):
                    advisor = match.advisor
                    render_advisor_meta(advisor)
                    if advisor.research_tags:
                        st.markdown("**研究方向**：" + "、".join(advisor.research_tags))
                    for point in match.match_points:
                        st.write(f"· {point.statement}")
                        st.caption("我的依据：" + "、".join(point.student_ledger_refs))
                        if point.advisor_refs:
                            ref = point.advisor_refs[0]
                            st.caption(f"导师依据：{ref.quote}（{ref.locator}）")
                    for gap in match.gaps:
                        st.write(f"· 需要补充：{gap.statement}")
                    render_advisor_papers(advisor, limit=3)

        if result.recall_only:
            st.markdown("### 其他召回候选（未进入三档）")
            st.caption(
                "这些导师被系统召回但没有进入前三档，仅供你自行判断；"
                "不会为它们生成邮件草稿。"
            )
            for match in result.recall_only:
                with st.expander(match.advisor.name):
                    render_advisor_meta(match.advisor)
                    for point in match.match_points:
                        st.write(f"· {point.statement}")
                    for gap in match.gaps:
                        st.write(gap.statement)

        if result.excluded:
            with st.expander(f"未列入（{len(result.excluded)} 位）"):
                for name, reason in result.excluded.items():
                    st.caption(f"{name}：{reason}")

        # ---- 多导师对比（默认取前 3 位，不需要额外输入） ----
        selected_matches = [
            *result.core,
            *result.adjacent,
            *result.needs_support,
        ]
        if len(selected_matches) >= 2:
            st.markdown("### 多导师对比")
            match_by_name = {match.advisor.name: match for match in selected_matches}
            options = [match.advisor.name for match in selected_matches]

            def _clear_comparison() -> None:
                st.session_state.pop("comparison_analysis", None)

            compare_names = st.multiselect(
                "选择对比导师",
                options,
                default=options[:3],
                key="compare_advisors",
                disabled=BUSY,
                on_change=_clear_comparison,
            )

            def cell(text: str) -> str:
                return " ".join(str(text).split()).replace("|", "/")

            if compare_names:
                rows = [
                    "| 导师 | 档位 | 匹配依据 | 需要补充 | 导师论文/方向证据 | 招生与联系 |",
                    "| --- | --- | --- | --- | --- | --- |",
                ]
                tier_names = {
                    "core": "核心契合",
                    "adjacent": "相邻方向",
                    "needs_support": "需要补充",
                }
                for name in compare_names:
                    m = match_by_name.get(name)
                    if m is None:
                        continue
                    advisor = m.advisor
                    reason = "；".join(point.statement for point in m.match_points[:2]) or "—"
                    gaps = "；".join(gap.statement for gap in m.gaps[:2]) or "—"
                    evidence = "；".join(
                        f"{point.advisor_refs[0].quote}"
                        for point in m.match_points[:3]
                        if point.advisor_refs
                    ) or "—"
                    admissions = "、".join(
                        dict.fromkeys(a.direction for a in advisor.admissions)
                    )[:60] or "未收录"
                    contact = advisor.email or "邮箱未收录"
                    if advisor.profile_url:
                        contact += f" / [详情页]({advisor.profile_url})"
                    rows.append(
                        "| "
                        + " | ".join(
                            [
                                advisor.name,
                                tier_names.get(m.tier, m.tier),
                                cell(reason),
                                cell(gaps),
                                cell(evidence),
                                cell(f"{admissions}；{contact}"),
                            ]
                        )
                        + " |"
                    )
                st.markdown("\n".join(rows))

                if st.button(
                    "🤖 生成多导师对比分析",
                    key="generate_comparison",
                    disabled=BUSY,
                ):
                    # 先 rerun 渲染禁用态（导师库按钮、导航、对比按钮全部置灰），再调用模型。
                    st.session_state["pending_comparison"] = {"names": list(compare_names)}
                    st.rerun()

                pending_compare = st.session_state.get("pending_comparison")
                if pending_compare:
                    try:
                        pending_names = pending_compare.get("names", [])
                        chosen = [
                            match_by_name[name]
                            for name in pending_names
                            if name in match_by_name
                        ]
                        with st.spinner(
                            "模型正在对比分析…" if USE_LLM else "正在整理对比分析…"
                        ):
                            analysis = compare_advisors(
                                chosen,
                                profile=st.session_state.get("profile"),
                                ledger=st.session_state.get("ledger") or {},
                                llm=get_client() if USE_LLM else None,
                                vault=session_vault(),
                            )
                        st.session_state["comparison_analysis"] = {
                            "names": list(pending_names),
                            "result": analysis,
                        }
                    finally:
                        st.session_state.pop("pending_comparison", None)
                    st.rerun()

                saved_analysis = st.session_state.get("comparison_analysis")
                if saved_analysis and saved_analysis.get("names") == list(compare_names):
                    analysis = saved_analysis["result"]
                    st.markdown("#### 对比分析结论")
                    st.caption(
                        "本次分析对象：" + "、".join(saved_analysis.get("names", []))
                    )
                    if analysis.used_llm:
                        st.caption("由模型基于上方台账、匹配依据与导师公开信息生成，请结合原文核对。")
                    else:
                        st.caption("未启用模型或模型不可用时的规则版对比。")
                    if analysis.overview:
                        st.info(analysis.overview)
                    for item in analysis.advisors:
                        with st.expander(item.name, expanded=True):
                            if item.fit_summary:
                                st.write(item.fit_summary)
                            if item.strengths:
                                st.markdown("**优势与依据**")
                                for text in item.strengths:
                                    st.markdown(f"- {text}")
                            if item.gaps:
                                st.markdown("**需要补强**")
                                for text in item.gaps:
                                    st.markdown(f"- {text}")
                            if item.best_for:
                                st.caption(f"更适合：{item.best_for}")
                    if analysis.recommendation:
                        st.markdown("**优先联系顺序与理由**")
                        st.write(analysis.recommendation)
                    if analysis.next_steps:
                        st.markdown("**下一步建议**")
                        for text in analysis.next_steps:
                            st.markdown(f"- {text}")

        st.download_button(
            "下载匹配结果（JSON）",
            data=match_result_json(result),
            file_name="match_result.json",
            mime="application/json",
            key="download_match",
        )

if section == "③ 邮件草稿":
    if result is None:
        st.info("先完成匹配，再选择一位导师生成草稿。")
    else:
        selected = [*result.core, *result.adjacent, *result.needs_support]
        names = [match.advisor.name for match in selected]
        if not names:
            st.warning("当前没有可写的导师。")
        else:
            drafts: dict[str, dict] = st.session_state.setdefault("drafts", {})
            if drafts:
                st.caption("已保存草稿：" + "、".join(drafts))

            name = st.selectbox("选择导师", names, key="advisor_select")
            match = selected[names.index(name)]
            advisor = match.advisor
            entry = drafts.get(name)

            suggested = st.session_state.get("suggested_signature")
            if suggested:
                current = st.session_state.get("signature", "")
                previous = st.session_state.get("signature_autofilled", "")
                if not current.strip() or current == previous:
                    st.session_state["signature"] = suggested
                    st.session_state["signature_autofilled"] = suggested

            signature = st.text_input(
                "署名（只用于生成草稿，不保存）",
                placeholder="张三　计算机系 2023 级",
                key="signature",
                help="从简历自动填写姓名与学校/院系，可直接修改。",
            )
            if suggested:
                st.caption("署名已根据简历自动填写姓名与学校/院系，可直接修改。")
            points_text = st.text_area(
                "你自己的想法（可选，每行一句；只保留能对上台账的句子）",
                height=90,
                key="points",
            )
            generate = st.button("生成草稿", key="generate_draft")

            if generate:
                if not advisor.email:
                    st.error("该导师邮箱未收录，无法确定收件人。")
                else:
                    try:
                        # 先校验邮箱格式，避免到 pending 分支才抛未捕获的 ValidationError。
                        AdvisorContact(display_name=advisor.name, email=advisor.email)
                    except ValidationError:
                        st.error("该导师邮箱格式不正确，无法确定收件人。")
                    else:
                        # 先记住输入并 rerun：下一次运行会把控件全部置灰，再开始调用模型。
                        st.session_state["pending_generation"] = {
                            "name": name,
                            "points": points_text,
                            "signature": signature,
                        }
                        st.rerun()

            if st.session_state.get("draft_error"):
                st.error(st.session_state.pop("draft_error"))

            pending = st.session_state.get("pending_generation")
            if pending:
                name = pending["name"]
                match = selected[names.index(name)]
                advisor = match.advisor
                try:
                    contact = AdvisorContact(display_name=advisor.name, email=advisor.email)
                except ValidationError:
                    st.session_state["draft_error"] = "导师邮箱格式不正确，无法确定收件人。"
                    st.session_state.pop("pending_generation", None)
                    st.rerun()

                message = (
                    "模型正在生成草稿，约 10–20 秒，请勿关闭页面…"
                    if USE_LLM
                    else "正在生成草稿…"
                )
                try:
                    with st.spinner(message):
                        email_result = run_email(
                            match,
                            contact,
                            ledger,
                            student_points=[
                                line.strip()
                                for line in pending["points"].splitlines()
                                if line.strip()
                            ],
                            student_signature=pending["signature"],
                            llm=get_client() if USE_LLM else None,
                            vault=session_vault(),
                        )
                except RecipientMismatch as error:
                    st.session_state["draft_error"] = f"收件人核对未通过：{error}"
                    st.session_state.pop("pending_generation", None)
                    st.rerun()
                except Exception as error:  # noqa: BLE001 - 失败也要恢复可点击状态
                    print(
                        f"[draft] generation failed: {type(error).__name__}: {error}",
                        file=sys.stderr,
                    )
                    st.session_state["draft_error"] = (
                        f"生成失败（{type(error).__name__}），请重试。"
                    )
                    st.session_state.pop("pending_generation", None)
                    st.rerun()
                else:
                    st.session_state["draft_seq"] = (
                        st.session_state.get("draft_seq", 0) + 1
                    )
                    entry = {
                        "result": email_result,
                        "contact": contact,
                        "generation": st.session_state["draft_seq"],
                        "revision": 0,
                        "edited_total": 0,
                        "confirmation": None,
                    }
                    drafts[name] = entry
                    st.session_state.pop("pending_generation", None)
                    # 生成和渲染分开：下一次运行一次性铺开草稿，避免边生成边往下刷。
                    st.rerun()

            if entry is not None:
                if st.button("清除该导师草稿", key="clear_draft"):
                    drafts.pop(name, None)
                    st.rerun()
                email_result = entry["result"]
                draft = email_result.draft
                st.markdown(f"**主题：** {draft.subject}")
                st.caption(
                    f"校验：保留 {len(email_result.report.kept)} 句，"
                    f"丢弃无据陈述 {len(email_result.report.dropped)} 句"
                )

                revision = entry["revision"]
                generation = entry.get("generation", 0)
                role_labels = {
                    "greeting": "开头：问候与来意",
                    "fit": "个人情况与契合点",
                    "gap": "差距与补充",
                    "closing": "结尾：祝好与署名",
                }
                for paragraph in draft.paragraphs:
                    section = f"{name}-{generation}-{revision}-{paragraph.role}"
                    head_text, head_check = st.columns([5, 1])
                    with head_text:
                        st.markdown(f"**{role_labels.get(paragraph.role, paragraph.role)}**")
                    with head_check:
                        st.checkbox(
                            "已核对本段",
                            key=f"ack-{section}",
                            help="确认整段内容与材料和你的本意一致；每段勾选后才能完成确认。",
                        )
                    for index, sentence in enumerate(paragraph.sentences):
                        sid = f"{name}-{generation}-{revision}-{paragraph.role}-{index}"
                        col_text, col_ops = st.columns([5, 1])
                        with col_text:
                            st.text_area(
                                "句子",
                                value=sentence.text,
                                key=f"edit-{sid}",
                                height=70,
                                label_visibility="collapsed",
                            )
                            if sentence.ledger_refs:
                                origins = sentence_origin(sentence, ledger)
                                st.caption(
                                    "依据："
                                    + "；".join(f"{item.id} {item.statement}" for item in origins)
                                )
                            elif sentence.kind != "fact":
                                st.caption("非事实陈述（不绑定台账）")
                        with col_ops:
                            st.checkbox(
                                "删除",
                                key=f"del-{sid}",
                                help="勾选后点「完成确认」时移除这句。",
                            )

                if st.button("完成确认并生成文本", key="confirm_draft"):
                    new_paragraphs = []
                    edited = 0
                    all_acknowledged = True
                    for paragraph in draft.paragraphs:
                        section = f"{name}-{generation}-{revision}-{paragraph.role}"
                        kept = []
                        for index, sentence in enumerate(paragraph.sentences):
                            sid = f"{name}-{generation}-{revision}-{paragraph.role}-{index}"
                            text = str(st.session_state.get(f"edit-{sid}", sentence.text)).strip()
                            if st.session_state.get(f"del-{sid}") or not text:
                                continue
                            if text != sentence.text:
                                edited += 1
                            kept.append(sentence.model_copy(update={"text": text}))
                        if kept:
                            if not st.session_state.get(f"ack-{section}", False):
                                all_acknowledged = False
                            new_paragraphs.append(paragraph.model_copy(update={"sentences": kept}))

                    if not new_paragraphs:
                        st.error("至少要保留一句。")
                    elif not all_acknowledged:
                        st.error("请先逐段勾选「已核对」，确认每段都与材料和你的本意一致。")
                    else:
                        updated = draft.model_copy(update={"paragraphs": new_paragraphs})
                        updated, report = validate_draft(updated, ledger)
                        if report.dropped:
                            entry["result"] = EmailResult(draft=updated, report=report)
                            st.session_state["draft_error"] = (
                                f"有 {len(report.dropped)} 句因缺少可核验依据被删除，"
                                "请检查后再确认。"
                            )
                            st.rerun()

                        issues = check_recipient(
                            updated,
                            entry["contact"],
                            expected_name=advisor.name,
                            expected_email=advisor.email,
                        )
                        if issues:
                            st.error(
                                "收件人核对未通过："
                                + "；".join(issue.message for issue in issues)
                            )
                        else:
                            mark_confirmed(updated, all_sentences_confirmed=all_acknowledged)
                            record = build_record(
                                updated,
                                entry["contact"],
                                refs_used=audit_refs(updated, ledger),
                                edited=entry["edited_total"] + edited,
                            )
                            save_confirmation(record, CONFIRMATION_LOG)
                            entry["result"] = EmailResult(draft=updated, report=report)
                            entry["edited_total"] += edited
                            entry["revision"] += 1
                            entry["confirmation"] = record
                            entry["just_confirmed"] = True
                            st.rerun()

                saved = entry.get("confirmation")
                if saved is not None:
                    if entry.pop("just_confirmed", False):
                        st.toast(
                            f"已留痕：{saved.advisor_name}，{saved.sentence_count} 句，"
                            f"{len(saved.refs_used)} 条台账依据",
                            icon="✅",
                        )
                    st.text_area(
                        "复制到你自己的邮件客户端（本应用不会发送）",
                        value=render_plain_text(draft, ledger, vault=session_vault()),
                        height=320,
                    )
                else:
                    st.info("确认内容与材料一致后，点击「完成确认」生成留痕与可粘贴文本。")
                    st.text_area(
                        "草稿预览",
                        value=render_plain_text(draft, ledger, vault=session_vault()),
                        height=320,
                        disabled=True,
                    )

                st.download_button(
                    "下载草稿（txt）",
                    data=render_plain_text(draft, ledger, vault=session_vault()),
                    file_name=f"draft_{name}.txt",
                    mime="text/plain",
                    key=f"download_draft_{name}",
                )
                if saved is not None:
                    st.download_button(
                        "下载确认记录（JSON）",
                        data=confirmation_json(saved),
                        file_name=f"confirmation_{name}.json",
                        mime="application/json",
                        key=f"download_confirmation_{name}",
                    )
