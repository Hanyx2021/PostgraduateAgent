# 推研导师匹配与自荐邮件 Agent

推研季里，学生要在招生目录、导师主页和论文之间来回比对，再凭印象写一封自荐邮件。这个项目把这段流程做成一条可核验的流水线：以 2027 招生目录为主表建立导师库，用学生自己的成果台账做混合召回与证据化匹配，再把每条推荐理由和每句邮件绑定到原文；系统不预测录取概率，也不发送邮件，最终由学生确认并手动发送。

- 每条推荐、每句事实都能回溯到原文，找不到依据的句子会被丢弃
- 本地保留真实材料；调模型前脱敏与推研无关的隐私信息，移除性别/籍贯/民族/政治面貌等人口属性，姓名、邮箱、学分绩替换为 `[姓名]`、`[邮箱]`、`[学分绩]` 占位符，最终文本再还原；界面提供“模型将看到的内容”预览
- 不自动发送；收件人、导师、正文称呼三重核对，确认行为本地留痕
- 没有模型或向量模型时自动降级，主流程仍可运行

## 快速开始

### 0. 获取代码

```bash
git clone https://github.com/Hanyx2021/PostgraduateAgent.git
cd PostgraduateAgent
```

### 1. 环境

需要 Python 3.11+。

仓库自带 2027 招生目录公开快照 `data/public/advisors_2027.jsonl`（67 位导师，约 1MB，来源与字段见 [docs/data-card.md](docs/data-card.md)），克隆后无需重建导师库即可打开使用。

```bash
python -m venv .venv
.venv/Scripts/activate          # Windows；macOS/Linux 用 source .venv/bin/activate
pip install -e ".[dev]"         # 基础依赖 + 测试
# 需要本地向量召回时再装（torch 较大，可选）：
# pip install -e ".[embeddings]"
```

### 2. 本地配置

复制 `.env.example` 为 `.env`，填写需要的 key（`.env` 已 gitignore，不会入库）：

```dotenv
# 导师论文（可选）
AM_OPENALEX_KEY=

# 模型（可选；不配置时邮件用模板、重排用规则版）
AM_LLM_PROVIDER=deepseek
AM_LLM_BASE_URL=https://api.deepseek.com
AM_LLM_MODEL=deepseek-flash
AM_LLM_API_KEY=
```

### 3. 向量模型（可选，约 95MB）

```bash
pip install -e ".[embeddings]"
python -c "from modelscope import snapshot_download; snapshot_download('BAAI/bge-small-zh-v1.5', local_dir='data/models/bge-small-zh-v1.5')"
```

没有模型时召回自动退回 BM25，主流程不受影响。

### 4. 启动界面

```bash
streamlit run app/streamlit_app.py
```

如果提示找不到 `advisor_match`，先执行 `pip install -e .`，或临时用：

```bash
PYTHONPATH=src streamlit run app/streamlit_app.py
```

## 界面使用

打开页面时自动加载 `data/processed/advisors.jsonl`（可用 `AM_ADVISORS_PATH` 指向其他文件），
无需手动填写路径，也没有能力开关：配置了就自动使用，没配置就自动降级。

没有导师主表时，界面会退回两位虚构导师的演示模式，仍可走完整流程；真实主表按「数据准备」重建。

- 有本地向量模型 → 混合召回；没有 → 纯 BM25
- 配置了 `AM_LLM_API_KEY` → 模型整理台账、模型改写邮件、混合重排；没有 → 规则解析、模板草稿、规则重排
- 可用 `AM_DISABLE_VECTOR=1` / `AM_DISABLE_LLM=1` 关闭对应能力

左侧边栏只剩材料输入：

1. **阅读隐私提示并勾选确认**：建议材料中不要出现身份证号、电话、家庭住址、病历/健康状况等与推研无关的隐私信息；姓名、学校、邮箱、成绩等正常申请信息可以保留
2. **上传简历**（必填，PDF / DOCX / txt / md）
   - 解析后由模型整合成台账；身份证号、电话、微信、家庭住址、医疗健康记录等隐私信息会先移除再发送；性别、籍贯、民族、政治面貌等人口属性不发送给模型；姓名、邮箱、学分绩用占位符替换，模型返回后在本地/最终文本还原
   - 上传后会显示“脱敏检查”结果，并可在“查看脱敏后文本”里核对模型实际看到的内容（含占位符）
   - 自动推断并填写“目标方向”，自动从简历填写“署名”（姓名 + 学校/院系），都可手动修改
3. **成果陈述**：上传后自动填入，也可以手动补充
4. 点 **开始匹配**（未勾选隐私确认会被拦截）

仓库自带一份合成演示材料 `data/raw/demo_resume_full.txt`（姓名、电话、身份证号、地址、学校均为虚构），可直接上传体验脱敏检查、台账与匹配。

页面顶部有三个主流程分区；右上角的「📚 导师库」按钮可切换到独立的导师库页面（无需上传简历即可按方向、导师或论文关键词检索 2027 招生目录导师，查看研究方向、近期论文、招生目录信息、公开邮箱和主页）：

