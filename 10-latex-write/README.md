# LaTeX 写作与编译

适用于 TeX 源码撰写、模板迁移、公式和三线表排版、BibTeX/Biber 引用修复、重复编译、缺宏包/字体及 `Overfull \hbox` 诊断。参赛题 `product-arena-07-865de7e4` 的 Agent 入口为 [SKILL.md](SKILL.md)。

## 方法与可核验增益

| 步骤 | 机制 | 可复核证据 |
| --- | --- | --- |
| 静态审计 | 词法切分与分组栈，展开字面量 `\input`/`\include`，解析本地模板依赖、BibTeX 顶层条目和表格列跨度 | 留存修复前后 JSON，可按问题代码、文件、行列比较括号、环境、键、列及模板警告 |
| 多遍编译 | 在隔离的可写副本上探测引擎，直接驱动至少两遍，检测文献控制文件后按引擎 → BibTeX/Biber → 引擎 → 引擎执行；需要时在上限内继续 | 清单记录工具是否可用、选用引擎、每步命令、返回码、超时、实际执行次数、完整日志路径、模板和宏包日志信息 |
| 全日志归因 | 扫描全部已产生的日志行，识别 `file:line:` 和 TeX 文件栈、`l.<n>`、BibTeX/Biber 诊断，区分依赖错误、语法、权限与可能的级联终止 | 诊断锚定到日志行和可判定的源码位置，`root_error_index` 为同一步错误数组的零基索引；未知行号保留 `null` |
| 交付校验 | 统一 diff 比对原始与修订源，核对实际 `case_id` 和契约字段及受支持的约束 | `source.diff`、`compile_manifest.json`、验证报告和可追溯的可编辑源码 |

静检可以一次定位多个相互独立的缺陷。比较修复前后问题数量和锚点，比对最终日志中的引用和溢出条目。结果增益以案例证据为准。

## 依赖和调用

Python 3.9+，仅需标准库。可选 TeX 发行版使用任务指定版本，且将目标引擎、所需文献后端、`latexmk` 和 `kpsewhich` 放在 `PATH`。按模板文档准备宏包和字体，例如合成样例需要 `article.cls`、`amsmath`、`booktabs`、`natbib`、`hyperref` 和 `cleveref`。可用 `kpsewhich booktabs.sty` 等检查依赖。脚本记录探测状态，实际安装版本从编译器日志和模板声明取证。

以下命令从本目录执行。输入和工程资源用相对路径，`--project-root` 应指向实际 TeX 工作目录，入口路径相对调用目录，工程内字面量资源优先按 TeX 项目根定位。示例的输出目录是临时运行产物，打包时仅包含 Skill 文本资源。

~~~text
python scripts/tex_static_audit.py examples/broken.tex --json output/audit-before.json
python scripts/tex_static_audit.py examples/fixed.tex --json output/audit-after.json
python scripts/tex_build_runner.py examples/fixed.tex --before examples/broken.tex --output-dir output/example --engine pdflatex --case examples/case.json --result examples/example_result.json
python scripts/tex_build_runner.py --check-result-only --case examples/case.json --result examples/example_result.json
python examples/run_selftest.py
~~~

- 静检默认核对 `title,author,abstract`，按模板用 `--require title,author,abstract,keywords` 覆盖。片段可传空值。静检可用 `--bib` 补充项目根下的书目文件。报告中错误导致退出码 1，警告保留。
- 构建默认 `--driver direct`、`--engine auto`、`--bib auto`、`--min-passes 2`、`--max-passes 5`、`--timeout 180` 秒。明确引擎或文献后端时显式指定，例如 `--engine xelatex --bib biber`。文献后端运行后检查 `.bbl`，再运行至少两遍引擎。`--driver latexmk` 记录控制台可观察到的规则次数，有需要时强制补跑。无法从日志核实遍数时，清单标记部分完成。仅需预检时可用 `--static-only`。
- `--before ORIGINAL` 指向原工程目录时比较 TeX/BibTeX/样式源的新增、删除和修改。指向单文件时将原入口与新入口配对。省略参数表示新工程，diff 以空基线生成。使用独立输出目录，内部包含 `compile_manifest.json`、`source.diff`、各遍日志和满足编译条件时的 `compiled.pdf`。 `status` 决定构建退出码，成功为 0、部分完成为 1、无法判断为 2。
- 结果校验支持字段名列表、字段映射（可选类型或字段规则）以及常用 JSON Schema 子集 `type/properties/required/items/additionalProperties/enum/const/minItems/maxItems/minLength/maxLength/minimum/maximum/pattern`。在 `artifacts` 中用相对 `result.json` 所在目录的文件路径声明产物。成功状态要求源码差异、具体证据锚点、可编辑入口，以及能核对遍数、日志、入口和 PDF 的编译清单。清单默认是同目录的 `compile_manifest.json`，也可通过产物路径指定。自定义证据格式、复杂契约规则、原始与最终锚点的语义对应、PDF 版面及工程完整性仍须对照实际任务核验。

## 异常处理

| 条件 | 处理与状态 |
| --- | --- |
| 无 TeX、目标引擎缺失或指定驱动不可用 | 保存静检和 diff，标记 `partial`。清单区分系统是否有任何引擎和目标引擎是否可用。 |
| 缺宏包、字体或模板类 | 保存所在文件、行号以及可识别的资源名。查证模板要求，使用可用的合规依赖后重新编译。 |
| 语法错误或级联终止 | 保存完整已观察日志。检查独立错误与终止记录推断关联，并在修复后干净重跑。致命中止可能隐藏后续错误。 |
| 引文后端不可用、最终引用悬空或仍要求重跑 | 保存各遍日志，标记部分完成。仅发布满足编译、最终引用和重跑检查的 PDF。 |
| 最终存在 `Overfull \hbox` | 给出行范围及超出点数，项目内复核公式断行、列宽和浮动体。清单可保留实际生成的 PDF 作为复审证据。 |
| 权限不足、输入为空、缺附件、超时 | 检查工程根、读取权限与独立输出目录。记录已完成的检查和阻断位置。若输出目录不可写，CLI 在标准错误中报告。 |
| 动态宏、外部标签、自定义列、专用构建规则 | 静态结论受宏展开、条件分支、TeX 分组和实际版芯影响。按授权的模板编译环境补核，记录静检误报与无法覆盖的项。 |

编译关闭 shell escape 并使用临时工作副本。静检查找常见命令中的字面量外部路径，宏展开和 TeX 引擎的文件访问仍由隔离的评测环境约束。宏展开、图件和源文件都属于需要核对的输入。

### 示例结果

[case.json](examples/case.json)、[task.md](examples/task.md)、[example_result.json](examples/example_result.json) 是合成示例。样例 `broken.tex` 包含未闭合环境、缺标签、缺引文、错列、缺宏包和错误的 `hyperref` 顺序。`fixed.tex` 对应静检全过。无 TeX 时运行清单标记 `compiler_available=false`、`compiled=false`、`pdf=null`、`status=partial`，且仍记录静检和源码差异。[synthetic_log.txt](examples/synthetic_log.txt) 是人工构造的解析回归数据。自测覆盖静检、日志解析、无引擎 CLI、契约校验及多遍调度。安装样例所需 TeX 工具与依赖时，还会自动执行真实编译集成测试。
