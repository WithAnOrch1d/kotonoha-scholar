# Kotonoha Scholar 实施计划

状态：阶段 0、阶段 1、阶段 2、阶段 3 已完成；下一步进入阶段 4“项目与文件 API”。

## 执行方式

- 整个项目可以由 Agent 逐步实现；用户负责确认方向、查看结果并随时提问。
- 每阶段遵循“说明目标与概念 -> 确认 -> 实现 -> 测试 -> 复盘”，通过验收后才进入下一阶段。
- 不一次并行铺开全部功能；优先隔离 DOCX、OCR、RAG、工作流和前端风险，始终保持当前版本可运行。

## 产品定义

构建面向日语研究者的全流程科研 Agent。长期覆盖选题、检索、研究设计、写作、修改、审阅和投稿准备；首版先完成真实 C 刊论文的老师意见修改闭环，再扩展到处于开题阶段的研究生毕业论文。

| 主题 | 已确认决定 |
|---|---|
| 用户与形态 | 最终服务其他研究者；首版本地单用户 Web 应用，随后准备互联网注册与部署 |
| 交互 | 对话负责需求和计划；结构化区域负责文件、任务、证据、Diff、版本与导出 |
| 输入 | DOCX、LaTeX、PDF、Word 批注/修订、独立意见和粘贴的聊天内容 |
| 复杂材料 | 中日文、脚注、表格、图片、文本框、引文字段、竖排、旧字体和扫描件 |
| 工作流 | LangGraph 是核心；持久检查点、失败恢复、动态人工中断，不追求多 Agent 数量 |
| 模型与隐私 | OpenAI、DeepSeek API；每任务按用途和材料清单授权，只发送最小必要片段 |
| 检索 | 本地材料优先；支持 Zotero、学术/普通搜索和经确认后的开放 PDF 下载 |
| 审核 | 分级审核；云端材料、计划、证据、观点、引用、结构/删除、导出均须确认 |
| 输出 | 新 DOCX 或 LaTeX、应用内 Diff、修改说明表；不要求 Word 原生修订痕迹 |
| 协作 | Agent 设计、实现和测试，用户逐阶段确认；没有硬性截止日期 |

## 首版闭环

导入论文与老师意见 -> 解析和质量报告 -> 确认云端范围与计划 -> 意见拆分/去重/定位 -> 本地、Zotero 和网络检索 -> 确认证据 -> 生成策略与候选 -> Diff 审核 -> 应用已接受修改 -> 确认导出 -> 新版本与说明表。

首版包含：

- 项目隔离、材料上传、不可变原文件和追加式版本。
- DOCX/LaTeX 结构、批注、修订、复杂对象及 PDF 页码/OCR 解析。
- 对话澄清、任务列表、证据面板、Diff、运行进度、暂停/恢复/取消和导出。
- 中文与日文混合检索、页码定位、证据类型和“未核实”状态。
- Zotero Local API v3 只读导入与刷新，普通/学术搜索和安全开放 PDF 下载。
- OpenAI/DeepSeek Provider、结构化输出、Prompt 版本、token/成本和错误记录。
- LangGraph 七类审批、检查点、失败恢复和幂等副作用。
- 一章 3 至 5 条意见通过后，再处理整篇 C 刊论文。

首版不做：

- 保证老师一定认可、无人审核自动提交、付费墙绕过或许可不明的抓取。
- 覆盖源文件、Word 原生修订输出、Zotero 写回、多人实时协作和大型知识图谱。
- 公开部署、PostgreSQL、对象存储和外部队列；这些紧随本地闭环之后。

## 核心验收

| 领域 | 必须达到 |
|---|---|
| 项目/文件 | 跨项目泄漏为 0；重复文件按 SHA-256 去重；源文件哈希不变 |
| DOCX | 主样例 6 条批注、2 个修订及表格/文本框/字段/脚注/图片全部识别 |
| PDF/OCR | 页数与证据页正确；竖排扫描自动识别 CER <= 15%，人工校正后为 0 |
| 任务 | 11 条原始意见全部入库，跨来源重复合并后与 10 个金标准任务一致 |
| 检索 | 5 条金标准证据 Recall@5 = 100%，文件和页码 5/5 正确，无版本泄漏 |
| 证据 | 实质修改有理由；引用回到原文位置；无依据时明确标为未核实 |
| 隐私 | 无 ConsentGrant 不调用云端；实际发送材料是授权清单的子集；密钥不落库 |
| LangGraph | 七类审批不可绕过；进程重启可恢复；重放不产生重复调用、版本或下载 |
| Diff/版本 | 接受只应用一次，拒绝/暂缓不应用；前置哈希变化时停止并重新定位 |
| 导出/UI | DOCX/LaTeX 可重新打开，说明表覆盖全部任务；桌面/移动端无关键遮挡 |
| 资源 | 当前 7.6 GiB 内存处理 30 份 PDF 不 OOM；重型解析默认一次一个文件 |