- **① 材料与台账**：每条陈述及其原文出处
- **② 导师匹配**：三档结果、每条理由的导师论文/招生目录证据、建议先读的近期论文、招生资格与信息截止日期；默认前 3 位可横向对比，并可点击「生成多导师对比分析」让模型基于台账与导师公开信息给出优先联系顺序、各自优势/差距与下一步建议（无模型时退回规则版）；“其他召回候选”单独列出但不生成草稿；可下载匹配结果 JSON
- **③ 邮件草稿**：
  1. 选择导师（多导师草稿分别保存，切换不丢）
  2. 在“你自己的想法”里可以写自己的主张（可选）；系统只基于你的材料和台账修改表达
  3. 生成四段式草稿（模型失败自动退回模板）
  4. 每句可以修改或勾选“删除”；每个段落（开头问候、个人情况与契合点、差距与补充、结尾祝好与署名）勾选一次“已核对本段”即可
  5. 点 **完成确认并生成文本**：一次性应用修改、重新校验收件人与证据、写入留痕，并给出可复制文本
  6. 无据句、状态升级或改错收件人都会阻止确认；可下载草稿 txt、确认记录 JSON

> 系统不会发送邮件。最后一步由学生本人复制到自己的邮件客户端。

## 数据准备

随仓库提供公开快照 `data/public/advisors_2027.jsonl`（2027 招生目录、67 位导师、533 篇近期论文），默认查找顺序为：
`AM_ADVISORS_PATH` → `data/processed/advisors.jsonl` → `data/public/advisors_2027.jsonl` → 两位虚构导师演示。

本地重建的导师主表与抓取结果在 `data/` 下，**不进仓库**：

```
data/processed/advisors.jsonl     导师主表
data/processed/profiles.json      详情页解析结果
data/processed/overrides.json     人工补录
data/processed/aliases.json       姓名别名
data/processed/openalex_authors.json  人工核对的作者 ID
data/processed/manual_papers.json     官方主页题录
data/raw/                         原始 HTML 快照
data/models/                      本地向量模型
data/cache/llm/                   模型响应缓存
```

一键重建导师库：

```bash
python -m advisor_match.ingest.rebuild --catalog-url "<2027 招生目录 URL>"
```

其他数据命令：

```bash
# 补导师论文（需要 AM_OPENALEX_KEY）
python -m advisor_match.ingest.openalex --advisors data/processed/advisors.jsonl

# 自动消歧失败时，生成人工核对清单
python -m advisor_match.ingest.review

# 人工指定作者 ID / 官方题录
python -m advisor_match.ingest.openalex \
  --advisors data/processed/advisors.jsonl \
  --author-map data/processed/openalex_authors.json \
  --manual-papers data/processed/manual_papers.json
```

## 命令行

```bash
# 跑一次匹配
python -m advisor_match.pipeline --target "信息检索,多模态学习" \
  --statement "完成多模态检索增强生成的课程项目" --top 8

# 评估：30 个合成画像，Recall@10 / nDCG@10
python -m advisor_match.evaluation --advisors data/processed/advisors.jsonl

# 规则版 vs 模型版 vs 混合版重排对比（需要 AM_LLM_API_KEY）
python -m advisor_match.evaluation --advisors data/processed/advisors.jsonl \
  --rerank-compare --subset 10
```

## 五步流水线

```
简历/论文 ──► ① 材料结构化 ──► 成果台账（每条记录可回溯原文）
                                   │
系主页/OpenAlex ─► ② 候选召回（30 位）──► ③ 证据化重排（保留 8 位）
                                   │
                                   ▼
                         ④ 分档呈现（三档，无总分）
                                   │
                                   ▼
                         ⑤ 邮件草稿 + 逐句校验 → 学生按段确认 → 手动发送
```

第 ④ ⑤ 步由学生决定，系统只提供依据。实现细节见 [docs/architecture.md](docs/architecture.md)。

## 评估

30 个合成画像（2027 目录方向 → 在列导师），k=10：

| 召回方式 | Recall@10 | nDCG@10 |
| --- | ---: | ---: |
| 混合召回（BM25 0.3 + 向量 0.7） | **0.462** | **0.462** |
| 纯向量 | 0.443 | 0.432 |
| 纯 BM25 | 0.434 | 0.387 |
| 主表顺序基线 | 0.141 | 0.109 |

重排策略对比（10 个画像，最终推荐列表）：

| 策略 | Recall@10 | nDCG@10 |
| --- | ---: | ---: |
| 规则版 | **0.301** | 0.311 |
| 模型版 | 0.281 | **0.326** |
| 混合版 | 0.300 | 0.320 |

人工标注（10 个画像、150 位候选，单标注者）：

| 策略 | Recall@10 | nDCG@10 | 覆盖率 |
| --- | ---: | ---: | ---: |
| 召回排序 | 0.782 | **0.795** | 0.936 |
| 规则重排 | 0.773 | 0.730 | 0.908 |
| 模型重排 | 0.750 | 0.679 | 0.835 |
| 混合重排 | **0.781** | 0.691 | 0.900 |

