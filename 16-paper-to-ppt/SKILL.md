---
name: academic-paper-to-ppt
description: >-
  将科研论文 PDF 或文本材料转为继承指定 PPTX/POTX 母版、可编辑且带讲解备注的学术汇报，
  输出逐页证据、PDF/PNG 预览及渲染审计。适合有固定听众、时长和页数的论文汇报。
---

# 论文转学术 PPT

## 盘点原始材料

在 `/app/work` 读取 `/input/case.json`、`/input/task.md` 和真实论文、附件、模板。先确认 `case_id`、`output_contract`、听众、时间、页数和文件名。保留原始约束和证据范围。先写入运行检查点，再制作幻灯片。

```bash
python3 /skills/weekly-skill/scripts/paper_to_ppt.py probe --input-dir /input --output /app/output/result.json --inventory-out paper_inventory.json --media-dir paper_media
```

盘点记录 PDF 的 **1 起始物理页码**、逐页原文、编号、可能的表格与公式行及可提取图片。检查候选编号对应的图注、表头、条件和单位。扫描件、加密页、未提供的原图和无法验证的结果写入不确定项。

## 编排和生成演示

按研究问题、方法、结果、局限与结论组织 `slide_plan.json`。明确 `audience`，为每页给出 `duration_seconds`，按要求控制总时长及实际页数。按听众调整术语、图表细节和解释深度。每页保留一个核心主张、易讲述的要点、独立讲解备注和原文证据。每条 `source_anchors` 写相对 `source_file` 和连续 `quote`。引用 PDF 时填写物理 `page`。同一编号出现于多个材料或页时，用 `figure_source_file` 和 `figure_page` 指定实际证据。图片与可编辑表格的字段见 [README.md](README.md)。

```bash
python3 /skills/weekly-skill/scripts/paper_to_ppt.py build --input-dir /input --plan slide_plan.json --pptx /app/output/presentation.pptx --render --out-dir /app/output --result /app/output/result.json
```

保留案例要求的全部结果字段。用 `contract_fields` 提供脚本未生成的案例字段，包括原始契约要求的嵌套结构。依 `case.json` 调整产物文件名或补充产物。构建中断时保留诊断。缺图记录 `missing_media`，缺失或无效的指定模板记录 `template_fallback`。构建需要 `python-pptx` 和 Pillow。PDF 文本可用 Poppler `pdftotext` 或 `pypdf`，图像可用 `pypdf` 加 Pillow、`pdfimages` 或指定框的 `pdftoppm` 裁图。

## 核验并归档

```bash
python3 /skills/weekly-skill/scripts/ppt_evidence_audit.py --input-dir /input --pptx /app/output/presentation.pptx --result /app/output/result.json --report /app/output/audit.json --update-result
```

审计会从原文件复核证据，从 Office 文件复核母版、版式、图表、备注和文字几何，并使用 LibreOffice 和 Poppler 独立重渲 PDF/PNG。检查页序、内容、空白、时间戳和 `pdffonts`/`fc-list` 字体记录。逐页查看预览并核对科学主张、数值和单位，修正后重建及审计。依赖缺失或证据无法验证时交付已生成的产物，写明具体原因与影响。正式案例的科学结论、对照分数和工具状态以实际记录为准。
