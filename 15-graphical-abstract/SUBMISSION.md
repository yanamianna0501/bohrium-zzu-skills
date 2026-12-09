# 可编辑科研图形摘要（`graphical-abstract-7030fff2`）

## 好任务

Graphical Abstract 需要在单页画布上以极高信息密度串联「问题 → 方法 → 核心结果 → 结论」，同时保证定量条形图不因零值、负值或混用单位而误导读者，且不因版面固定上限静默截断来源证据。

## 好作品

- **完整叙事与定量编码**：`sci-graphical-abstract` 将论文、实验记录与既有 SVG 转为四阶段单页可编辑图稿；空规格如实返回 `indeterminate`、缺阶段标为 `partial`；移除硬编码截断上限，要点与指标随版面动态重排或报告所需画布高度；分组条形共享零基线，正确编码负值、零值、多单位与实验条件。
- **保真编辑与多维审计**：局部编辑支持更新指标、条件徽标、要点、图层顺序与样式并保留未改图层和哈希记录；审计按指定 `source_file`（含 PDF 页码与表列）校验内容、图例、关系图元及递归结果契约，并核验 LibreOffice/Poppler 实出 PDF/PNG 的页数、尺寸与新鲜度。

## 好效果

在 Codex 沙箱内，`PATH` 上的 Python 3 和 Codex 随附的 Python 3.12 均通过 **13/13 项自测**，无跳过。两轮均自动使用 Codex 随附的 LibreOffice 与 Poppler 生成真实 PDF/PNG。自测覆盖空/缺阶段诊断、动态重排溢出报警、零基线正负与混用单位分组条形、PDF 页码溯源、局部编辑与陈旧预览拦截。正式基准对照与得分由 Harbor 平台统一产生。 [自测脚本](examples/run_selftest.py)

详细说明见 [SKILL.md](SKILL.md) 与 [README.md](README.md)。
