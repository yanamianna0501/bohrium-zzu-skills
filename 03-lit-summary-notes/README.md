# 阅读10｜文献总结与结构化笔记

Harbor Skill `lit-structured-notes`，赛题 `product-arena-06-6d8cf72b`。适合带原文的论文阅读、章节式总结、结构化阅读卡片、跨篇对比，以及可回查的知识点整理。

## 方法与使用增益

1. **定位**。抽取器保留原文标题、深度、父节点、段落顺序及可用页码，为段落编稳定 ID。另列图表提及或疑似图题、指标句、五字段候选定位和术语提示，便于直接跳回原文。
2. **归纳**。按原文章节写笔记，统一字段通过笔记 ID 复用证据。每条笔记携带短引与来源判断。按归一概念与比较维度汇总关联笔记，可以独立检索每篇的样本、条件、数值和局限。
3. **复核**。校验器以可重复方式核对章节顺序、五字段、对应原文的短引、定位一致性、可解析的数值片段、歧义缩写和组内成员。报告展示每篇已对齐章节、五字段显式交付数、已报告字段数及已核验笔记数。章节对齐率的分母含题名、致谢等节点，合理省略仍须说明。测试包括主动破坏例子后的拦截情况。

脚本提供结构与证据检查。引文对语义的支持程度、比较条件和指标是否等价、单位换算及原始 PDF 布局由使用者复核。数值检查比较引文中的数值及百分号，无法验证数值与组别、单位、分母或方向的绑定关系。直接提取项宜保留原文数值形式及单位，如需另行推算则注明依据与复核项。

## 依赖与降级

| 输入或组件 | 接口与依赖 | 降级和核查 |
|---|---|---|
| Python | 3.9+ 标准库，核心文本流程在 3.12.9 自测 | 基础命令无需安装包 |
| PDF 首选 | 可选 PyMuPDF，使用 `fitz`，本地验证版本 1.28.0。可通过 `python -m pip install pymupdf` 安装 | 按页取文本块，识别有明显分栏的页面。布局交叠时提示复核 |
| PDF 备选 | 可选 Poppler 的 `pdftotext`，依赖 `-layout` 和 `-enc UTF-8` | 以页分隔符保留物理页号。同一行出现大空隙时提示布局风险 |
| PDF 备选 | 可选 pypdf，本地验证版本 6.14.2。可通过 `python -m pip install pypdf` 安装 | 逐页取文本并报告阅读顺序待确认 |
| 任一 PDF 后端不可用 | 输出原因及 `unable_to_determine` | 将可读且已授权的源文转成保留页码的 UTF-8 文本或 JSON 再索引 |

| 异常 | 操作 |
|---|---|
| 扫描件或部分页无文本 | 使用能够视觉复核的图像或 OCR，逐页记录来源与复核范围。仅有部分可读内容时交付已证实部分与缺页说明 |
| 受限、加密或损坏 | 记录失败原因，以授权可读副本补齐 |
| 双栏串栏或表格乱序 | 对照原页，按栏或按表格行列核实。自动重排行为也会写入 `issues` |
| 图表或公式只有引用 | 保留引用的出处，注明缺失图形、表格数据或完整公式 |
| 超长论文 | 先建索引，再按章读取和写检查点。PDF 可显式设置 `--max-pages N`，输出已读物理页数和预算造成的缺口 |
| 非中文文献 | 保留原始标题和短引，叙述用任务指定语言。非标准表头识别不足时，按原文核准标题再转为带明确标题的 Markdown 或 JSON |

## 输入和输出

支持 UTF-8 Markdown 的 ATX、Setext、常见或编号标题，以及 TXT 的常见和编号标题。缺少明确标题时保留无标题段落 `s0`。纯文本可用换页符（从物理页 1 起）或独占一行的 `<!-- page: 3 -->`、`[[page: 3]]`。无页信息的段落为 `page: null`。PDF 使用 1 起算的物理页，以免混用印刷页码。

JSON 支持字符串、带 `text`／`markdown`／`content`／`body` 的对象、页数组或 `{"pages":[{"page":3,"text":"…"}]}`。页数组未声明页号时按数组顺序从 1 起算。若上游保留章节，使用 `{"sections":[{"title":"…","page":3,"paragraphs":[{"text":"…","page":3}],"children":[]}]}`。段落可为字符串，子节也可用 `sections`。章节与页数组两种表示应择一。

- 抽取器输出 `paper_id`、`backend`、`sections`、`figures`、`metric_sentences`、`knowledge_slots`、`term_hints`、`status`、`issues`。检查 `status` 决定是否可用。结构化的空或受限输入也会输出 JSON。
- 默认笔记结构见 [example_result.json](examples/example_result.json)。每个章节携带原文标题及父章节 ID。章节中的 `note_ids` 必须锚定到本节，五字段通过 `note_ids` 引用本篇笔记。每个锚点至少含一个真实定位符和一段短引，多个定位符须落到同一段。短引比对只折叠空白和 Unicode 兼容形式。仅用章节或页码时，短引须在该范围唯一。
- 对同一知识点，给参与归并的笔记写 `concept` 和 `aspect`，分组用 `concept`、`aspect` 与 `members` 数组。分组只合并检索入口，成员分别保留源文语境。内置词表及原文明确定义提供归一线索。遇到缩写多义时使用全称。
- 校验器检查 `case_id` 原值以及 `output_contract`。自动支持必需字段名数组、字段映射及 `fields`／`required_fields` 包装，也支持直接声明或用 `schema`／`json_schema` 包装的常用 JSON Schema 子集。支持 `type`、`required`、`properties`、`items`、`additionalProperties`、`enum`、`const`、数组和字符串长度、数值上下限与 `pattern`。额外的契约规则按原始声明复查。若默认笔记结构与契约冲突，用 `--notes` 传入独立卡片 JSON。
- 案例声明 `inputs` 时，按其中的 `paper_id` 核对附件、索引和卡片。CLI 将相对 `path` 解析到案例文件所在目录，并以 SHA-256 核对附件。索引人工核对过的 OCR 或转换文本时，用 `--original-source` 指向案例原附件。转换文本的内容仍需与原文复核。
- `not_reported` 字段填写 `reviewed_scope`。非成功状态填写 `reason` 和 `next_step`。抽取器的待复核问题和无标题提示写入 `boundaries`。手工核查发现的未解决缺口用 `requires_review: true` 标记。
- 校验成功返回退出码 0，失败返回 1 和结构化诊断。诚实记录的部分完成或无法判断也可以通过结构校验。

## 最小示例（合成材料）

从本目录执行。示例结果文件是依据两篇合成原文写好的可核验笔记，抽取 CLI 生成的是供撰写与核查使用的骨架。

```text
python scripts/extract_paper_skeleton.py examples/paper-a.md --paper-id a -o work/a.json
python scripts/extract_paper_skeleton.py examples/paper-b.txt --paper-id b -o work/b.json
python scripts/verify_notes.py --case examples/case.json --result examples/example_result.json --skeleton work/a.json --skeleton work/b.json
```

示例中两篇的均方根误差与 RMSE 归到同一检索词。A 保留恒温条件下的 `1.8 lx` 与 `2.4 lx`，B 保留温度循环下的 `2.9 lx` 与 `2.7 lx`。出处分别为 A 的第 2 页表 1 与 B 的第 3 节图 1。可读笔记见 [example_notes.md](examples/example_notes.md)。

从工作区根目录运行完整自测。

```text
python 03-lit-summary-notes/examples/run_selftest.py
```

`GITHUB_URL.txt` 第一行使用赛前占位符，正式交付平台前填写公开仓库地址。
