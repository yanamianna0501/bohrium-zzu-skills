---
name: latex-writing-compile
description: >-
  编写和修复可编辑的 LaTeX 工程，迁移并适配期刊或会议模板，排版公式、编号与 booktabs 三线表，修复文内引文和交叉引用，并提供可重复的多遍编译与日志诊断。适用于 TeX 源码、模板、BibTeX/Biber 及 Overfull hbox 等编译排版问题。仅需润色正文、从 PDF 提取内容或管理独立书目时使用对应专用流程。
---

# 写作13｜LaTeX 写作与编译

## Step 0 读取给定工程和契约

先读取 `/input/case.json`、任务文件 `task.md`（通常位于 `/input/task.md`）及任务给出的 `.tex`、`.bib`、`.cls`、`.sty`、模板说明、资源和日志。提取 `case_id`、`output_contract`、主文件、模板及版本、目标编译器与文献后端、必填字段、期望产物和编译遍数。主文件不明确时根据 `\documentclass`、包含关系与任务说明判定，记录歧义。只按实际输入恢复原意。

在 `/app/work` 保存原工程快照和工作副本，保留相对目录。新增工程以空目录为基线。尽早在 `/app/output` 写入符合实际契约的 `result.json` 草稿，标明当前状态和已落盘产物。保留后续复验的时间，遵守 64 次模型请求、900 秒、单回复 16384 tokens 的 Harbor 预算。

## Step 1 静检定位，按约束修复

从安装目录使用 `scripts/tex_static_audit.py`；Harbor 中安装目录为 `/skills/weekly-skill`。命令参数传实际工程路径，`--require` 按模板指定，片段用空字符串。先保留修复前报告，再对工作副本运行同一检查，以源码文件、行列、问题代码和涉及的键建立修复记录。将警告与本地类文件、宏包加载顺序、实际 TeX 日志核对。

- **公式和编号**。保留符号、等价关系、数据、单位和编号语义。按模板使用 `equation`、`align`、`split` 等分行对齐，核对对齐点、各行编号、`label` 与 `eqref` 指向、变量斜体及算符、单位的正体。核查每处引用指向的实体。
- **表与浮动体**。用 `booktabs`、合适的 `p{…}` 或 `tabularx` 的 `X` 列、可断行表头以及确有必要的跨栏浮动体。检查每行列跨度、表头与数据对应、`caption` 后的 `label`、`\linewidth` 和栏宽。定位并解决溢出，禁止用整体缩放掩盖问题。
- **引文和模板**。保留真实文献条目及键、匹配模板要求的 BibTeX/Biber 样式和引用命令。按模板核对标题、作者、机构、邮箱、摘要、关键词及任务指定的声明。把缺失的真实信息交给用户核实。模板自带依赖和受保护文件时遵守模板说明。

## Step 2 编译并按证据复验

调用 `scripts/tex_build_runner.py ENTRY --project-root EDITED --before ORIGINAL --output-dir REPORTS --engine ENGINE`。详细选项见 [README.md](README.md)。明确的目标引擎优先。直接驱动使用非交互模式、文件行号错误格式和关闭 shell escape，执行引擎、文献后端及后续引擎遍数。根据实际要求设置 `--min-passes` 和 `--max-passes`。模板有额外索引或术语表步骤时，按其命令补做并把步骤和结果写入清单。核实所有实际遍数。

读取 `compile_manifest.json` 及每遍完整日志。处理每条独立错误及其级联标记，关联具体源码文件/行号和日志行。遇到致命依赖阻断，仅能列出本遍已观测错误；修复首批根因后从干净副本重跑，直到可见诊断收敛或时间到。缺包、字体或 `.cls` 时核实模板、发行版和授权可获得的资源，保留所需依赖。对最终 PDF 检查公式对齐、表格边界、编号、引文和遗漏字形，用页码结合源位置记录结果。若引擎缺失或编译不完整，交付静态 token 结构、引用、模板与列数审计及未核验项，如实填写 `compiler_available`、`compiled` 与运行状态。

## Step 3 交付并验证 result.json

- **主结果**。在 `/app/output` 按 `output_contract` 输出结果，原样保留 `case_id`，交付干净可编辑的 `.tex`、`.bib`、必要且可分发的模板资源、`source.diff`、编译清单及真实生成的 PDF（契约要求或有用时）。使用相对产物路径，检查文件存在且源码可独立复建。
- **证据与边界**。给出修复前后锚点和关键改动，附最终日志及适用的 PDF 页码。记录模板版本、发行版与引擎、宏包、字体、文献后端、具体命令与实际遍数。标明缺失、未核验及因早停无法观察的项。
- **运行状态**。遵循实际契约给出成功、部分完成或无法判断及原因。标明重现命令或人工接管位置。实际编译证据缺失时保持部分完成或无法判断。执行 `python /skills/weekly-skill/scripts/tex_build_runner.py --check-result-only --case /input/case.json --result /app/output/result.json`。遇到未支持的契约规则，逐条对照原契约核验并记录，最后检查成品状态与产物一致。
