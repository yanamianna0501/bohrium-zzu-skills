# AGENTS.md — 玻尔高校挑战赛 · 郑大分站赛（第一期）

本仓库用于开发、自测并提交 **玻尔高校挑战赛 · 郑州大学分站赛（第一期）** 的科研 AI Skill 作品。任何进入本工作区的 AI Agent 与开发者均须遵守以下规范。

---

## 1. 赛事与账号基线

- **赛事名称**：玻尔高校挑战赛 · 郑州大学分站赛（第一期，沿用「玻尔AI产品周赛」第二期赛制与赛题）
- **竞赛主题**：AI 文献阅读与学术写作（共 10 道题；第二期 `12.09–12.15` 主题为「科研绘图与学术幻灯片」）
- **赛程时间**：
  - **第一期提交**：2026-11-27（周五）— 2026-12-03（周四）（线上提交；`11-27 19:30` 郑大专场线上培训）
  - **第一期出榜**：2026-12-04（周五）— 2026-12-08（周二）
  - **第二期提交**：2026-12-09（周三）— 2026-12-15（周二）
- **平台与专区地址**：
  - 平台首页：`https://play.bohrium.com`
  - 郑大分站主页：`https://play.bohrium.com/station/zzu`（已上线，`Registration open`）
  - 第一期赛题页：`https://play.bohrium.com/station/zzu/p1`
  - 第二期预告页：`https://play.bohrium.com/station/zzu/p2`
  - 郑大分站排行榜：`https://play.bohrium.com/leaderboard?c=bohr-product&school=zzu&period=1&track=total`
- **参赛账号**：`Bright Parrot`（User ID `@4759910`，所属机构：`郑州大学`）
- **计分与奖励机制**：
  - **10 题总分制**：每题独立打分，最终按 10 题总分累加排名（一/二/三/完赛奖按比例分档；前 100 名有效参赛者另赠帆布袋）。
  - **激励发放顺序**：报名表仅用于估算人数，**实际参赛奖励发放以后台提交作品顺序为准**（本地自测充分后尽早完成有效提交）。
  - **算力支持**：每位参赛者发放 `100,000` 光子（30 天有效）。
  - **提交配额**：赛事题每人每题最多提交 **10 次**（出分计 1 次；上传失败或评测报错不占名额）。在确认开放正式提交及算力到位前，仅做本地开发与自测，勿提前消耗正式提交次数。

---

## 2. 10 道赛题清单与对应 Challenge ID

| 序号 | 方向 | 赛题名称 | Challenge ID | 赛题页面 |
|---|---|---|---|---|
| 01 | 文献阅读 | 阅读01｜文献文档解析 | `product-arena-08-3027d350` | https://play.bohrium.com/challenge/product-arena-08-3027d350 |
| 02 | 文献阅读 | 阅读03｜文献翻译 | `product-arena-01-5a9928c1` | https://play.bohrium.com/challenge/product-arena-01-5a9928c1/guide |
| 03 | 文献阅读 | 文献总结与结构化笔记 | `product-arena-06-6d8cf72b` | https://play.bohrium.com/challenge/product-arena-06-6d8cf72b/guide |
| 04 | 文献阅读 | 阅读14｜Nanopublication | `product-arena-09-0e8befd4` | https://play.bohrium.com/challenge/product-arena-09-0e8befd4/guide |
| 05 | 文献阅读 | 阅读15｜文献知识图谱构建 | `product-arena-10-760d1a0b` | https://play.bohrium.com/challenge/product-arena-10-760d1a0b/guide |
| 06 | 学术写作 | 写作02｜学术语言润色 | `product-arena-02-7051d92d` | https://play.bohrium.com/challenge/product-arena-02-7051d92d/guide |
| 07 | 学术写作 | 写作04｜参考文献与引用管理 | `product-arena-03-429cc14d` | https://play.bohrium.com/challenge/product-arena-03-429cc14d/guide |
| 08 | 学术写作 | 写作08｜引言与相关工作写作 | `product-arena-04-4b82ad21` | https://play.bohrium.com/challenge/product-arena-04-4b82ad21/guide |
| 09 | 学术写作 | 写作09｜方法与实验章节写作 | `product-arena-05-64faa4a2` | https://play.bohrium.com/challenge/product-arena-05-64faa4a2/guide |
| 10 | 学术写作 | 写作13｜LaTeX 写作与编译 | `product-arena-07-865de7e4` | https://play.bohrium.com/challenge/product-arena-07-865de7e4/guide |

---

## 3. 评分标准与合规红线

### 单题分值（100 分 + 5 分附加分）
- **实际效果（40 分）**：任务完成度 15 + 结果正确性 15 + 结果完整性 5 + 结果可核验性 5
- **使用增益（25 分）**：质量增益 15 + 效率增益 5 + 增益可验证性 5（平台会在 3 个固定隐藏案例上对比「无 Skill 基础 Agent」vs「加载 Skill 的 Agent」）
- **创新增益（15 分）**：新增能力 5 + 方法改进 5 + 创新证据 5
- **可靠体验（10 分）**：调用与易用性 3 + 运行稳定性 4 + 异常处理 3
- **生态贡献（10 分）**：文档完整性 3 + 资源可复用性 4 + 分享推广价值 3
- **GitHub 公开链接（+5 分）**：提交目录根路径放置 `GITHUB_URL.txt`，第一行写无需登录即可访问的 GitHub 公开链接（可选第二行写相对路径）。

