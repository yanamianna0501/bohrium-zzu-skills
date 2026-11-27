# 阅读03｜文献翻译

赛题 `product-arena-01-5a9928c1`。`lit-translate-aligned` 让翻译 Agent 共享一份固定的原文段落清单与术语表，并在交付前逐段审计。

## 架构与可验证增益

| 环节 | 输入与产物 | 可验证能力 |
| --- | --- | --- |
| 分段与保护 | `segment_and_glossary.py` 从源文件生成 `manifest.json` | 检查物理页和抽取文本的行定位。生成稳定 `sec_p_idx`、可恢复的保护清单和全称缩写候选。 |
| 翻译 | Agent 按锁定术语翻译 `protected_source`，写入对应译段 | 长文分批可保持同一段落顺序、术语和来源。 |
| 确定性审计 | `verify_translation.py` 比较原始基线、案例契约及译稿 | 报告错误段落 ID、缺失与额外的保护项、术语偏差和契约字段路径。提供中英文关系词复核提示。 |
| 输出 | 审计器从同一份还原数据生成 JSON 和双语 Markdown | 两份文件共享段落、顺序、证据和状态。 |

原文、定位、引文和公式逐项核对。审计器重新计算基线保护项并检查定位结构，案例声明 `source_file` 时还核对附件文件名。保护标记带段落 ID，旧基线需重新生成。量值比较多重集，规范化空格、部分符号、范围连字符和千位分隔。单位、符号、量值精度和缩写大小写仍须保真。保护项数值相同但顺序改变会提示复核。术语按源词形统计，在译段内核对锁定译名的最少出现次数。缩写检查对设置了 `acronym` 的术语生效，默认保留同样的缩写。脚本核对显式 Markdown 标题层级，并检查译段保留完整参考条目，题名译名可附在原条目之外。实际评分与对照增益由平台运行后得出。

## 依赖与调用

Python 3.9+。UTF-8 文本的分段、审计、占位恢复和 Markdown 生成使用标准库。支持 `.txt`、`.md` 和 UTF-8 纯文本转录结果。空行定义常规文本段落，换页符 `\f` 分隔物理页。脚本推断常见章节与题注，多栏和跨页顺序需要与原件核对。

如环境已有 PyMuPDF（`fitz`）或 `pypdf`，PDF 会按需调用，建议分别使用 PyMuPDF 1.23+ 或 pypdf 4+。可用 `python -c "import fitz"`、`python -c "import pypdf"` 检查导入。需要在本机额外启用时，可选用 `python -m pip install pymupdf` 或 `python -m pip install pypdf`。缺少读取器、读取失败或存在空白抽取页时，传入 `--text-fallback transcript.txt` 可使用经核实的 UTF-8 转录。已知 PDF 页数时，转录须保留相同数量的物理页槽，空页槽可保留 PDF 中已有的文字。页数不符会报告覆盖问题。原 PDF 各页均未抽出可读文本时，页数不符的转录仍可作为页码未知的部分成果。直接对核实过的工作转录分段可传 `--source-label 原附件文件名`。行号指向实际参与分段的文本，页号指向已知物理页。

### 最小调用（示例）

以下命令在 `02-lit-translate/` 内运行。`examples/source.md` 与 `examples/example_result.json` 均为脱敏示例。

```bash
python scripts/segment_and_glossary.py examples/source.md -o manifest.json
python scripts/verify_translation.py --case examples/case.json --manifest manifest.json --result examples/example_result.json --report audit.json --write-result result.json --markdown bilingual.md
python examples/run_selftest.py
```

示例输出中 `S1_P02` 保留了 `12 mg/kg`、`p < 0.05` 和数值引文 `[1-3]`，将 `Low-Pass Filter` 统一译为“低通滤波器”。完整双语示例与示例 JSON 的 `paragraphs` 一致。本地自测使用临时目录存放中间产物。[双语 Markdown 示例](examples/example_bilingual.md)

审计器默认检查现成结果。提供 `--write-result` 或 `--markdown` 时先按段恢复草稿占位符，报告写入 `--report`。字段改名时可用 `--contract-result official.json --contract-field paragraphs=alignments`，审计器检查正式字段与工作稿对应值一致，并可通过 `--write-result` 写出正式 JSON。结构或类型转换需要根据实际契约人工逐项核对。分段退出码 `0/1/2` 分别对应 `ready/partial/undetermined`。审计退出码 `0/1/2` 分别表示硬校验通过、有硬错误、JSON 不可读或基线无效。合理的译文空缺或案例元数据缺失会记录硬错误并保留可交付的部分稿。案例 JSON 不可读时，用通用字段保存可核验部分，未知案例 ID 和契约置为 `null`，退出码为 `2`。其他硬错误需修复后重新写出。输入和各输出路径须独立，产物父目录需已存在。

## 数据与审计契约

- `result.json` 顶层含 `case_id`、原样复制的 `output_contract`、按原顺序排列的 `paragraphs`、`glossary`、`limitations`、`status`。附加字段及其他文件由题面契约决定。
- 每个段落含 `sec_p_idx`、`source`、`translation`、`locator`、`notes`。复制基线原文与位置。`locator` 含 `source`、`page_start`、`page_end`、`line_start`、`line_end`。不能译出的整段使用 `null` 并记录缺失说明。
- `glossary` 是 `{source, target}` 列表，可选 `source_aliases`、`acronym`、`target_acronym`。形如 `case.json.terminology = {"源术语": "指定译法"}` 的约束可由审计器核对。
- 保留声明的契约字段。脚本校验字段名列表以及对象内的 `required`、`required_fields`、`fields`、`properties`、`items`、`type`、`const`、`enum`。支持在 `schema` 或 `result_schema` 内声明结果结构。自定义契约语义、文件名、额外输出和完整 JSON Schema 高级约束需按题面核对。
- `limitations` 是源问题记录及说明的列表。`status` 用 `state`、`reason` 记录状态。`partial` 和 `undetermined` 需含 `handoff`。审计通过表示当前记录满足机器可验证的条件，源缺页或图片无法辨认时仍须保留覆盖边界。

## 异常处理

| 输入或运行情况 | 处理方式 |
| --- | --- |
| 空文件、乱码、格式不支持、加密 PDF | 分段返回 `undetermined` 与问题代码。交付原状说明并请求可读源文件或解锁版本。 |
| 无文字层、模糊扫描、图片公式或表格 | 优先使用可核对的转录或页面。无法辨认处在 `limitations` 记录页码、对象或锚点，可读部分按段输出。 |
| 双栏、跨页、页眉页脚 | 回看原件，核实栏序和段落连续性。需调整时用工作区转录固定正确顺序，再生成段落 ID。 |
| 原文残缺、参考文献不可辨认 | 保留可读片段和已知编号，注明残缺范围。用现有线索定位接管位置。 |
| 混排语言、术语歧义 | 标注源语言和目标译法，保留应留的缩写与符号。按具体上下文确定词义。 |
| 否定或因果提示、非中英文目标语言 | 逐句核对范围、指代、因果方向、限定强度和对比对象。词项检测不能判断这些语义。 |
| 漏译段落、数字和引文异常、译法漂移 | 检查 `audit.json` 的段落 ID、发现值及预期值，修正受影响行并重跑。 |

`GITHUB_URL.txt` 保留提交前替换的公开链接占位。
