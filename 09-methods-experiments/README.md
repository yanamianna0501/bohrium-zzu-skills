# 写作09｜方法与实验章节写作

赛题 product-arena-05-64faa4a2。Skill 从实验工程材料生成带来源的论文方法和实验章节。入口为 [SKILL.md](SKILL.md)。

## 方法和使用增益

- **参数定位。** 将配置、代码默认值、命令和运行记录统一成带参数名、值、单位、作用范围、来源类型、相对路径和行号的证据条目。保留相同参数的多条证据，便于定位覆盖顺序。
- **差异检测。** 统一别名和数字表示，用参数及范围比较材料中的值，包括同一文件内的差异。科学计数法与其等值小数不会报警。带显式运行或阶段标识的日志按范围核对。差异提示需要回查的运行或配置。
- **正文校验。** 回读原始材料，核对 Markdown 来源表、正文数字和行号，以及 result.json 中的参数出处、运行状态及契约字段。报告包含错误所在行。手工改动示例数值或其行号即可验证拦截。
- **接续写作。** 从事实清单生成缺口问题。作者可按缺口补充运行标识、数据快照、复现环境或对照材料。

## 依赖与读取边界

使用 Python 3.9 及以上，零第三方依赖。JSON 用标准库验证并定位键，Python 用 AST 静态提取，CSV 记录原始行号，命令采用 shlex 解析。YAML 与 INI 支持常见标量、节或缩进映射、简单列表。TOML 在 Python 3.11+ 使用 tomllib 解析单行赋值，3.9–3.10 回退到简易标量/列表解析。日志和 Markdown 采用键值模式、已知版本标签和参数表行匹配。抽取器无法求值动态 Python、Shell 展开、YAML 锚点及多行复杂语法。手工定位这些材料的实际值并在报告中标明校验边界。

脚本读取 UTF-8 或带 BOM 的 UTF-8，跳过链接和隐藏目录。单份运行材料自动读取上限为 4 MB。超限或不可读时会记录问题，需给出与运行对应的日志片段。源位置以扫描目录为根。扫描目录应仅含输入材料，脚本输出请放在目录外。

## CLI 与合成示例

在本题目录执行。

~~~sh
python examples/make_materials.py work/materials
python scripts/extract_experiment_facts.py --input-dir work/materials --output work/experiment_facts.json
python scripts/verify_methods_draft.py --input-dir work/materials --case work/materials/case.json --draft examples/example_draft.md --result examples/example_result.json
python examples/run_selftest.py
~~~

省略 --output 时将 JSON 写入标准输出。校验退出码为 0 表示报告通过，1 表示发现错误。机器可读的 output_contract 支持字段字符串或列表、required_fields、fields、直接字段映射，以及 JSON Schema 的 required、properties、items、type、enum、const 和 additionalProperties。遇到脚本无法识别的结构时，按任务原文补做人工核验。校验器排除命令行指定的草稿、case、结果和报告路径及其硬链接。

示例材料、草稿及 [example_result.json](examples/example_result.json) 均为合成演示（`run.log` 为兼容 Skill 打包规范保存为 `examples/run_log_fixture.txt`，由 `make_materials.py` 物化到工作目录）。示例结果保留配置中的学习率 1e-3（config.yaml:L8）和目标日志的实际学习率 5e-4（run.log:L3）。复现命令记录与该日志一致。示例保留对照和验证设置的缺口。

| 参数名 | 参数值 | 单位 | 作用对象 | 来源位置/文件行号 |
| --- | --- | --- | --- | --- |
| learning_rate | 0.0005 | — | 本次训练 | run.log:L3 |

正文用明确的名称约束数字，例如「本次训练学习率为 0.0005」。来源表按上面五列填写。无量纲用「—」；epoch、样本数等可用 samples、epochs、steps、runs 及其常见中文单位。推荐直接复用抽取报告中的值和单位。校验器可识别中英常用字段名、科学计数法、分组和列出的种子。对正文上下文含糊但数值命中来源表的情况，报告提示人工核对。抽取、文稿和契约均通过后，仍需读原文核对运行归属、实验实际执行及结论适用范围。

## 异常处理

| 情况 | 处理 |
| --- | --- |
| 缺文件、权限不足或解析失败 | 用其余材料撰写可核实部分，记录文件、原因和需要补充的内容。无法抽取任何事实时记录 undetermined。 |
| 配置与日志冲突 | 保留两处及其行号，结合命令、运行标识和覆盖顺序判断正文采用的值。证据不完整时列为待作者确认。 |
| 正文参数或数字无出处 | 依据报告回查表项及原行。无法核实则移到缺口清单，或按契约标为未报告。 |
| 数据集版本及运行依赖不明 | 保留材料中的已知名称，询问快照、运行清单或锁定文件，并明确对复现的影响。 |
| 题目规定额外交付字段 | 按实际 case.json 编写并校验 result.json，保留任务要求的额外产物。 |

Harbor 运行路径见 SKILL.md。正式提交前将 GITHUB_URL.txt 的占位符换成无需登录即可访问的公开仓库链接。