## 数据模型

| 分组 | 核心对象 |
|---|---|
| 所有权 | User、ResearchProject；所有子查询同时校验 owner 与 project |
| 文件文档 | Artifact、Document、DocumentVersion、ContentBlock；二进制不可变，版本追加 |
| 意见任务 | FeedbackObservation、TaskSource、RevisionTask；原始意见不因去重丢失 |
| 文献检索 | ReferenceItem、ZoteroLink、EvidenceChunk、RetrievalRun、RetrievalHit |
| 证据修改 | Evidence、CandidateRevision、ChangeSet、ChangeOperation、Export |
| 审批隐私 | ApprovalRequest、ConsentGrant；审批绑定 payload SHA-256，内容变化需重审 |
| 对话运行 | ConversationThread、Message、WorkflowRun、NodeRun、Job |
| 外部与审计 | ModelCall、SearchRun、SearchResult、Download、AuditEvent |

通用规则：内部 ID 使用 UUID；时间统一 UTC；页码面向用户从 1 开始；证据同时保存版本、Block/页码、原文和哈希；核心关系用外键，JSON 只承载扩展元数据；LangGraph 状态只保存 ID，不保存正文、二进制或密钥。

## 技术架构

| 层 | 决策 |
|---|---|
| 仓库 | 单仓库；阶段 1 创建 `apps/api`、`apps/web` 和端到端测试目录 |
| 前端 | React + TypeScript + Vite + TanStack Query；项目列表和单一项目工作区 |
| 后端 | Python + FastAPI + Pydantic；模块化单体，OpenAPI 生成前端类型 |
| 后台任务 | SQLite 租约 Job Runner；重型解析受控子进程；首版不引入 Redis/Celery |
| 工作流 | LangGraph StateGraph + SQLite Checkpointer；普通幂等函数作为图节点 |
| 数据 | SQLite/FTS5 + SQLAlchemy/Alembic；哈希路径本地 ArtifactStore |
| 解析 | DOCX 使用 OOXML/python-docx/Pandoc 交叉验证；PDF 用 PyMuPDF，Docling/OCR 回退 |
| 检索 | 章节感知 Chunk、FTS5 BM25 + 多语言向量 + RRF；评测后才加入重排 |
| 模型 | OpenAI Responses 与 DeepSeek Chat 使用独立 adapter，业务层使用统一 DTO |
| 事件 | REST 命令 + SSE 进度；没有双向协作需求前不使用 WebSocket |
| 测试 | pytest、Provider Fake、Vitest/Testing Library、OpenAPI 类型检查、Playwright |
| 延迟决定 | OCR、Embedding、重排、默认模型、搜索 Provider 和前端组件库由对应 PoC 选择 |

### 阶段 3 解析决策

- DOCX 主解析采用 `python-docx 1.2 + lxml/OOXML`：前者交叉核对常规对象，后者保留批注锚点、插入/删除修订、脚注、字段、文本框和图片关系。Pandoc 3.10.1 仅作显式诊断，默认禁用；`--track-changes=all` 在 1 GiB 内存、256 MiB 交换区、32 tasks、32 MiB 输出和 30 秒 cgroup 上限内运行，失败不影响 OOXML 主结果。
- 数字 PDF 采用 PyMuPDF，逐页保存 1-based 页码、文本块和 bbox；只有文本层不足的页面才触发 OCR，避免降低原生文本质量和无谓消耗。
- OCR 首选本地 Tesseract 5，并为日文竖排使用 `jpn_vert`；自动结果保存引擎、语言、方向、置信度与页面图像哈希，低置信度必须人工复核，页级人工校正另行标记且不覆盖原文件。PP-OCRv6 medium 在 CPU 上超过 4 GiB 内存加 1 GiB swap，PP-OCRv5 mobile 又未达到竖排精度门槛，因此两者均不作为首版默认。
- LaTeX 使用 pylatexenc AST，不执行 TeX、不读取 `\\input` 外部文件；输出标题、章节、段落、表格、脚注、引文键和源字符区间。复杂宏与多文件工程后续增加显式、受限的项目解析。
- Docling 是复杂 PDF/版面失败时的重型回退候选，不在当前 7.6 GiB 本地环境中默认加载模型；只有固定版面评测证明 PyMuPDF 路径不足时才安装。
- 普通回归运行 `make check`；阶段 3 严格出口运行 `make parsing-check`，Pandoc、Tesseract 或 `jpn_vert` 缺失时必须失败，不得以跳过代替通过。

