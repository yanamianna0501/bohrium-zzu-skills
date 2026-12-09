# 学术汇报内容组织（`challenge-20870c35`）

## 好任务

学术汇报常受严格时长、页数上限与听众背景约束。单纯依靠模型拟定大纲容易出现预设用时与实际 PPTX 页数脱节、答辩 Q&A 与支撑材料缺乏关联、或强结论缺少原文页码与限定条件校准的问题。

## 好作品

- **硬约束独立核对**：`academic-talk-organization` 直接读取 `case.json` 中的冻结约束（汇报目标、听众画像、时长与页数上限），从研究材料与 PDF 逐页盘点证据后完成主讲/备选分页与 Q&A 预演，并在生成/改编真实 `.pptx` 后对照物理幻灯片页序重新核对页数、正用时与逐页独立备注。
- **支撑跳转与起稿改编**：支持插图、原生表格、POTX 语义版式与物理 Q&A/备用分隔页（含可跳转支撑页链接），支持对现有起稿保留母版重排与删减；使用 LibreOffice 与 Poppler 生成每页 PDF/PNG 并校验页序、非空白图像与时效性。

## 好效果

在标准 Python 3 下通过全部纯标准库审计与缺失依赖诊断测试；在完整科学计算运行时（含 `python-pptx`、LibreOffice 与 Poppler）下全流程自测全部通过，实际生成 8 页 PPTX、8 页 PDF 与 8 张 PNG 并完成像素级 parity 与多项篡改拦截（约束漂移、超时、缺失备注、越界证据、Q&A 断链、字体与过期预览）。真实案例分数与增益由 Harbor 平台评定。

调用与示例见 [SKILL.md](SKILL.md)、[README.md](README.md) 与 [examples/run_selftest.py](examples/run_selftest.py)。
