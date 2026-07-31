# 雾港合成验收数据集

本目录中的作品、作者、教师、期刊、DOI、论点、引文和参考文献均为完全合成内容，不对应真实个人或出版物。数据集采用 CC0-1.0，仅用于 Kotonoha Scholar 的解析、检索、工作流和导出测试。

## 输入材料

- input/c_journal_draft.docx：无教师标记的初稿。
- input/c_journal_with_feedback.docx：5 条 Word 批注、1 条聊天批注、1 组修订、脚注、表格、图片、文本框和引文字段。
- input/teacher_feedback.txt：2 条独立意见。
- input/chat_feedback.txt：2 条聊天意见。
- input/proposal_draft.tex 与 synthetic_references.bib：毕业论文开题用 LaTeX 样例。
- input/references/：中文、日文和双栏的可检索 PDF。
- input/original/：横排原作 PDF、竖排图片型 PDF、PNG 及 OCR 标准答案。
- input/zotero_api_v3_fixture.json：Zotero Local/Web API v3 风格的只读测试响应。

CHAT-001 同时出现在聊天记录与 Word 批注中。解析器应识别 11 个原始反馈项，再去重为 10 个修改任务。

## 金标准

- expected/gold_tasks.json：系统应提取的 10 个任务及其来源、定位和风险。
- expected/gold_evidence.json：关键任务应召回的证据文件、页码和原文。
- manifest.json：文件哈希、结构数量和自动验证结果。

## 使用方式

运行 .venv/bin/python tools/generate_synthetic_fixtures.py 可重新生成并验证全部材料。生成器需要一个支持中日文的本机字体；可通过 KOTONOHA_CJK_FONT 指定路径。
