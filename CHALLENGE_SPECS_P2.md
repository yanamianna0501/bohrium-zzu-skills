# 第二期 9 道赛题规格汇总（ZZU 分站赛 · 科研绘图与学术PPT）

> 数据来源：2026-12-09 实查 `https://play.bohrium.com/station/zzu/p2` 及 `playground task download`（0.1.61）获取的 9 题 `challenge.json` 与 `task.md`。

## 公共 Harbor 运行与交付契约

1. **目录与资源限制**：
   - 提交物会被安装至 `/skills/weekly-skill`，由 `official DeepSeek Harness` 在 3 个固定案例上运行（每条件重复 3 次，对比无 Skill 基线 Agent）。
   - 最多 **50 个 UTF-8 文本文件**，单文件 **≤ 500KB**，总体积 **≤ 2MB**，**禁止软链接（symlinks）**。
   - **提交包只收文本类文件**：严禁放入 `.pdf`、`.docx`、`.pptx`、`.png` 等二进制文件或未在允许清单中的资源扩展名（样例固定文本快照统一使用 `.json` / `.md` / `.txt` / `.py` / `.yaml` / `.csv` 并在临时工作目录物化）。
   - 每个 Skill 目录下包含：`SKILL.md`、`README.md`、`SUBMISSION.md`（好任务/好作品/好效果）、`GITHUB_URL.txt`、`scripts/`、`examples/`。
2. **运行时输入与输出契约**：
   - 输入位于 `/input/case.json` 与 `task.md`，附件按题型提供；工作目录 `/app/work`，最终产物与 `result.json` 输出到 `/app/output`。
   - **严禁根据领域标签臆测或编造数据/软件状态**。
   - 执行预算：**64 次模型请求、900 秒、单次回复 ≤ 16384 tokens（含推理）**。
   - 可编辑的 SVG / 图表 / PPTX 产物在运行时须生成真实可检视的 **PDF / PNG 渲染预览**；部分完成时如实标注 `status`、`reasons`、`uncertainty` 与 `handoff`。
   - 预装工具探测入口：`environment/resources.yaml`（含 `scientific-python`、`pdf-text-tool`、`pdf-render-tool`、`ocr-tool`、`latex-compiler`、`office-renderer`、`browser-automation`、`font-discovery`）。
3. **公共评分维度（100 分 + 5 分 GitHub 附加分）**：
   - 实际效果 40（完成度 15 + 正确性 15 + 完整性 5 + 可核验性 5）
   - 使用增益 25（质量增益 15 + 效率增益 5 + 增益可验证性 5）
   - 创新增益 15（新增能力 5 + 方法改进 5 + 创新证据 5）
   - 可靠体验 10（调用易用性 3 + 运行稳定性 4 + 异常处理 3）
   - 生态贡献 10（文档完整性 3 + 可复用性 4 + 推广价值 3）

---

## 第二期 9 题清单与专属交付目录

| 序号 | 方向 | 赛题名称 | Challenge ID | ARMI ID | 本地目录 | 专属修订约束 |
|---|---|---|---|---|---|---|
| 11 | 科研绘图 | 科研示意图生成与编辑 | `challenge-98e5a474` | `ARMI:2611.000058v1` | `11-scientific-diagram` | `editable_relationship_schematic`；真实可编辑 SVG/PNG/PDF + 保真编辑 |
| 12 | 科研绘图 | 科研数据图表生成与编辑 | `challenge-1bd90d8a` | `ARMI:2611.000059v2` | `12-data-chart` | `source_value_chart`；真实源数据绑定 + 可编辑 SVG/PDF/PNG |
| 13 | 科研绘图 | 生物机制图与通路图 | `challenge-83d4f050` | `ARMI:2611.000060v1` | `13-bio-pathway` | `biological_mechanism_pathway`；实体/调控方向/区室/图例与可编辑导出 |
| 14 | 科研绘图 | 实验装置与技术路线图 | `challenge-9034312d` | `ARMI:2611.000061v2` | `14-apparatus-route` | `apparatus_and_technical_route`；装置连接/步骤顺序/流向/分层路线与导出 |
| 15 | 科研绘图 | Graphical Abstract（图形摘要） | `graphical-abstract-7030fff2` | `ARMI:2611.000062v2` | `15-graphical-abstract` | `graphical_abstract`；问题→方法→结果→结论单页逻辑与可编辑导出 |
| 16 | 学术PPT | 论文转学术 PPT | `ppt-c7b80f0d` | `ARMI:2611.000071v2` | `16-paper-to-ppt` | 母版继承 + 页级证据映射 + 讲稿备注 + PDF/PNG预览 + `SUBMISSION.md` |
| 17 | 学术PPT | 学术 PPT 生成与编辑 | `ppt-6ad93034` | `ARMI:2611.000074v2` | `17-ppt-gen-edit` | 新建与局部保真编辑 + 逐页 diff + 证据保留 + PDF/PNG预览 + `SUBMISSION.md` |
| 18 | 学术PPT | 学术汇报内容组织 | `challenge-20870c35` | `ARMI:2611.000101v1` | `18-talk-organization` | 报告目标/听众/时长页数约束 + 主/备页分层 + Q&A 预演 + 证据校准 |
| 19 | 学术PPT | 学术 PPT 模板与格式适配 | `ppt-710fbc72` | `ARMI:2611.000103v2` | `19-ppt-template-adapt` | 真实母版版式映射 + 字体/图表等比适配 + 溢出校验 + PDF/PNG预览 + `SUBMISSION.md` |
