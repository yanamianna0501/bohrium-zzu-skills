---
name: academic-talk-organization
description: >-
  按固定科研材料、报告目标、听众、时长与页数组织组会、答辩、评审或会议汇报。
  适用于生成或改编基于母版的可编辑 PowerPoint，编排主讲与备用页，准备 Q&A，
  逐页追溯引文、校准结论强度，并核验 PDF、PNG 和讲稿备注。
---

# 学术汇报内容组织

1. 在 `/app/work` 读取 `/input/case.json`、`/input/task.md` 和实际附件。遵循其中固定的 `report_goal`、`audience`、`duration_min`、`max_slides` 及模板、起稿要求。保留原始 `case_id` 与 `output_contract` 的嵌套字段。先保存检查点，再查阅 PDF 提取文本、论文图表和模板版式。

   ```bash
   python3 /skills/weekly-skill/scripts/talk_organizer.py probe --input-dir /input --output /app/output/result.json --probe-out probe.json
   ```

2. 在工作目录编写 `talk_plan.json`，字段见 [README.md](README.md)。围绕听众要判断的问题组织主线，给每张主讲页一个主张、切题的图表证据、正数分钟数和独立讲稿。把非主线细节移到备页，记录取舍理由。改编起稿时逐页指定要保留或移动的原页，新页使用模板语义版式。
3. 为每项科学主张及 Q&A 答案保留 `source_file`、原文逐字 `quote` 与材料定位。PDF 使用物理页码 `page`，其他材料使用章节、段落或表号 `locator`。记录适用条件、证据强度和未报告信息。用输入图或原表数据，讲稿也遵循同一证据边界。Q&A 写清追问、回答要点、证据和可切换的支撑页。

   ```bash
   python3 /skills/weekly-skill/scripts/talk_organizer.py build --input-dir /input --plan talk_plan.json --pptx /app/output/talk_deck.pptx --render --result /app/output/result.json
   python3 /skills/weekly-skill/scripts/talk_audit.py --input-dir /input --pptx /app/output/talk_deck.pptx --result /app/output/result.json --report /app/output/audit.json
   ```

4. 检查审计报告并打开渲染页，确认模板匹配、图例和公式可读、讲稿推进自然、数字及措辞与原文一致。每次修改 PPTX 后重导出 PDF 和全套 PNG。缺起稿、模板、文字层或工具时，在 `run_status` 记录原因并保留可用成果。只有文件与审计均通过才报告交付成功。依赖安装与降级见 [README.md](README.md)。
