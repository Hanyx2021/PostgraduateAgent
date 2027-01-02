# 导师公开数据说明（Data Card）

## 文件

- `data/public/advisors_2027.jsonl`：2027 招生目录周期的导师公开信息快照（67 位，约 1 MB），随仓库分发，用于“开箱即用”的公开版。

## 来源与范围

- 院系：清华大学计算机科学与技术系
- 招生信息：2027 年招生目录（学硕/专硕/直博等方向记录共 378 条，含仅推免、明示限制等）
- 教师信息：院系公开教师名录与个人详情页（研究方向、职称、单位、公开工作邮箱、主页）
- 论文信息：OpenAlex / 教师公开主页提供的论文题录与摘要，共 533 篇
- 抓取/整理时间：2026-11-17

## 字段

`name`、`aliases`、`affiliation`、`unit`、`title`、`email`、`profile_url`、`homepage`、
`research_tags`、`research_summary`、`recent_papers`、`admissions`、`recruiting`、`fetched_at`、`sources`。

- 只收录公开的院系工作信息；**不收录个人手机号、住址、身份证号等隐私信息**。
- `admissions` 只表示“2027 招生目录在列”，不代表名额；页面展示时以目录原文和截止日期为准。
- 公开工作邮箱来自院系公开页面，仅用于学生的自荐联系草稿，系统不会自动发送邮件。

## 使用与更新

```bash
# 使用随仓库提供的快照（默认自动加载）
streamlit run app/streamlit_app.py

# 用最新招生目录重建本地数据（需联网，抓取遵守 robots 与请求间隔）
python -m advisor_match.ingest.rebuild --catalog-url "<2027 招生目录 URL>"
```

默认数据查找顺序：`AM_ADVISORS_PATH` → `data/processed/advisors.jsonl` → `data/public/advisors_2027.jsonl` → 两位虚构导师演示。

## 纠错与删除

若导师信息有变动或希望更正/删除公开条目，请提交 issue 或直接更新数据文件；数据仅供推研信息检索参考，最终请以院系官网和招生目录最新信息为准。
