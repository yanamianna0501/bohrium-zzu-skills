---
name: ppt-template-adapt
description: >-
  Adapt research materials or a starting deck to an actual PowerPoint PPTX/POTX template.
  Deliver editable slides, speaker notes, source evidence by slide, and audited PDF/PNG
  previews. Use for 学术 PPT 模板适配、母版迁移、占位符排版、图表保真和批量渲染检查.
---

# 学术 PPT 模板与格式适配

适用于玻尔挑战 `ppt-710fbc72`（ARMI:2611.000103v2）。以现场案例的原始输入为事实依据。模板定义母版、版式、版心、主题字体、颜色和页脚。起稿定义待迁移内容与现有备注。论文、数据和图表定义可支持的科学陈述。

## 1. 读取案例并探测环境

完整读取 `/input/case.json` 和实际提供的 `task.md`。打开所有相关附件，确认哪个是目标模板、哪个是起稿、哪些是论文与图表。逐项抄录原始 `case_id`、`output_contract`、受众、时长、页数、语言、必须保留的材料、要求的文件名及允许的编辑范围。以任务原文解决含糊的文件标签。给作者不明、文本层为空或未提供的材料标注状态。

从 `/app/work` 运行。资源声明位于评测环境的 `environment/resources.yaml`，由 `--resources` 指向实际文件，也可让脚本按约定路径查找。探针读取声明并独立检测 Python 包、LibreOffice 和 Poppler/Fontconfig 工具。探针输出保留于工作目录，运行日志随案例存档。

```sh
cd /app/work
skill=/skills/weekly-skill
python3 "$skill/scripts/template_inspect.py" \
  --template "/input/<target.potx>" --starting-deck "/input/<starting.pptx>" \
  --source "/input/<paper.pdf>" --output /app/work/inspection.json
```

每份文本材料各加一个 `--source`。新建案例省略 `--starting-deck`。检查 `target.masters[].layouts[]` 中各版式占位符的类型、索引和坐标，以及各母版 major/minor 的 Latin、EA 和区分 Hans/Hant/Jpan/Hang 的字体。起稿清单提供页号、占位符、形状 ID、文字和备注。PDF 逐物理页提取，中文、双栏、公式、图注、表头和空白页须对照原件核查。

## 2. 形成可复跑的页级改稿计划

先从论文逐项核对问题、方法、主要结果、结论边界及不确定性。为每页安排一个可陈述的主张，按受众和时长决定内容取舍。用备注写解释、转场、图例读法或问答提示。主讲页提供正数秒数，备份页单列。把条件、分母、对照、单位和统计限定与原文核对。

在 `/app/work/plan.json` 编写 `README.md` 所示的计划。角色使用 `cover`、`outline`、`method`、`results`、`figure`、`comparison`、`conclusion`、`backup`。优先从清单指定实际的 `[master_index, layout_index]`。迁移要求适用于起稿的所有指定页。每条映射注明 `source_slide`，增页独立记录，省略页在 `starting_omissions` 说明理由。原样保留重要结论、绝对数、对照条件、图号和必要限定。

把每一页的主张与相应 `evidence` 关联。每条记录使用实际 `source_file` 与物理 PDF 页、标题完整匹配的章节、行区间或图注编号。使用规范化后可逐字匹配的 `quote` 有助于验证关键结果。图表使用源文件或指定起稿形状的原始图像。选用单独的源文件定位图注，核对图、图例、坐标轴和页内引用。原图缺失时注明缺失及影响。复用图表数据时直接核对表头、单位和每个单元格。

在 `plan.result` 按原始 `output_contract` 填写每个交付字段和嵌套键。运行记录见 `result.json` 的 `adaptation`，可按实际契约把该记录里的相关字段映射到指定键。若根 JSON Schema 禁止额外字段，完整审计记录另存于 `adaptation_manifest.json`。生成器按当前阶段写入 `case_id`、`output_contract`、`run_status` 和 `uncertainties`。文件尚未验证或不存在时保留明确的缺失原因。

## 3. 生成、渲染和审计

```sh
cd /app/work
skill=/skills/weekly-skill
python3 "$skill/scripts/adapt_deck.py" \
  --case /input/case.json --input-root /input --plan /app/work/plan.json \
  --template "<target.potx>" --starting-deck "<starting.pptx>" --output /app/output
python3 "$skill/scripts/adapt_audit.py" \
  --case /input/case.json --input-root /input --target "<target.potx>" \
  --starting-deck "<starting.pptx>" --plan /app/work/plan.json \
  --result /app/output/result.json --report /app/output/audit.json --finalize
```

`--template`、`--starting-deck` 和计划中的附件路径相对 `--input-root`。默认写 `deck.pptx`、`deck.pdf`、`previews/page-001.png` 等，按任务规定使用 `--deck` 和相应契约字段。可编辑 PPTX 生成后立即保留检查点，然后用真实 Office 渲染与 PDF 栅格化。审计检查整册关系链、尺寸、占位符和图表、页脚、字体、预览完整性和来源定位。模板字体是强制条件时启用 `--strict-fonts`。已安装的字体若对渲染器不可见，给生成器追加 `--font-dir` 指向字体目录并重新导出。

逐页打开实际预览，检查原件可见文字、数字、体例、段落断行、主题色对比、图例和脚注。核对标题、页脚、正文、图表在 PPTX 与 PDF 的可见性，读一遍所有讲稿。若容量不足，先精简措辞，再使用已核验的更多版式或按案例允许拆页。修订计划后重新导出并审计。形状容量和字体名比对是自动检查，科学解释、主题审美和渲染字形完整性另需逐页复核。将人工确认的范围、剩余差异和原因写入最终 `result.json`。

## 4. 状态与降级

- `success` 表示产物已创建且独立技术审计通过。字体替换等非强制项的警告仍进入审计记录和不确定性。根据实际人工核查填写案例要求的科学质量结论。
- `partial` 表示已有可复查交付，仍有缺页、缺源、渲染失败、审计错误或尚未核对的项目。写清已完成项、受影响页和实测原因。源材料信息不足时使用“原文未报告”或“无法判断”。
- `failed` 表示无法生成可编辑稿。保留输入清点、可验证的主线与证据、尚缺能力和错误。如果缺少 `python-pptx`，标准库仍可检查包结构和递归验证契约。PDF 文本在 `pypdf` 与 `pdftotext` 间降级。真实预览缺少 `soffice` 或 Poppler 时保留 PPTX，并把预览标记为缺失。
- 在 900 秒、64 次模型请求预算内，优先写出带原始 `case_id` 和实际状态的检查点，再完成逐页复核。正式案例只使用现场材料。示例仅用于本地脱敏自测。
