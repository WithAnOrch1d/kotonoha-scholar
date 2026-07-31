# 合成测试材料

本目录包含两套完全虚构、可公开使用的 Kotonoha Scholar 阶段 0 测试材料。论文、作品、作者、导师、刊名、观点和参考文献均由项目生成，不对应真实个人或出版物。两套数据均采用 CC0-1.0。

## 测试主题

虚构论文《〈霧里物語〉中“界限空间”的叙事功能》分析港口、桥、车站、视角和声音。初稿刻意保留缺少依据、引文待核对、论证跳跃和过度推广等问题，导师意见要求研究者逐项修正。

## 主验收集

`synthetic_kirikou/` 是后续开发使用的主验收集，包含 20 个文件、10 个金标准任务和 5 条金标准证据。除复杂 Word、LaTeX、中日文 PDF 和竖排扫描外，它还提供 Zotero API v3 风格的只读响应。运行生成器会重新创建并自动验证该目录。

## 解析压力补充集

- `source/`：干净 DOCX、带 5 条批注和修订的 DOCX、LaTeX 与 BibTeX。
- `feedback/`：独立 Word 意见汇总和聊天意见。
- `references/`：4 份中日文可搜索 PDF 与 1 份双栏 PDF。
- `original/`：同一合成原作的横排 PDF、竖排扫描 PDF/PNG 与 OCR 标准答案。
- `assets/`：论文内嵌的中日文路线图。
- `expected/`：批注、文档结构和证据位置的机器可读标准答案。
- `manifest.json`：补充集的文件大小、SHA-256、固定生成时间和许可信息。

## 重点覆盖

- Word 批注锚点、插入/删除修订、真实脚注、表格、图片、VML 文本框和引用字段。
- DOCX 与 LaTeX 两种论文源格式。
- 中文问题检索日文材料、日文问题检索中文材料和页码证据。
- 横排可搜索 PDF、双栏 PDF、无文本层的日文竖排扫描件。
- 老师意见来自 Word、独立文件和聊天记录三种载体。

## 生成与验证

在仓库根目录运行：

```bash
.venv/bin/pip install -r tools/fixture-requirements.txt
.venv/bin/python tools/generate_synthetic_fixtures.py
.venv/bin/python tools/validate_synthetic_fixtures.py
```

生成器负责创建并验证主验收集；独立验证器对解析压力补充集执行 109 项检查。生成器使用固定时间和随机种子，默认读取 Windows 的 Noto Sans SC 或游ゴシック字体；其他环境可通过 `KOTONOHA_CJK_FONT` 指定支持中日文的字体。

这些材料用于解析、检索、工作流和导出测试，不用于评价真实学术观点是否成立。竖排扫描件故意没有隐藏文本层，系统必须进行 OCR 并与标准答案比较。
