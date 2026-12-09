---
name: academic-ppt-gen-edit
description: >-
  根据科研材料和 PPTX/POTX 模板生成可编辑学术汇报，或定点更新既有 PPTX 的文字、讲稿、原生表图和插图。
  适用于明确受众、时长、页数和原文证据要求的学术演示任务，支持逐页证据、编辑回滚与 PDF/PNG 核验。
---

# 学术 PPT 生成与编辑

1. 从 `/app/work` 读取 `/input/case.json`、`/input/task.md` 和实际附件。记录受众、时长、页数、页序、母版和交付要求。以论文、数据和既有演示稿为准，保留未报告或不能确定的事项。

   ```bash
   python3 /skills/weekly-skill/scripts/ppt_gen_editor.py probe --input-dir /input --output /app/output/result.json --inventory-out deck_inventory.json
   ```

2. 根据原页或可靠材料编写计划。新建每页写清核心主张、简洁要点、独立讲稿和至少一个可核实的 `source_anchors`。每条锚点填 `source_file` 和原文 `quote` 或 `data`，注明原页、表、图或章节。PDF 页码从 1 开始，使用 `pypdf` 或 `pdftotext` 提取后回查原页。用已核对的数据创建原生表格、柱条图、折线图或散点图，保留列名、单位和图注。只有位图时保留原图及图号。

   ```bash
   python3 /skills/weekly-skill/scripts/ppt_gen_editor.py build --input-dir /input --spec deck_spec.json --pptx /app/output/deck.pptx --render --result /app/output/result.json
   ```

3. 既有文稿用编辑计划指定页、形状和匹配次数。使用 `shape_name` 或 `shape_id` 定位，用 `occurrence` 指定第几个匹配（从 1 开始）。从前轮 `slides_manifest` 继承锚点，为新论断补证据。若系统初始文稿无页级锚点，在计划的 `slides_manifest` 为所有页面补齐来源，再保存快照和编辑结果。

   ```bash
   python3 /skills/weekly-skill/scripts/ppt_gen_editor.py edit --input-dir /input --source-pptx /input/start.pptx --edits edit_plan.json --pptx /app/output/deck.pptx --backup-pptx rollback_before_edit.pptx --render --result /app/output/result.json
   python3 /skills/weekly-skill/scripts/ppt_edit_audit.py --input-dir /input --pptx /app/output/deck.pptx --result /app/output/result.json --source-pptx /input/start.pptx --edit-plan edit_plan.json --report /app/output/audit.json
   ```

   使用实际附件名替换上述 `start.pptx`。新建稿可单独运行审计，省略原稿和编辑计划参数。表图与计划参数见 [README.md](README.md)。

4. 检查实际可编辑稿、PDF 与逐页 PNG，修复越界、溢出、空白页、字体替换与证据缺失。复核母版遵循情况、图表单位、引用编号和演讲时长。交付 `result.json`、实际 PPTX、PDF、PNG 和案例要求的其他文件，保留原始 `case_id` 与所有 `output_contract` 字段。通过 `contract_fields` 补入案例专有字段，保留来源、不确定项、版本记录与真实运行状态。构建或编辑需要 `python-pptx`，导出需要 `soffice` 与 `pdftoppm`。若材料、工具或核验环节缺失，保存已完成的产物并标为 `partial`，无法产出时标为 `indeterminate`，写明原因。
