# 科研数据图表生成与编辑

用于玻尔挑战赛 challenge-1bd90d8a。读取 UTF-8 CSV、TSV 或 JSON 行对象，输出可编辑 SVG 及图元到表格的来源映射。支持 bar、grouped_bar、stacked_bar、line、scatter 和 heatmap。

## 调用示例

示例中的催化剂数据为合成数据。输出应包含实际运行生成的文件，示意字段见 [example_result.json](examples/example_result.json)。

```bash
python3 scripts/chart_builder.py inspect --input-dir examples --output out/result.json --profile-out out/data_profile.json
python3 scripts/chart_builder.py build --input-dir examples --spec examples/chart_spec.json --out-dir out
python3 scripts/chart_builder.py restyle --input-dir examples --spec examples/chart_spec.json --restyle examples/restyle_spec.json --out-dir out
python3 scripts/chart_audit.py --input-dir examples --result out/result.json --report out/audit.json
python3 examples/run_selftest.py
```

chart_spec.json 示例见 [chart_spec.json](examples/chart_spec.json)。data_file 是输入目录下的相对路径，x_col、y_cols 与 err_cols 使用原始列名，err_cols 按 y_cols 对齐。误差值按源表解释为对称误差幅度，error_semantics 记录 SD、SEM 等原表定义。x_label、x_unit、y_label、y_unit 控制轴标注。可用 journal preset 包含 nature_single、nature_double、science、cell、ieee 和 gb_academic。style_overrides 可覆盖物理尺寸、字体字号、线宽、调色盘与 DPI。用 contract_fields 提供案例独有的结果字段。

折线默认识别数值横轴，可用 x_scale 指定 numeric 或 categorical。数值折线沿输入行顺序连接，相邻有效行之间画线。数值轴缺失与无效行在 missing_rows 中标为 excluded。热图缺失格保留独立 N/A 样式及 masked 标记，y_value 在 JSON 中为 null。误差缺失点的正常图元仍会保留，具体位置写入 missing_errors。row_index 从零开始，指表头之后的源数据记录序号。

## 样式编辑与重新绑定

restyle 默认编辑输出目录中已有的 SVG，也可用 --source-svg 指定输入。已生成的图支持在原图元上改颜色、字体、标签和稿件尺寸，保留自定义节点与源表哈希。外部 SVG 可用 svg_edits 按唯一 ID 修改节点现有文字或展示属性，例如 `{"svg_edits":{"axis-title":{"text":"Response (mV)","font-family":"Arial"}}}`。外部 SVG 的源数据映射需要人工确认。

```bash
python3 scripts/chart_builder.py rebind --input-dir examples --spec examples/chart_spec.json --source-svg out/figure.svg --data-file experiment_data.csv --out-dir revised
```

将 --data-file 指向更新后的 CSV 可重算坐标、坐标轴和误差棒，配套保留新旧数据指纹。SVG 中自定义节点仍可编辑，图元内的 title 与 desc 按唯一的系列和横轴值重新附着。对于重复或删除的横轴值，保留未绑定注释并记录待复核项。独立注释保留坐标，重绑后应检查位置。通过 `python3 out/plot_figure.py --builder scripts/chart_builder.py --input-dir examples --out-dir replay` 重跑，编辑工作还需保留最终 SVG。

## 依赖与检查

Python 3.9+ 标准库运行数据剖析、绑定、SVG、结构与文件校验。可用的 Inkscape、librsvg、CairoSVG 或 Matplotlib 3.6+ 可导出预览。Matplotlib 支持工具生成的 SVG 图元。LibreOffice Draw 结合 Poppler 或 PyMuPDF 也是可用的导出路径。使用适合图中文字的系统字体，CJK 字形通过预览复核。

运行时读取 environment/resources.yaml，并记录库导入与工具版本探测结果。可用 Poppler 或 PyMuPDF 时从 PDF 生成 PNG 并重新渲染比对，Pillow 可验证采用不同编码的预览。审计检查 PNG 内容及 DPI、PDF 单页和物理尺寸，PDF 与 SVG 页尺寸允许 1 pt 的渲染器舍入差异且记录实际差值。没有可用的导出工具时保留 SVG，结果标为 partial。缺少比对工具时记录 unverified。未改动的旧预览只在有本工具的文件指纹确认归属后才移除。

脚本的绘图和来源产物都写入 --out-dir，旧 --work-dir 参数仍可传入。inspect 的 --profile-out 和 audit 的 --report 可显式指定目的地。导出审计核对哈希、尺寸、源值和基础标注。投稿前查看 PNG/PDF 并确认字体、标注位置和期刊要求。
