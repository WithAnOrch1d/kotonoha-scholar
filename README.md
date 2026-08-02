# Kotonoha Scholar

面向日语研究者的全流程论文科研 Agent，在保留研究者最终判断权的前提下，把研究材料、证据、论证、修改与版本连接起来。

## 目标用户

- 日语语言文学、日本文学、日语语言学、翻译研究和日本文化研究方向的研究者。
- 需要在中文、日文、英文材料之间检索、阅读、分析和写作的研究生与青年研究者。

## 要解决的问题

科研过程中的想法、论文、专著、原作、语料、导师意见和写作版本通常分散在不同工具中。通用聊天模型又容易脱离用户材料生成无法核实的作者、页码或引文。

Kotonoha Scholar 希望提供一个以用户材料为优先、关键结论可追溯、生成结果可逐项审核的工作空间。它辅助研究，不代替研究者作出最终学术判断。

## 长期科研流程

1. 研究构想：收集想法，收敛研究对象、问题、价值和检索词。
2. 先行研究：检索、导入、去重、精读、比较文献并识别研究空白。
3. 研究设计：确定理论框架、材料、方法、假设和研究步骤。
4. 材料分析：分析文学文本、译本、历史材料或语言语料，建立证据卡片。
5. 论文结构：将研究问题、章节、文献和证据组织为可检查的论证链。
6. 论文写作：基于已确认的证据分章节写作，统一术语并保存版本。
7. 导师修改：把意见转换为任务，检索证据，生成候选修改并由用户确认。
8. 投稿准备：检查摘要、结构、引用、格式、匿名化和目标期刊要求。

## 第一个真实闭环

当前优先验证已有 C 刊论文的导师修改流程：

> 导入初稿与导师意见 → 解析章节、批注和段落 → 确认计划与云端材料范围 → 拆分并定位修改任务 → 检索本地/Zotero/网络证据 → 用户确认证据 → 生成修改策略和候选 → 展示 Diff 与来源 → 用户审核 → 保存新版本 → 导出 DOCX/LaTeX 与修改说明

首版不会无依据地自动重写整篇论文，也不会把模型输出直接覆盖原稿。

## 核心设计原则

- 用户导入的原始材料优先于模型记忆；原始文件不可变保存。
- 重要主张必须尽量关联到文献、页码、章节、段落或文本位置。
- 明确区分原文、概括、模型推论、用户观点和未核实信息。
- 不虚构论文、作者、期刊、DOI、页码和引文；缺失信息明确标记。
- 修改建议必须经过人工确认，并保留接受、拒绝、局部采用和原因记录。
- 论文版本、修改任务、证据和生成过程可审计、可回退。
- 支持中文、日文、英文混合材料，并对日文 OCR 与竖排文本单独评测。
- 使用 LangGraph 管理持久工作流、失败恢复和人工中断，但不以多 Agent 数量作为目标。
- 从单人、本地优先的真实使用出发，验证完成后再扩展互联网注册和多用户隔离。

## 当前阶段

代码已实现到阶段 8，用户已明确通过阶段 5、6、7A、7B；当前只审核阶段 7C，阶段 8 随后单独验收，阶段 9 冻结。阶段 5 至 8 的历史代码已形成可追溯的混合检查点提交 `09c96db`，不冒充各阶段独立提交或后续阶段验收；阶段 6 本机数据库没有真实 Provider 调用记录，用户批准不冒充真实外部联调。完整状态、最终企业/面试目标和每阶段门禁以 [`PLAN.md`](docs/PLAN.md) 为准。

## 当前文件

- [`README.md`](README.md)：项目定位、边界和当前状态。
- [`RESEARCH.md`](docs/RESEARCH.md)：代表性项目、关键技术选择和初步推荐。
- [`PLAN.md`](docs/PLAN.md)：需求、首版范围、验收、数据模型、技术架构和分阶段实施的唯一计划文档。
- [`fixtures/`](fixtures/README.md)：可公开的合成论文、老师意见、参考文献、扫描件和标准答案。
- [`tools/`](tools/generate_synthetic_fixtures.py)：合成材料生成器、依赖清单和独立验证器。

## 本地开发

环境要求：Python 3.12、Node.js 22 和 GNU Make。

