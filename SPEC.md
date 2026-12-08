# 内部人买卖跟踪器 — 规格 (SPEC)

Auto-refreshing US-stock insider trading tracker + alerts, managed on GitHub. 个人用，UI 简体中文，所有时间显示为「新加坡时间 (SGT, UTC+8)」并标注。

## 约束
- 数据只来自 SEC EDGAR：`https://data.sec.gov/submissions/CIK##########.json`，及 `https://www.sec.gov/Archives/edgar/data/...` 下的 Form 4/4A、Form 144 XML。ticker→CIK 用 `https://www.sec.gov/files/company_tickers.json`。
- SEC 公平访问：User-Agent 取自环境变量 `SEC_USER_AGENT`（未设置则报错退出，不得硬编码邮箱）；≤10 req/s（用 ~0.12s 间隔的限速器）；本地磁盘缓存（缓存目录 `.edgar_cache/`，进 .gitignore；已处理过的 accession 不重复下载）；429/5xx 退避重试。
- 只用 Python 3 标准库（urllib, xml.etree, json, argparse, unittest）——不要引入第三方依赖，Actions 里无需 pip install。前端是纯静态 HTML/CSS/JS，不依赖 CDN。
- `config/watchlist.json` 只有 tickers，已 seed（请勿改动其内容）。**仓库内任何地方不得出现持仓、成本、股数、盈亏。**
- 不要 push，不要创建远端仓库。只在本地 git 提交。
- 不要写任何文件到 dist/ build/ out/ target/ .cache/ 目录。生成的站点放 `docs/`（GitHub Pages 从 /docs 部署），数据 JSON 放 `data/` 并提交。

## 参考资料（只读，可借鉴思路，不要修改）
- /workspace/research-bot/insider/insider_scan.py — 已可用的 EDGAR Form 4/144 扫描器
- /workspace/research-bot/insider/report_2026-12-08.md — 日报样例，含 [高]/[中] 标记
- /workspace/research-bot/insider/10b5-1_plans_2026-12-07.md — 10b5-1 计划表格式

## 功能
### 1. 抓取 (`insider/fetch.py`, CLI: `python -m insider fetch [--tickers A,B] [--days 365] [--limit N]`)
- Form 4/4A：解析 nonDerivativeTransaction（以及 derivativeTransaction 中的 M 行可选）。字段：ticker、issuer、insider 姓名、职务/角色（董事/高管/10%股东，含 officerTitle）、交易代码 (S/P/F/G/M/A 等)、股数、价格、计算金额 (shares×price)、买入/卖出 (acquired/disposed)、10b5-1 标志（读 XML `aff10b5One` 复选框，或脚注文本含 10b5-1）、交易日期、申报日期、acceptance time、filing 链接（人类可读的 EDGAR index 页面）。
- Form 144：拟卖股数、金额、申报日期、申报人、是否 10b5-1 计划；与 Form 4 匹配（同一 ticker+人，Form 144 申报日之后出现的 code S Form 4，股数大致吻合）→ `matched: true/false`。未匹配的要高亮。
- 默认回看 365 天（每个 ticker 的 12 个月汇总需要）。首次全量，之后增量（缓存 + 只处理新 accession）。
- 外国私人发行人（如 ARM、GAU、NBIS 等不提交 Form 4 的）→ 标记「不适用(外国私人发行人)」而不是报错；新上市没有数据的标「未披露」。
- 输出 `data/transactions.json`、`data/form144.json`、`data/summary.json`（每 ticker：12 个月 code S 总股数、其中 10b5-1 股数、Form 144 拟卖股数、最近一次申报）、`data/meta.json`（生成时间 UTC + SGT、抓取范围、统计数、失败 ticker 列表）。
- 尽力做（草稿可只做部分）：`data/plans.json`：从 10-Q/10-K 的 Item 408(a) 抽取现行 10b5-1 计划（人、日期、最多卖出股数/金额、到期日、来源链接），抽不到标「未披露」，外国私人发行人标「不适用(外国私人发行人)」。若时间不够，可对 watchlist 子集运行并清楚标注，其余留 stub。

