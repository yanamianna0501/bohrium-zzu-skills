# 学术 PPT 模板适配

玻尔高校挑战赛 `ppt-710fbc72` · `ARMI:2611.000103v2`

本 Skill 把源论文、图表或起稿迁入指定的 PPTX/POTX，输出可编辑演示文稿、真实 PDF/PNG 与页级证据和变更记录。

## 工作原理

| 阶段 | 脚本与产物 |
| --- | --- |
| 盘点 | `template_inspect.py` 读 OOXML 关系、每位母版的版式与占位符、主题色和 Latin/CJK 字体，提取实际材料和起稿形状索引。 |
| 适配 | `adapt_deck.py` 在目标演示文稿包内重建页面。保留已注册母版、版式和主题部件。模板示例页移除，起稿的文字、表格、图片和备注按计划迁移。 |
| 验证 | `adapt_audit.py` 重新打开目标和实际 PPTX，比对母版、版式、主题与关联资源指纹。独立校验结构、源文件、原图比例、页码、PDF 和 PNG。 |

母版和版式的结构指纹独立于 OPC 内部部件文件名与关系 ID。真占位符优先，表格和图片在匹配类型可用时保留 `p:ph` 关系。图片在分配容器内等比居中并保留完整像素。缺少可用的位置时，生成器复用目标版心、记录坐标与偏差。主题 Latin/EA 使用 Office 主题绑定，页脚沿用目标占位符，页码使用原生动态字段。目标的自动日期字段缓存可能是模板创建日，脚本保留有文字的固定日期。

## 环境和降级

| 依赖 | 用途与降级 |
| --- | --- |
| Python 3.11+ | 检查、布局证据、JSON 和 ZIP/OOXML。建议 Python 3.12。 |
| `python-pptx` 1.0.x 和 Pillow | 生成原生演示、读取起稿和图片。缺失时可运行只读检查与纯 Python 契约校验。 |
| `pypdf` 5–6 或 Poppler `pdftotext` | 提取来源 PDF 文字。扫描页若没有文本层，按实际环境使用 OCR，再与原始页面对照。 |
| LibreOffice Impress + Poppler | `soffice` 渲染真实 PDF，`pdftoppm` 或 `pdftocairo` 生成 PNG，`pdfinfo` 或 `pypdf` 计数。渲染失败时保留已生成 PPTX。 |
| `fc-list` 和 `pdffonts` | 分别检查系统字体与实际 PDF 使用字体。无 `pdffonts` 时使用 `pypdf` 枚举字体，缺失的探针结果写入警告。 |
| Pillow 可选审计能力 | 无 Pillow 时可审查常见 8-bit RGB 系列 PNG 和 GIF/PNG 图像头。 |

本地安装可使用 `python3 -m pip install "python-pptx>=1.0,<2" "Pillow>=10.1" "pypdf>=5,<7"`。通过操作系统安装 LibreOffice、Poppler 与 Fontconfig，确保命令在 `PATH` 上。检查脚本读 `environment/resources.yaml` 的实际声明并执行运行时探针。资源声明和探针可用性都写入检查结果。若无界面渲染器读不到已安装的字体，可重复传入 `--font-dir` 指定包含所需字体的目录。该配置只作用于本次渲染。

## 最小调用

用 `python3 examples/run_selftest.py` 运行合成示例。同一入口在缺少 `python-pptx` 时运行标准库和降级测试，在具有生成器与渲染器时实际完成整册导出和故障注入。二进制均由测试在临时目录生成并清理。

自己的材料可按下面方式运行。先阅读 `work/inspection.json`，依实际案例编写 `work/plan.json`。

```sh
mkdir -p work output
python3 scripts/template_inspect.py --template input/target.potx \
  --starting-deck input/start.pptx --source input/paper.md --output work/inspection.json
python3 scripts/adapt_deck.py --case input/case.json --input-root input \
  --plan work/plan.json --template target.potx --starting-deck start.pptx --output output
python3 scripts/adapt_audit.py --case input/case.json --input-root input \
  --target target.potx --starting-deck start.pptx --plan work/plan.json \
  --result output/result.json --report output/audit.json --finalize
```

### 计划字段

- `audience`、`language`、`sources`、`uncertainties` 分别记录受众、Office 内容语言、实际输入相对路径和科学边界。`footer` 可填案例要求的统一页脚，默认保留目标模板的文本。
- `role_layouts` 为角色指定目标版式。`slides[].layout` 可覆盖，支持零起始的 `[master, layout]` 或唯一的版式名称。自动映射为缺少专用版式的页写入偏差记录。
- `slides[]` 至少包含角色、标题、证据和讲稿。可提供 `claim` 和 `duration_seconds`。`body` 是字符串或 `{"text": "...", "level": 0, "bold": true}` 的数组。对照页可用 `columns` 填两个这样的数组。
- `source_slide` 为一起始的起稿页号。未覆盖时继承可提取的正文、备注、表格和图片。`starting_omissions` 用起稿页号的字符串键记录省略原因。组图、图表、对象、动画和合并单元格需要检查原稿，缺失的可见内容需另行补足并记录。
- `figures[]` 填 `id`、`source_file`、`locator`、可选短 `caption`，并使用 `file` 或起稿中的 `source_shape_id`。图片处在可移动的 PowerPoint 图片对象中。`tables[]` 用矩形 `rows` 提供可编辑单元格。
- `evidence[]` 使用声明过的 `source_file`。可组合 `locator.page`（物理页，由 1 起始）、`locator.lines`（由 1 起始，闭区间）、`locator.section`、`quote` 和 `figure_id`。先限页，再限行，最后定位章节。图号按图注核对。
- `result` 填案例实际 `output_contract` 的字段和值。检查器支持必填字段路径和嵌套字段映射、常见 JSON Schema 类型、对象/数组、必需子键、约束及必交文件检查。复杂契约以案例原文为准。

[完整计划示例](examples/adaptation_plan.json) · [结果结构示意](examples/example_result.json)

## 交付与核查

`result.json` 保留 `case_id`、原始输出契约、案例产物字段、运行状态和 `adaptation`。运行记录包含输入和预览摘要、页级证据、备注、起稿变更、目标指纹及降级原因。独立审计可写回状态和完整发现。根 JSON Schema 明确禁止额外字段时，运行记录放入 `adaptation_manifest.json`，`result.json` 保留契约允许的字段。`--strict-fonts` 将已检测到的字体缺失和替换升级为错误。`--contract-only` 只校验 JSON 结构和必交文件存在性。

审计的文本容量基于继承边距、字号、段落和字宽估计。它能定位常见溢出和占位符碰撞，复杂文本、旋转、多栏和模板装饰需逐页视觉复核。比对原图与嵌入图像能发现比例和裁剪变化，图注与引文匹配能发现来源错误。科学事实、统计含义、图表数据和视觉表现还需与原材料核对。
