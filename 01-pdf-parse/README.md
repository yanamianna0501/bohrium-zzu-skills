# 阅读01｜文献文档解析

赛题 `product-arena-08-3027d350`，Harbor Skill `lit-pdf-parse`。入口 [SKILL.md](SKILL.md)，依实际 case 和任务说明交付。

## 使用增益

- 从几何坐标恢复阅读流。栏分隔要求两侧文字在纵向有并行证据，通栏标题或表格重新划分阅读区间。表题跟随其通栏表格。页内每块保留坐标，重复页眉页脚移出正文后仍可查。
- 表格共用一份结构化单元格数据生成 JSON、Markdown 与 HTML。用几何网格支持合并范围，保留无法确认的边界以及合并占位，避免把缺值填成空字符串。
- 用同一份清单检查动态契约、逐页覆盖、不可读区的证据滥用及疑似页眉页脚残留。清单逐步落盘，使预算中断时仍可提交有证据的部分。自测提供可复现的通过与拦截案例。使用增益描述来自实现和合成自测，平台基线对照得分待 Harbor 实测。

## 依赖与降级

Python 3.10+。下表版本为本地集成自测环境。只安装需要的后端，Harbor 可使用已安装的依赖。

| 优先级 | 库与验证版本 | 可用能力与降级 |
|---|---|---|
| 1 | PyMuPDF 1.28.0 | 文字、字形跨度与字号、图像区域、表格网格。旧版本缺少 `find_tables` 时自动尝试 pdfplumber。 |
| 2 | pdfplumber 0.11.10 | 词坐标、栏序和网格表。字体上下标线索少于 PyMuPDF。 |
| 3 | pypdf 6.14.2 | 逐页文字和页数。坐标、表格及栏序未核验，输出标记限制。 |
| 4 | Python 标准库 | 有界读取文件头和尾部，提示版本、加密标记、候选页数。压缩对象和损坏文件可能隐藏这些标记。清单的正式页数置空，文本和坐标留空。 |

```bash
python -m pip show PyMuPDF pdfplumber pypdf
python -m pip install PyMuPDF pdfplumber pypdf
```

## CLI 与示例

从本目录运行。将合成 PDF 与清单生成到临时工作目录，正式打包只需本目录里的文本源文件。

```bash
mkdir demo
python examples/make_fixture.py demo/synthetic.pdf
python scripts/pdf_layout_extract.py demo/synthetic.pdf --out demo/layout.json
python scripts/verify_parse_output.py --case examples/case.json --result examples/example_result.json --manifest demo/layout.json --report demo/verify.json
python examples/run_selftest.py
```

静态示例锚点来自 PyMuPDF。本地没有该库时可重新提取并使用实际清单的锚点，或运行自测覆盖当前可用后端。提取脚本支持 `--backend {auto,fitz,pdfplumber,pypdf,stdlib}`、`--seconds` 和 `--source-id`。读取异常仍写结构化清单，状态由其中的 `status` 和 `reason` 表达。核验脚本接受可选 `--case`、重复的 `--manifest` 和可选 `--report`。核验失败退出码为 1。支持字段列表、字段映射与对象 JSON Schema 的字段覆盖，包括简单类型、枚举、常量、子对象必需字段和数组元素类型。复杂 Schema 约束及逐字准确性需结合任务与实际 PDF 核对。

### 示例输出 / Example Output

以下为 [example_result.json](examples/example_result.json) 的节选。完整示例附有 [Markdown 正文](examples/example_document.md)。数据均由合成 PDF 生成，页 3 放置了一个无文本层的示例图像。

```json
{
  "case_id": "synthetic-layout-001",
  "status": "partial",
  "status_reason": "第 3 页为仅含图像且没有文本层的页面。",
  "handoff": ["人工查看物理页 3 的 p3_b1 图像区域。"]
}
```

## 异常处理

| 输入情况 | 提取结果 | 人工复核位置 |
|---|---|---|
| 空文件、损坏文件 | 记录头部或后端诊断。修复可读时保留已读部分并标记 `partial`。 | 原始附件及重新取得的 PDF |
| 需要密码的 PDF | 记录加密并保持内容为空。候选页数单列。 | 取得授权后的可打开版本 |
| 无文本层或图片表格 | 保留可获得的图像或区域锚点。整份无可读内容为 `indeterminate`，混合内容为 `partial`。 | 原 PDF 的图像矩形 |
| 疑似乱码或局部字体映射缺失 | 标注源区块，保留可读区。原始乱码只作诊断。 | 使用其他后端或原页对照 |
| 无网格表、跨页表、不确定合并 | 自动检测以有边线网格为主。无几何依据的区域标为未知，跨页段带锚点分别保留供复核。 | 表号、续表标识、单位、列对齐 |
| 印刷页号与物理页异号 | 原样给出已确认印刷页号与差异标记。边缘页号用一致的页序或 PDF 页标签交叉确认。 | 边缘候选和 PDF 页标签 |
| 复杂混栏、公式和脚注 | 先保存顺序、候选类型与能取得的字形跨度。 | 跨栏转折、混合列宽、数学符号、脚注编号 |

`bbox` 按 `[x0, y0, x1, y1]` 记录，单位为 PDF 点，原点在所用后端的页局部左上角。PyMuPDF 坐标以未旋转页面为参考，清单另存 `rotation`。物理页号与锚点从 1 起始。单元格索引从 0 起始。Markdown 表头的 `Column 1` 等仅为显示列名，原行仍保留。

`GITHUB_URL.txt` 按交付要求预留公开仓库链接。