### 2. 提醒分级 (`insider/alerts.py`)
参考样例日报：
- [高]：code P 公开市场买入 金额 ≥ $100k；或单笔申报大额卖出 (股数>100,000 或 金额>$10M) 且 **非** 10b5-1 计划；或 计划外/10b5-1 以外的大额卖出；Form 144 超过 N 个交易日（默认 5）仍无对应 Form 4 且为大额。
- [中]：大额 10b5-1 卖出；任何 code P；Form 144 未匹配；新的 Form 144。
- 其余为 [低]/无提醒。
- 阈值放在 `config/alerts.json`。
- 每次 run 与上次对比（`data/alert_state.json` 存已通知的 key），只对**新**的 [高]/[中] 生成 `issue_body.md`（中文 Markdown，表格：级别、ticker、人/角色、动作、股数、金额、10b5-1、日期 SGT、链接）。没有新项则不产生/输出空。
- CLI：`python -m insider alerts --dry-run` 只打印 issue body 不改 state；`--write-state` 更新 state。
- 可选外部通知 hook（Slack/Telegram/邮件 webhook）：在 README 里文档说明，默认关闭（通过 secret `ALERT_WEBHOOK_URL` 是否存在判断），不要真的发送任何东西。

### 3. 页面 (`insider/site.py` → `docs/index.html`, `docs/data/*.json` 复制)
静态单页，纯 JS 读 JSON：
- 顶部：最后更新时间（SGT + UTC+8 标注）、数据范围、统计。
- Tab/区块：① 最新 Form 4 交易表 ② Form 144 通知（未匹配高亮）③ 按 ticker 12 个月汇总 ④ 现行 10b5-1 计划（含来源链接、未披露/不适用标注）⑤ 当前提醒。
- code P 买入绿色高亮；大额卖出标红/旗标；未匹配 Form 144 橙色高亮。
- 过滤：ticker、交易代码、10b5-1 (是/否/全部)、日期范围、最小金额；点击表头排序；移动端可读；中文界面，代码含义提示（S 公开市场卖出、P 买入、F 扣税、G 赠与、M 期权行权）。
- 页脚：数据来源 SEC EDGAR、非投资建议。

### 4. 自动化 (`.github/workflows/`)
- `refresh.yml`：cron 美股工作日每 2 小时（UTC 13:00–22:00 内，注意 cron 为 UTC）+ 每日一次（如 UTC 00:30，≈ 新加坡 08:30）；也支持 workflow_dispatch。步骤：checkout → setup-python → `python -m insider fetch` → `python -m insider site` → `python -m insider alerts --write-state`（若有 issue_body.md 则用 `actions/github-script` 或 `gh issue` 新建或更新同一个带 label `insider-alert` 的 open issue，追加 comment 或更新 body）→ 提交 data/ 与 docs/ 的变更（带 `[skip ci]`）→ 部署 GitHub Pages（`actions/upload-pages-artifact` + `actions/deploy-pages`，permissions 正确：contents write, issues write, pages write, id-token write）。用 `concurrency` 防止并发。
- `SEC_USER_AGENT` 来自 `secrets.SEC_USER_AGENT`。
- `test.yml`（可选）：PR/push 时跑 `python -m unittest`。

### 5. README（中英双语，`README.md`）
启用 Pages（Settings→Pages→Source: GitHub Actions）、设置 `SEC_USER_AGENT` secret（格式 "Name email"）、编辑 watchlist、通过 Issues 收提醒（Watch 仓库→Custom→Issues）、阈值配置、可选 webhook、本地运行方法、数据口径与局限、**公开仓库/Pages 会暴露你的关注名单的警告**（建议私有仓库；私有 Pages 需要 GitHub Pro/Team）。

### 6. 测试
`tests/` 里用 unittest，带小的真实样例 XML fixture（可从 /workspace/research-bot/insider/cache 复制一两个 Form 4 / Form 144 XML 作 fixture），覆盖：Form 4 解析、10b5-1 检测、Form 144 匹配、告警分级、issue body 生成。