### 阶段 3 验收记录

- 合成 DOCX 精确识别 6 条批注、1 条插入、1 条删除，以及表格、文本框、引文字段、脚注和图片各 1 个；OOXML、python-docx 与受限 Pandoc 交叉检查一致。
- 合成脚注曾错误使用递归的 `w:footnoteReference`，会让 Pandoc 无界增长；现已改为合法的 `w:footnoteRef`，独立验证器增加防递归检查。默认解析不调用 Pandoc，即使诊断器遇到恶意或异常文件也受 cgroup、超时和输出大小限制。
- 竖排扫描金标准已校正为与实际绘制像素一致；Tesseract `jpn_vert` 实测 CER 12.36%，人工页级校正后 CER 0。严格 OCR 验收峰值 RSS 约 181 MiB，耗时约 2 秒。
- 30 份数字 PDF 按一次一个文件顺序解析通过；包含该用例的 52 项 API 普通回归峰值 RSS 约 205 MiB，无 swap、无 OOM。阶段 4 仍将解析 Job 放入受控子进程并限制并发为 1。
- LaTeX 标题、章节、段落、表格、脚注、引文键和字符区间通过；非法 UTF-8、结构缺失与外部 `\\input` 均有确定性拒绝或告警。
- `make parsing-check` 的 Pandoc 3.10.1 严格交叉校验与 Tesseract CER 门槛均已通过；固定样本独立验证为 111/111。

## LangGraph 主流程

`intake -> cloud_scope_approval -> parse -> plan -> plan_approval -> extract_tasks -> retrieve -> evidence_approval -> propose -> academic/citation_approval -> structure_approval_if_needed -> apply_changes -> export_approval -> export`

中断前先保存 ApprovalRequest；恢复时用相同 thread ID 校验审批状态和载荷哈希。图状态只引用业务 ID，节点副作用使用幂等键，版本应用失败不得更新当前版本。

## 实施阶段

| 阶段 | 交付与出口 |
|---|---|
| 0 规格与样本 | 已完成：需求、两套合成材料、金标准、验收、数据与架构基线 |
| 1 工程骨架 | 已完成：前后端、配置、代码质量、测试、一键开发命令和空应用全部通过 |
| 2 领域与数据库 | 已完成：核心表、迁移、Repository、ArtifactStore 和隔离测试通过 |
| 3 解析 PoC | 已完成：DOCX/批注/修订/复杂对象、PDF 页码与 bbox、Tesseract 竖排 OCR、人工校正、LaTeX 及受限 Pandoc 交叉校验全部通过 |
| 4 项目与文件 API | 上传、哈希存储、解析 Job、状态、错误和恢复通过 |
| 5 检索基线 | FTS5、多语言向量、RRF 和固定评测达到证据门槛 |
| 6 模型与隐私 | OpenAI/DeepSeek、结构化输出、授权、重试、成本和契约测试通过 |
| 7 LangGraph | 七类中断、检查点、进程重启恢复、取消和幂等测试通过 |
| 8 Zotero 与网络 | 只读刷新、搜索、候选确认、开放 PDF 安全下载通过 |
| 9 前端工作区 | 项目、上传、对话、任务、证据、审批和运行状态可在浏览器操作 |
| 10 Diff/版本/导出 | 审核、ChangeSet、新版本、DOCX/LaTeX 和说明表通过 |
| 11 真实闭环 | 合成单章、整篇 C 刊端到端通过，再扩展毕业论文长期流程 |
| 12 互联网部署 | 注册、权限、PostgreSQL、对象存储、队列、安全、备份和部署流水线 |