```bash
make setup       # 安装并锁定前后端依赖
make migrate     # 把本地 SQLite 升级到最新结构
make dev         # 启动 API 与 Web；浏览器访问 http://127.0.0.1:5173
make check       # 运行格式、静态检查、单元测试和生产构建
make job-check   # 用真实 systemd user cgroup 验证隔离解析与应用 Worker
make setup-retrieval  # 预取约 241 MiB 的本地多语言向量模型
make retrieval-check  # 在 1.5 GiB cgroup 内运行固定五证据严格验收
make model-check  # 不使用 API Key，验证 Provider 契约、授权、重试和脱敏
make workflow-check  # 验证七类审批、恢复、防篡改、幂等与迁移
make assistant-check  # 验证动态路由、计划编辑/拒绝、隔离、幂等与重启恢复
make research-check  # 使用 Mock/Fake 验证 Zotero、外部检索、下载安全和 Agent 接合
```

API 文档位于 `http://127.0.0.1:8000/api/v1/docs`。本地首版身份由服务端固定，上传支持 DOCX、PDF、LaTeX、TXT 和 Markdown；默认单并发解析，单任务上限为 2 GiB 内存、512 MiB swap、240 秒和 64 MiB 结果。解析进程无网络、看不到其他 home 内容，不继承模型 API 密钥，只能读取项目与本次源文件、写入本次临时目录。

阶段 5 的 Swagger 操作顺序是：上传后等待 Job 为 `succeeded`，调用对应版本的 `POST .../evidence-index`，再调用 `POST .../retrieval/search`。搜索支持 `keyword`、`vector`、`hybrid`，默认 `hybrid` 和 top 5；不传版本 ID 时只检索每份文档最新的已索引版本。FastEmbed 模型在第一次索引或向量搜索时加载，材料和向量都留在本机，不调用云端 API。

阶段 6 的 Swagger 操作顺序是：先用 `GET /model-providers` 查看 Provider 是否配置；从检索结果选择明确的 `chunk_id`；调用 `POST .../model-tasks/preview` 查看用途、模型、材料、预算和 payload 哈希；确认无误后把该哈希提交到 `POST .../consent`；最后才调用 `POST .../execute`。调用状态与脱敏尝试轨迹可从 `GET .../model-calls` 和 `GET .../attempts` 查看。未授权、授权后载荷变化、撤销授权或未配置 Key 时均不会发送网络请求。

阶段 7A 的固定修改子图从 `POST /projects/{project_id}/workflows` 开始：提交目标、Provider、模型以及本次允许使用的文档/证据 ID。响应会停在 `current_approval`；核对其中的审批类型、`subject_manifest` 与 `payload_sha256` 后，把 `approval_id`、相同哈希和决定提交到 `POST .../workflows/{run_id}/resume`。每次恢复只推进到下一审批点，依次覆盖云端材料、计划、证据、学术观点、引用、结构/删除和导出；运行详情、节点轨迹、记忆与工具调用可由 `GET .../workflows/{run_id}` 查看。

阶段 7A 的 `apply_changes` 与 `export` 节点当前只记录准备结果，不会创建论文新版本或导出文件；真正的 Diff 应用、版本和 DOCX/LaTeX 导出属于阶段 10。工作流本身也不会绕过阶段 6 的单任务云端授权。

阶段 7B 的 Swagger 操作顺序是：用 `POST .../assistant/threads` 创建研究对话，再向 `POST .../assistant/threads/{thread_id}/turns` 发送自然语言目标和本次可见材料 ID。简单问答会直接完成，材料或目标不足时返回澄清消息，多步骤/专项任务会停在计划审批。核对 `current_approval.subject_manifest` 后，向 `POST .../assistant/runs/{run_id}/resume` 提交相同哈希以及 `approve`、`edit` 或 `reject`；`edit` 只能使用响应中已有或服务端注册的能力名称，风险声明由服务端决定。线程消息与运行列表由 `GET .../assistant/threads/{thread_id}` 查看，计划版本、任务、依赖、结果、审批和工具轨迹由 `GET .../assistant/runs/{run_id}` 查看。