候选池按召回抽样，召回基线在这份评估里天然占优；重排策略之间可直接比较。
保留“其他召回候选”后，重排不再大量丢失人工判定相关的导师。

目录真值来自 2027 招生目录、画像是模板生成；换数据或换模型后应重新校准。

## 团队分工

| 成员 | 主要工作 |
| --- | --- |
| 韩宇轩 | 导师库抓取与解析、混合召回、证据化重排与分档、评估与人工标注 |
| 陈英豪 | 材料解析与台账、模型草稿与校验、界面与导出 |
| 杨骐岗 | 隐私脱敏、公平性、提示注入与收件人防护、伦理验收 |

提交历史按成员保留，可以对照本表检查各人的提交。

## 目录

| 路径 | 内容 | 负责人 |
| --- | --- | --- |
| [src/advisor_match/schemas.py](src/advisor_match/schemas.py) | 核心数据结构（台账、匹配、草稿） | 共用 |
| [src/advisor_match/ingest/](src/advisor_match/ingest/) | 导师库抓取、解析、重建 | 韩宇轩 |
| [src/advisor_match/retrieval/](src/advisor_match/retrieval/) | BM25 + 向量混合召回 | 韩宇轩 |
| [src/advisor_match/ranking/](src/advisor_match/ranking/) | 证据化重排、三档组装 | 韩宇轩 |
| [src/advisor_match/ledger/](src/advisor_match/ledger/) | 台账构建与存储 | 韩宇轩 |
| [src/advisor_match/email/](src/advisor_match/email/) | 草稿生成、校验、逐段确认 | 陈英豪 |
| [src/advisor_match/llm/](src/advisor_match/llm/) | 模型客户端、缓存、提示词 | 陈英豪 |
| [src/advisor_match/product/](src/advisor_match/product/) | 材料解析、模型整理、导出 | 陈英豪 |
| [src/advisor_match/guards/](src/advisor_match/guards/) | 敏感字段、注入、收件人防护 | 杨骐岗 |
| [src/advisor_match/evaluation.py](src/advisor_match/evaluation.py) | 评估集与指标 | 韩宇轩 |
| [app/streamlit_app.py](app/streamlit_app.py) | 界面 | 陈英豪 |
| [docs/](docs/) | 架构、伦理验收、开题报告 | 全体 |
| [tests/](tests/) | 公平 / 诚实 / 安全等验收测试 | 全体 |

## 数据与隐私

- `.env`、`data/` 全部 gitignore，密钥与简历不会进入仓库
- 模型调用前移除身份证号、电话、微信、家庭住址、医疗健康记录等与推研无关的信息，页面中的材料与台账在本地保留真实值；不持久化 prompt
- 模型响应缓存只存返回文本，目录 `data/cache/llm/`，可随时删除
- 确认日志 `data/processed/confirmations.jsonl` 只记行为（导师、时间、句数、台账 ID、修改比例），不记正文

## 伦理与安全

- **公平**：姓名、性别、籍贯等字段不进入结构化画像（结构层排除），材料中的姓名、学校等仅用于署名与上下文，不作为排序依据；反事实测试保证只改这些属性时推荐结果完全一致；不显示录取概率，也不按历史录取排序。
- **隐私**：本地保留真实材料；模型调用前脱敏与推研无关的信息（身份证号、电话、微信、家庭住址、医疗健康记录等），移除性别、籍贯、民族、政治面貌等人口属性，姓名、邮箱、学分绩替换为占位符，最终文本还原；界面提供“模型将看到的内容”预览；不持久化 prompt，缓存可删除。
- **诚实**：每句事实绑定台账；命名实体、数字、发表状态必须能在被引原文中找到；无据、状态升级或无关引用整句丢弃并阻止确认。
- **安全**：外部文本按不可信数据包裹，20 条注入样本全部拦截；收件人姓名、邮箱、正文称呼三重核对，编辑后复检；代码中不存在发信能力。
- **责任**：逐封人工确认并本地留痕，只记行为不记正文。

逐项对照见 [docs/ethics-acceptance.md](docs/ethics-acceptance.md)，对应测试在 `tests/test_fairness.py`、`tests/test_privacy.py`、`tests/test_injection.py`、`tests/test_validator.py`。

## 测试

```bash
pytest
python -m ruff check app src --select E9,F
```

覆盖：台账证据绑定、无据/状态升级/无关引用丢弃、逐段确认门禁、收件人三重核对与编辑后复核、敏感字段与自由文本脱敏、提示注入包装与 20 条样本、反事实一致性、模型抽取降级、界面冒烟测试。

## 常见问题

- **没有 API key / 向量模型能跑吗？** 能。邮件退回模板、重排退回规则版、召回退回 BM25，主流程不受影响。
- **PDF 提示没有文字？** 多半是扫描件或截图，没有文字层；本项目不做 OCR，请换文字版。
- **没有导师数据？** 界面退回两位虚构导师演示；按「数据准备」用 2027 招生目录重建即可。
- **会替我发邮件吗？** 不会。系统只生成可复制文本，发送由学生本人完成。
