# 合成示例任务

读取附件 `synthetic.pdf`，按阅读顺序重建章节和正文，保留题注、脚注、参考文献和公式原始字符。将表 1 输出为结构化行列、Markdown 和 HTML。标注物理页与印刷页码的差异，并列出无法读取的页面及其范围。

`result.json` 回填本例的 `case_id`、`sections`、`tables`、`document_file`。`document_file` 指向随结果提交的 Markdown。由 `make_fixture.py` 在运行时生成附件。