阶段 7C 中，普通本地问答仍走最短路径；只有消息明确要求 OpenAI、DeepSeek 或云端模型时，计划才加入 `model.preview_research` 和 `model.execute_research`。计划批准后系统先生成精确 ModelTask，随后再次停在 `cloud_scope` 审批；该审批的 `subject_manifest` 包含用途、Provider、模型、材料清单、预算和 payload SHA-256。批准才执行，拒绝或错误哈希时网络请求为零。导师修改请求必须先选择材料，随后由 `revision.start_workflow` 创建可独立恢复和审批的修改子运行。

阶段 8 中，文献调查计划已替换为真实的 `literature.preview_search -> literature.execute_search` 能力，计划批准前不会联网。文本分析、研究设计、结构写作和投稿检查仍是可审计的 preparation handler，阶段 11 会逐项替换，不能将准备结果理解为对应科研成果已经生成。

阶段 8 的 Swagger 顺序是：先用 `GET /research-providers` 查看配置；Zotero 使用 `POST .../literature/zotero/sync` 和 `GET .../literature`；外部查询先调用 `POST .../research/search/preview`，核对 Provider、查询、上限和 `request_sha256` 后再调用 `POST .../research/searches/{run_id}/execute`。开放 PDF 先调用 `POST .../downloads/preview` 核对文献、精确 URL、许可和哈希，再调用 `POST .../downloads/{candidate_id}/execute`。错误哈希、未列入文献元数据的 URL、许可不明、私网地址、危险重定向、超限或伪装文件均不会入库。

真实联调需要：在 Zotero `Settings -> Advanced` 中启用 “Allow other applications on this computer to communicate with Zotero”；在本机 `.env` 配置 `KOTONOHA_OPENALEX_API_KEY`、`KOTONOHA_BRAVE_SEARCH_API_KEY` 和 `KOTONOHA_UNPAYWALL_EMAIL`。Crossref 元数据搜索无需 Key。Zotero 端口 `23119` 只能留在本机，不能反向代理到互联网。当前自动化测试使用 Mock/Fake，没有消费真实 API 配额，也没有真实下载外部 PDF。

云端默认关闭。需要实测时先从 `.env.example` 创建本机 `.env`，只在其中启用 `KOTONOHA_OPENAI_API_KEY` 或 `KOTONOHA_DEEPSEEK_API_KEY`，不要把 Key 填入 Swagger、数据库或 Git。默认每任务最多 20 个证据片段、256 KiB payload、24,000 总 token、2,000 输出 token 和估算 0.50 美元；价格快照可通过环境变量更新。OpenAI 使用 Responses 严格 JSON Schema 且 `store=false`，DeepSeek 使用 JSON Output；两者结果都必须再次通过本地 schema 和证据范围校验。

阶段 3 的严格验收需要本地 Pandoc 与中日文 Tesseract 数据。Ubuntu/WSL 一次性配置：

```bash
sudo apt update
sudo apt install -y tesseract-ocr tesseract-ocr-jpn \
  tesseract-ocr-jpn-vert tesseract-ocr-chi-sim
make setup-pandoc   # 下载并校验项目固定的官方 Pandoc 3.10.1，无需 sudo
make setup-ocr      # 检查 Tesseract 与 jpn_vert 是否可用
make parsing-check  # 严格验证 Pandoc 与日文竖排 OCR；依赖缺失时失败
```

这些解析组件只在本机处理材料，不会发送到云端。普通 DOCX 解析不启动 Pandoc；显式交叉校验才在 1 GiB 内存、256 MiB 交换区和 30 秒上限内运行它。默认 OCR 使用 Tesseract，固定竖排样本 CER 为 12.36%，验收峰值 RSS 约 181 MiB。PaddleOCR medium 因本机实测超过 5 GiB 而未选为默认，Docling 等重型模型也只在固定评测证明现有路径不足后再考虑。

首次运行浏览器端到端测试时额外执行：

```bash
make setup-e2e
./apps/web/node_modules/.bin/playwright install-deps chromium
sudo apt-get install -y fonts-noto-cjk
make test-e2e
```

## 下一步

只审核阶段 7C 的子图/模型接合；通过后再单独审核阶段 8。阶段 7C、8 均逐项通过前不启动阶段 9。完整项目仍必须继续覆盖浏览器工作区、Diff/导出、八类科研能力、评估与可观测、多用户互联网部署、企业加固和作品集发布，并通过阶段 15 的最终发布矩阵。