### 安全与版权红线
1. **公开授权风险隔离**：提交参赛即默认授权玻尔平台免费、非独占展示及在 Skill Market 上架。**严禁**在任何 Skill、脚本、示例或 GitHub 仓库中放入未发表课题涉密数据、私有论文全文、个人隐私信息、本地绝对路径或 API 密钥（`PLAYGROUND_TOKEN` 等）。
2. **禁止伪造输出**：绝不提交写死的答案、假造数据或编造的评估结果；输入缺失、无法判断、外部工具报错或部分完成时必须如实标注。

---

## 4. 目录组织与单题交付结构

每道题在本仓库下建立独立目录（严禁跨目录软链接或运行期相对外部目录引用，确保单目录可直接作为提交物打包）：

```text
.
├── AGENTS.md
├── CHALLENGE_SPECS.md      # 10 道赛题完整规格汇总（工作区参考，不随单题提交）
├── 01-pdf-parse/           # product-arena-08-3027d350（阅读01｜文献文档解析）
├── 02-lit-translate/         # product-arena-01-5a9928c1（阅读03｜文献翻译）
├── 03-lit-summary-notes/     # product-arena-06-6d8cf72b（阅读10｜文献总结与结构化笔记）
├── 04-nanopublication/       # product-arena-09-0e8befd4（阅读14｜Nanopublication）
├── 05-lit-kg/                # product-arena-10-760d1a0b（阅读15｜文献知识图谱构建）
├── 06-academic-polish/       # product-arena-02-7051d92d（写作02｜学术语言润色）
├── 07-citation-mgmt/         # product-arena-03-429cc14d（写作04｜参考文献与引用管理）
├── 08-intro-related-work/    # product-arena-04-4b82ad21（写作08｜引言与相关工作写作）
├── 09-methods-experiments/   # product-arena-05-64faa4a2（写作09｜方法与实验章节写作）
└── 10-latex-write/           # product-arena-07-865de7e4（写作13｜LaTeX 写作与编译）
```

每个单题目录下包含：
- `SKILL.md`：核心 Skill（必须包含合法 YAML frontmatter: `name`, `description`）
- `README.md`：方法说明、依赖版本/降级方案、调用方式与最小示例输出（标明为示例）
- `GITHUB_URL.txt`：第 1 行填公开 GitHub 目录链接（可选第 2 行写相对路径）
- `scripts/`：Python 确定性工具/校验脚本（纯相对路径，优先标准库，禁止硬编码本地路径）
- `examples/`：最小脱敏调用示例与本地自测样例/测试脚本

### Harbor 运行环境硬约束（Runtime Contract）
- **文件数量与体积**：Skill 资源最多 **50 个 UTF-8 文本文件**，单文件 **≤ 500KB**，总体积 **≤ 2MB**，**禁止软链接（symlinks）**。
- **执行路径约定**：评测机将提交内容安装至 `/skills/weekly-skill` 并运行官方 DeepSeek Harness；运行时输入位于 `/input/case.json` 与 `task.md`，工作目录 `/app/work`，最终产物与 `result.json` 输出到 `/app/output`。
- **执行预算**：单次运行上限 64 次模型请求、900 秒、单次回复 ≤ 16384 tokens（含推理）。
- **输出三要素**：每个 Skill 的输出规范必须要求保留 **(1) 主结果（含 `case_id` 等契约字段）**、**(2) 证据与边界（页码/段落/图表/公式定位 + 未报告与不确定项）**、**(3) 运行状态（成功/部分完成/无法判断及原因）**。

---

## 5. Skill 设计原则（拿高分要点）

1. **用代码保证「使用增益」而非纯堆 Prompt**：
   - 基础 Agent 容易在多栏串栏、引用格式一致性、RDF/Turtle 语法、LaTeX 编译报错、数值与原文不一致上失分；应通过 Python 确定性校验脚本（解析校验、正则/AST 核对、Schema 验证、锚点回溯、自检清单）提供基础 Agent 本身不具备的稳定能力。
2. **先读真实输入再产出**：
   - `SKILL.md` 中必须显式指示 Agent 读取 `/input/case.json`、`task.md` 及实际附件，不得根据领域标签臆测内容。
3. **可移植与自包含**：
   - 优先使用 Python 标准库或评测容器常见科学计算/PDF 工具；如依赖第三方库，须在 `README.md` 与 `SKILL.md` 中写明安装检查与降级方案（fallback）。
4. **先本地验证再提交**：
   - 每次修改后必须在本地用脱敏样例实测脚本语法、边界异常（空输入、扫描件无文本层、缺失字段）和完整输出结构。

---

## 6. 拉题、校验与提交流程

- **令牌配置**：在 `https://play.bohrium.com/dashboard` →「API 与 Agent」生成令牌，仅通过环境变量注入：
  ```bash
  export PLAYGROUND_TOKEN="asp_xxx"
  ```
- **安装 CLI**（Linux / macOS / Git Bash / WSL，需 Node.js ≥ 20）：
  ```bash
  curl -fsSL https://play.bohrium.com/install.sh | bash
  ```
  *(对应 npm 包：`https://play.bohrium.com/packages/paper2arm-playground-cli-0.1.57.tgz`)*
- **常用命令**：
  ```bash
  # 1. 下载指定题目与资源
  playground task download --challenge-id <challenge-id> --out <dir>

  # 2. 校验 Agent 原始会话轨迹（.jsonl）
  playground trace validate --trace <session.jsonl>

  # 3. 本地预检打包（不发送）
  playground submit --challenge-id <challenge-id> --outputs <submission-dir> --trace <session.jsonl> --dry-run

  # 4. 正式提交（需留存真实运行轨迹，无轨迹会被拒收）
  playground submit --challenge-id <challenge-id> --outputs <submission-dir> --trace <session.jsonl>

  # 5. 查询评测状态
  playground status --attempt-id <attempt-id>
  ```
