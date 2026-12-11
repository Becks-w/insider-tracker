# 内部人买卖跟踪器 · Insider Trading Tracker

**中文** | [English](#english)

> [!WARNING]
> **公开仓库 / 公开 Pages 会暴露你的关注名单。** `config/watchlist.json`、`data/`、`docs/` 以及自动生成的 Issue 都会显示你关注了哪些 ticker。
> **强烈建议使用私有仓库。** 注意：私有仓库的 GitHub Pages 需要 **GitHub Pro / Team / Enterprise** 方案；免费账号可以**不启用 Pages**，只用 Issues 提醒 + 直接在仓库里查看 `data/*.json`（或本地打开页面，见下文），一样可用。

---

## 中文

自动刷新的美股内部人交易跟踪器 + 提醒，托管在 GitHub 上（Actions 定时抓取、Issues 推送提醒、Pages 展示页面）。

- 数据只来自 **SEC EDGAR**：Form 4 / 4A、Form 144、10-Q/10-K 中的 Item 408(a) 10b5-1 计划披露。
- 只用 Python 3 标准库，Actions 中无需 `pip install`；前端为纯静态 HTML/CSS/JS，不依赖 CDN。
- 页面为简体中文，所有时间显示为 **新加坡时间 SGT (UTC+8)**。
- 关注名单只包含 ticker —— 仓库中**不存储任何持仓、成本、股数或盈亏**。（页面里的「交易后持股」是内部人在 SEC 申报中披露的持股，属公开数据，与你本人无关。）

### 目录结构

| 路径 | 说明 |
|---|---|
| `config/watchlist.json` | 关注的 ticker 列表（仅 ticker） |
| `config/alerts.json` | 提醒阈值 |
| `insider/` | Python 包：`fetch` 抓取、`alerts` 分级、`site` 生成页面、`changed` 变更检测 |
| `data/` | 抓取结果 JSON（提交进仓库） |
| `docs/` | 生成的静态站点（Pages 部署此目录） |
| `.github/workflows/refresh.yml` | 定时刷新 + 提醒 + 部署 Pages |
| `.github/workflows/test.yml` | push / PR 时跑单元测试 |
| `.edgar_cache/` | 本地 EDGAR 缓存（已在 `.gitignore` 中，永不提交） |

### 首次发布清单（First publish checklist）

本地仓库已提交但**尚未推送**。按顺序执行：

1. **创建私有仓库并推送**（需已安装并登录 `gh`）：
   ```bash
   gh repo create <name> --private --source . --push
   ```
   > 本地分支是 `master`。若希望默认分支为 `main`，先执行 `git branch -M main` 再创建仓库。
2. **设置 secret `SEC_USER_AGENT`**（必需，格式 `"Your Name your@email.com"`；SEC 公平访问政策要求可联系的 UA）：
   ```bash
   gh secret set SEC_USER_AGENT --body "Your Name your@email.com"
   ```
   或：Settings → Secrets and variables → Actions → New repository secret。
3. **启用 Pages**（可选；私有仓库需 Pro/Team/Enterprise）：Settings → Pages → Build and deployment → **Source: GitHub Actions**。
   不启用也没关系：工作流中的 Pages 部署步骤会失败（deploy job 显示红色），但抓取、提醒、提交都会照常完成；提醒中的站点链接会被省略。若不打算用 Pages，可删除 `refresh.yml` 里的 `Upload Pages artifact` 步骤和 `deploy` job。
4. **手动触发一次工作流**：
   ```bash
   gh workflow run refresh.yml
   gh run watch          # 观察进度
   ```
   或：Actions → refresh → Run workflow。
5. **订阅提醒通知**：仓库页面右上角 **Watch → Custom → 勾选 Issues → Apply**。并确认 GitHub 账号的通知设置（Settings → Notifications）开启了邮件 / 手机推送。
6. 首次运行完成后检查：Actions 日志无错误；Issues 中出现带 `insider-alert` 标签的 issue（见下文「首次运行」）；Pages 地址可访问；仓库多了一个 `data: refresh … [skip ci]` 提交。

### 自动化（`refresh.yml`）

- **触发**：美股交易日（周一至五）UTC 13:15–21:15 每 2 小时（= SGT 21:15–05:15）；每天 UTC 00:30（= SGT 08:30）补抓一次；周一至五 UTC 12:35（= SGT 20:35）盘前 Telegram 摘要那一次；以及手动 `workflow_dispatch`（可勾选 `send_digest` 同时发摘要）。cron 为 UTC。
- **步骤**：checkout → 单元测试 → `fetch` → `alerts --write-state` → `site` → 新建/追加 Issue → （可选 webhook）→ （仅摘要那次）Telegram 摘要 → 有实质变化时提交 `data/` `docs/`（带 `[skip ci]`）→ 部署 Pages。
- 使用 `concurrency` 防止并发运行；权限：`contents/issues/pages: write`、`id-token: write`。
- 只有时间戳变化时不提交（`python -m insider changed` 判断），避免无意义提交；Pages 仍会部署，所以页面上的「最后更新」时间总是最新。

### 通过 Issues 接收提醒

- 每次运行只对**新的** [高]/[中] 提醒生成 `issue_body.md`（中文表格：级别、ticker、人/角色、动作、股数、金额、10b5-1、日期 SGT、链接）。
- 如果已有带 `insider-alert` 标签的 open issue，就**追加 comment**；否则新建一个。想「清零」时关闭该 issue 即可，下次有新提醒会新开一个。
- 已通知的 key 记录在 `data/alert_state.json`，不会重复提醒。

**首次运行的行为**：仓库里**没有**提交 `data/alert_state.json`（本地只跑过 dry-run / 无 state 模式）。所以第一次 Actions 运行被视为「首次运行」：只把近 `lookback_days_first_run`（默认 3）天内的 [高]/[中] 提醒放进**第一个 issue**（避免一次性灌入一年的历史），随后 state 被提交进仓库；之后每次只提醒新增项（回看 `lookback_days`，默认 10 天）。如需重置，删除 `data/alert_state.json` 并提交即可。

### 提醒分级与阈值（`config/alerts.json`）

| 级别 | 规则 |
|---|---|
| **[高]** | code P 公开市场买入金额 ≥ `purchase_amount_high`（$100k）；单笔申报大额卖出（股数 > `large_sell_shares` 100,000 或金额 > `large_sell_amount` $10M）且**非** 10b5-1；大额 Form 144 超过 `form144_stale_trading_days`（5）个交易日仍无对应 Form 4 |
| **[中]** | 大额 10b5-1 卖出；任何 code P 买入；Form 144 未匹配；新的 Form 144 |
| [低] / 无 | 其余 |

其他字段：`lookback_days_first_run`（首次运行回看天数）、`lookback_days`（之后的回看天数）、`current_days`（页面「当前提醒」显示的天数）、`max_issue_rows`（issue 中最多行数，超出部分提示去页面看）、`form144_new_min_value`（「新 Form 144」的最小金额）、`state_retention_days`（state 中 key 保留天数）。

### 可选：外部 webhook（默认关闭）

在 Secrets 中添加 `ALERT_WEBHOOK_URL` 后，工作流会在有新提醒时向该 URL `POST` JSON `{"text": "<issue body markdown>"}`（Slack incoming webhook 兼容格式）。**未设置该 secret 时此步骤完全跳过，不会发送任何东西。** Telegram / 邮件等需要不同的 payload，可自行修改 `refresh.yml` 中的 `Optional webhook` 步骤（或接一个转发服务）。

### 盘前 Telegram 摘要（缺 secret 时自动跳过）

每个工作日新加坡时间 **20:35**（cron `35 12 * * 1-5` UTC）的那次 `refresh` 在抓完最新数据后发一条中文摘要，比美股开盘（冬令 22:30 / 夏令 21:30 SGT）早约 1–2 小时。内容：

1. **[高] 新增提醒**（上限 10 条）、**[中] 新增提醒**（上限 5 条，Form 144 类不在这里列）；
2. **本期公开市场交易**（Form 4，同一申报合并）：买入/卖出的笔数与金额合计、其中 10b5-1 金额，以及买入前 5 / 卖出前 5（已在上方列出的不重复）；
3. **新 Form 144 拟卖出**（上限 5 条，标注是否已匹配 Form 4、是否 10b5-1）；
4. 近 14 天 [高]/[中] 提醒数，以及网页（`#alerts`）和 Issue #1 的链接。每条交易/申报的标题都链到 EDGAR 原文。窗口内没有任何新申报时只发一句「本期无新增内部人申报」。

- **统计窗口**：从上一次**实际发送成功**的摘要（记在 `data/digest_state.json`）到本次抓取时刻，所以周一的摘要会覆盖周末（包含周五的申报，它们周六凌晨才抓到）。已报过的条目不会重复；首次发送回看 24 小时（周一 72 小时）。
- **格式**：Telegram HTML，关闭链接预览，超过 3900 字符自动拆成多条。
- **不会让刷新失败**：没设 `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` 时只打一行日志并跳过；发送失败时该步骤标红但数据提交和 Pages 部署照常，状态不前进，下一次摘要会把缺口补上。日志里不会打印 token。
- **只在两种情况发送**：摘要那条 cron，或手动运行 `refresh` 时勾选 `send_digest`（会真的发送）。

**添加 secret（只需做一次，secret 不能跨仓库共用）**：
1. 取得 bot token 和 chat id（与 My AI Digest 同一个 bot 即可：Mac 上 `~/.ai-capital-flows/.env` 里的 `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID`；也可用 @BotFather 新建 bot，再给它发一条消息后访问 `https://api.telegram.org/bot<TOKEN>/getUpdates` 找 `chat.id`）。
2. 仓库 **Settings → Secrets and variables → Actions → New repository secret**，分别新建 `TELEGRAM_BOT_TOKEN` 和 `TELEGRAM_CHAT_ID`，粘贴值，保存。或命令行：`gh secret set TELEGRAM_BOT_TOKEN -R Becks-w/insider-tracker`（回车后粘贴，不要把值写进命令或仓库）。
3. 想先测试：Actions → refresh → Run workflow → 勾选 `send_digest`。这会真的往 Telegram 发一条，且推进 `digest_state.json`。

本地预览（不发送、不写文件）：

```bash
python3 -m insider digest --dry-run                    # 按 data/digest_state.json 的窗口预览
python3 -m insider digest --dry-run --since-hours 72   # 忽略 state，预览最近 72 小时
```

### 编辑关注名单

编辑 `config/watchlist.json` 中的 `tickers` 数组（只放 ticker），提交并推送。下一次运行会自动对新 ticker 做 365 天全量抓取。删除的 ticker 其数据会在下次全量运行时移除。

### 本地运行

```bash
export SEC_USER_AGENT="Your Name your@email.com"   # 必需；未设置会报错退出

python3 -m insider fetch                      # 抓取全部 watchlist（默认回看 365 天，增量）
python3 -m insider fetch --tickers NVDA,ANET  # 只抓部分 ticker（其他 ticker 的旧数据保留）
python3 -m insider fetch --limit 5 --no-plans # 调试：每 ticker 最多 5 个新申报，跳过 10b5-1 计划
python3 -m insider alerts --dry-run           # 只打印 issue body，不写文件、不改 state
python3 -m insider alerts                     # 写 issue_body.md + data/alerts_current.json（不改 state）
python3 -m insider alerts --write-state       # 同上，并把新增提醒记入 data/alert_state.json
python3 -m insider site                       # 生成 docs/index.html + docs/data/*.json
python3 -m insider digest --dry-run           # 预览盘前 Telegram 摘要（不发送、不写文件）
python3 -m insider changed data docs          # data/ docs/ 相对 HEAD 有实质变更则 exit 0

python3 -m unittest discover -s tests -v      # 单元测试（离线，不访问网络）

# 本地预览页面（必须走 HTTP，不能直接用 file:// 打开）
python3 -m http.server 8000 -d docs           # 然后打开 http://localhost:8000/#alerts
```

注意：本地运行 `alerts --write-state` 会生成 `data/alert_state.json`；如果把它提交了，Actions 的首次运行就不再是「首次运行」。若希望第一个 issue 正常出现，请勿提交本地 state。

所有请求遵守 SEC 公平访问：≤ 10 次/秒（约 0.12 秒间隔）、429/5xx 指数退避重试、磁盘缓存 `.edgar_cache/`，已处理过的 accession 不会重复下载（记录在 `data/processed.json`）。

### 数据口径与局限

- **金额** = 股数 × 申报价格（加权平均价的申报按申报价计算）；无价格的行（如 G 赠与、A 授予）金额为空。
- **10b5-1 标志**：读取 Form 4 XML 中的 `aff10b5One` 复选框（2023 年 4 月后的新格式），或脚注文本中出现「10b5-1」。脚注措辞不规范时可能漏判。
- **Form 144 ↔ Form 4 匹配**：同一 ticker + 同一申报人、Form 144 申报日之后出现的 code S Form 4、股数大致吻合 → `matched`。姓名写法差异、分多次卖出、由信托/关联方卖出等情况可能导致误判为「未匹配」。
- **交易日为近似值**：「N 个交易日仍无 Form 4」只跳过周末，**不考虑美国市场假日**，因此在假日前后最多提前约 1 天判定为过期。
- **外国私人发行人**（FPI，提交 20-F/40-F/6-K）：传统上其内部人无需提交 Form 4。程序按 EDGAR submissions 的申报类型自动识别：
  - 若窗口内**没有** Form 4/144（例如 GAU）→ 标记「不适用(外国私人发行人)」，不报错；
  - 若识别为 FPI **但其内部人仍提交了** Form 4/144（例如 **ARM、NBIS**）→ 正常解析和展示，并在汇总中附注「外国私人发行人（20-F/6-K），但内部人仍提交了 Form 4/144」。
  - 新上市、尚无内部人申报的公司标「未披露」。
- **`data/plans.json`（现行 10b5-1 计划）是启发式抽取**：从 10-Q/10-K 的 Item 408(a) 段落用正则/文本规则抽取人、日期、最多卖出股数、到期日，带 `confidence`（高/低）和来源链接。表格格式、措辞各公司差异很大，可能**漏抽、错抽或重复**；`max_shares` 是计划上限，**不是剩余可卖股数**；到期日未知的计划被视为「现行」。一切以来源原文为准。抽不到的标「未披露」，FPI 标「不适用(外国私人发行人)」。
- 仅为个人研究工具，**非投资建议**。EDGAR 本身可能有延迟或修正（4/A），以 SEC 原始文件为准。

### 数据体积与 `transactions.json` 的增长

- `data/` 中的文件按 **365 天滑动窗口**裁剪（过期记录、过期 accession 都会被删除），因此**文件本身大小大致稳定**：39 个 ticker 时 `data/transactions.json` 约 14 MB（约 1.3 万行），`docs/data/` 中的精简版约 2 MB（页面首屏只加载近 90 天，更早数据按需加载）。
- 但**仓库历史会持续增长**：每次有实质变化的刷新都会提交一次。文件是一行一条记录、稳定排序的，因此每次 diff 很小（通常几 KB 到几十 KB），按每天几次计算，一年大约几十到一两百 MB 的 `.git` 增长——对个人仓库可以接受。`.gitattributes` 已把 `data/` `docs/` 标为 generated，GitHub 的 diff 中会折叠。
- 若以后关注名单变大或仓库太大，可选方案：
  1. **裁剪历史**：定期把 `data/` 历史压缩（例如用一个孤立分支存数据，或 `git filter-repo` 清理旧版本后强推）；
  2. **Git LFS**：把 `data/transactions.json` 等大文件交给 LFS（注意 LFS 有存储/带宽额度）；
  3. **不提交原始数据**：只提交 `docs/data/` 精简版，用 Actions cache 或 artifact 保存 `data/`；
  4. 缩短窗口：`python -m insider fetch --days 180`（但「12 个月汇总」会相应变短）。

### 页面

五个 Tab：① 最新 Form 4 交易 ② Form 144 通知（未匹配橙色高亮）③ 按 ticker 12 个月汇总 ④ 现行 10b5-1 计划 ⑤ 当前提醒。数据表上方有一张默认收起的「小白速读：申报品种说明」，用大白话解释 Form 4、Form 144、10b5-1 和常见交易代码（桌面端收起时也能看到一句信号提示）。code P 买入绿色、大额卖出红色 + 🚩。支持 ticker / 交易代码 / 10b5-1 / 日期范围 / 最小金额过滤，点击表头排序，移动端可读。可用 URL hash 直接打开某个 Tab，例如 `…/#alerts`、`…/#plans`。

---

<a id="english"></a>

## English

> [!WARNING]
> **A public repo or public Pages site exposes your watchlist.** `config/watchlist.json`, `data/`, `docs/` and the auto-generated issues all reveal which tickers you follow.
> **Use a private repository.** Note that GitHub Pages for private repos requires **GitHub Pro / Team / Enterprise**. On a free account, simply **leave Pages off** and use Issues for alerts plus the repo itself (`data/*.json`, or preview the page locally — see below).

An auto-refreshing US-stock insider-trading tracker with alerts, run entirely on GitHub (Actions fetch on a schedule, Issues deliver alerts, Pages hosts the page).

- Data comes **only from SEC EDGAR**: Form 4 / 4A, Form 144, and Item 408(a) 10b5-1 plan disclosures in 10-Q/10-K.
- Python 3 standard library only — nothing to `pip install`. The front end is static HTML/CSS/JS with no CDN.
- UI is Simplified Chinese; every time is shown in **Singapore time, SGT (UTC+8)**.
- The watchlist holds tickers only — **no positions, cost basis, share counts or P&L are stored anywhere**. (The "交易后持股 / shares owned after" column is the insider's own holding from the public SEC filing, not yours.)

### Layout

| Path | Purpose |
|---|---|
| `config/watchlist.json` | Tickers to follow (tickers only) |
| `config/alerts.json` | Alert thresholds |
| `insider/` | Python package: `fetch`, `alerts`, `site`, `changed` |
| `data/` | Fetched JSON (committed) |
| `docs/` | Generated static site (deployed to Pages) |
| `.github/workflows/refresh.yml` | Scheduled refresh + alerts + Pages deploy |
| `.github/workflows/test.yml` | Unit tests on push / PR |
| `.edgar_cache/` | Local EDGAR cache (in `.gitignore`, never committed) |

### First publish checklist

The local repo is committed but **not pushed**. In order:

1. **Create a private repo and push** (requires an authenticated `gh`):
   ```bash
   gh repo create <name> --private --source . --push
   ```
   > The local branch is `master`. If you want `main` as default, run `git branch -M main` first.
2. **Set the `SEC_USER_AGENT` secret** (required; format `"Your Name your@email.com"` — SEC fair-access policy requires a contactable UA):
   ```bash
   gh secret set SEC_USER_AGENT --body "Your Name your@email.com"
   ```
   or Settings → Secrets and variables → Actions → New repository secret.
3. **Enable Pages** (optional; private repos need Pro/Team/Enterprise): Settings → Pages → Build and deployment → **Source: GitHub Actions**.
   If you skip this, the Pages deploy job fails (red), but fetching, alerts and the data commit still complete, and alerts just omit the site link. To drop Pages entirely, delete the `Upload Pages artifact` step and the `deploy` job in `refresh.yml`.
4. **Run the workflow once by hand**:
   ```bash
   gh workflow run refresh.yml
   gh run watch
   ```
   or Actions → refresh → Run workflow.
5. **Watch for notifications**: on the repo page, **Watch → Custom → Issues → Apply**, and make sure email/mobile notifications are enabled in your GitHub notification settings.
6. After the first run, verify: no errors in the Actions log; an issue labelled `insider-alert` exists (see "First run" below); the Pages URL loads; a `data: refresh … [skip ci]` commit was added.

### Automation (`refresh.yml`)

- **Schedule** (cron is UTC): weekdays every 2 h from 13:15 to 21:15 UTC (= 21:15–05:15 SGT), plus daily at 00:30 UTC (= 08:30 SGT), plus weekdays at 12:35 UTC (= 20:35 SGT) for the pre-market Telegram digest, plus manual `workflow_dispatch` (tick `send_digest` to also send the digest).
- **Steps**: checkout → unit tests → `fetch` → `alerts --write-state` → `site` → open/comment issue → (optional webhook) → (digest run only) Telegram digest → commit `data/` `docs/` if substantively changed (`[skip ci]`) → deploy Pages.
- `concurrency` prevents overlapping runs; permissions: `contents/issues/pages: write`, `id-token: write`.
- Timestamp-only changes are not committed (`python -m insider changed`); Pages is still deployed so the "last updated" time stays fresh.

### Alerts via Issues

- Each run writes `issue_body.md` only for **new** [高]/[中] (high/medium) alerts — a Chinese Markdown table: level, ticker, person/role, action, shares, amount, 10b5-1, date (SGT), link.
- If an open issue labelled `insider-alert` exists, a **comment** is appended; otherwise a new issue is opened. Close the issue to "reset"; the next alert opens a fresh one.
- Notified keys are stored in `data/alert_state.json` to avoid duplicates.

**First-run behavior**: `data/alert_state.json` is **not** committed in this repo. The first Actions run is therefore a "first run": only [高]/[中] alerts from the last `lookback_days_first_run` (default 3) days go into the **first issue** (instead of a year of history), then the state is committed; afterwards only new items are alerted (lookback `lookback_days`, default 10). To reset, delete `data/alert_state.json` and commit.

### Alert levels & thresholds (`config/alerts.json`)

| Level | Rule |
|---|---|
| **[高] high** | Open-market purchase (code P) ≥ `purchase_amount_high` ($100k); a single filing's large sale (> `large_sell_shares` 100,000 shares or > `large_sell_amount` $10M) that is **not** under a 10b5-1 plan; a large Form 144 still without a matching Form 4 after `form144_stale_trading_days` (5) trading days |
| **[中] medium** | Large 10b5-1 sale; any code P purchase; unmatched Form 144; new Form 144 |
| [低] low / none | Everything else |

Other keys: `lookback_days_first_run`, `lookback_days`, `current_days` (window of the page's "current alerts" tab), `max_issue_rows` (overflow points to the page), `form144_new_min_value`, `state_retention_days`.

### Optional webhook (off by default)

Add an `ALERT_WEBHOOK_URL` secret and the workflow will `POST` `{"text": "<issue body markdown>"}` (Slack incoming-webhook compatible) whenever there are new alerts. **Without the secret the step is skipped and nothing is sent.** Telegram, email, etc. need a different payload — edit the `Optional webhook` step in `refresh.yml` or put a relay in front.

### Pre-market Telegram digest (skipped automatically without secrets)

The `refresh` run at **20:35 SGT** on weekdays (cron `35 12 * * 1-5` UTC) fetches fresh data and then sends one Chinese summary — roughly 1–2 h before the US open (22:30 SGT winter / 21:30 SGT summer). Contents: new **[高]** alerts (cap 10) and **[中]** alerts (cap 5, Form 144 items excluded here); this window's open-market Form 4 trades merged per filing (buy/sell counts and totals, the 10b5-1 share of sales, top 5 buys / top 5 sells not already listed above); new Form 144 notices (cap 5, matched-to-Form-4 and 10b5-1 flags); the 14-day [高]/[中] counts; links to the site (`#alerts`) and Issue #1. Every item links to its EDGAR page. An empty window sends a one-line "no new filings" note.

- **Window**: from the last digest that was actually delivered (`data/digest_state.json`) to the moment of the fetch, so Monday covers the weekend. Items already reported are never repeated; the very first digest looks back 24 h (72 h on a Monday).
- **Format**: Telegram HTML, link previews off, split into several messages above 3900 characters.
- **Never breaks the refresh**: without `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` it logs one line and skips; if Telegram fails the step goes red but the data commit and Pages deploy still run and the state does not advance, so the next digest fills the gap. Secret values are never printed.
- **Only sends** on its own cron, or on a manual run with `send_digest` ticked (this really sends).

**Adding the secrets (once; secrets cannot be shared across repos)**: get the bot token and chat id (same bot as My AI Digest is fine, or create one with @BotFather, message it once, and read `chat.id` from `https://api.telegram.org/bot<TOKEN>/getUpdates`); then in the repo go to **Settings → Secrets and variables → Actions → New repository secret** and create `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` — or `gh secret set TELEGRAM_BOT_TOKEN -R Becks-w/insider-tracker` and paste the value at the prompt. To test: Actions → refresh → Run workflow → tick `send_digest` (sends for real and advances `digest_state.json`).

Preview locally (sends nothing, writes nothing): `python3 -m insider digest --dry-run` (or `--since-hours 72` to ignore the state).

### Editing the watchlist

Edit the `tickers` array in `config/watchlist.json` (tickers only), commit and push. New tickers get a full 365-day backfill on the next run; removed tickers drop out on the next full run.

### Running locally

```bash
export SEC_USER_AGENT="Your Name your@email.com"   # required; exits with an error if unset

python3 -m insider fetch                      # whole watchlist, 365-day lookback, incremental
python3 -m insider fetch --tickers NVDA,ANET  # subset (other tickers' data kept)
python3 -m insider fetch --limit 5 --no-plans # debug: ≤5 new filings per ticker, skip plans
python3 -m insider alerts --dry-run           # print issue body only; writes nothing
python3 -m insider alerts                     # write issue_body.md + data/alerts_current.json (state untouched)
python3 -m insider alerts --write-state       # same, and record new keys in data/alert_state.json
python3 -m insider site                       # build docs/index.html + docs/data/*.json
python3 -m insider digest --dry-run           # preview the Telegram digest (sends nothing, writes nothing)
python3 -m insider changed data docs          # exit 0 if data/ docs/ changed beyond timestamps

python3 -m unittest discover -s tests -v      # offline unit tests

# Preview (must be served over HTTP, not file://)
python3 -m http.server 8000 -d docs           # then open http://localhost:8000/#alerts
```

Running `alerts --write-state` locally creates `data/alert_state.json`; if you commit it, the first Actions run is no longer a "first run". Don't commit local state if you want the first issue to appear.

SEC fair access is respected: ≤ 10 req/s (~0.12 s spacing), exponential backoff on 429/5xx, on-disk cache in `.edgar_cache/`, and already-processed accessions are never re-downloaded (tracked in `data/processed.json`).

### Methodology & limitations

- **Amount** = shares × reported price; rows without a price (G gifts, A awards) have no amount.
- **10b5-1 flag**: the Form 4 XML `aff10b5One` checkbox (post-April-2023 format) or "10b5-1" in footnote text. Unusual footnote wording can be missed.
- **Form 144 ↔ Form 4 matching**: same ticker + same filer, a code-S Form 4 filed after the Form 144, roughly matching share count → `matched`. Name variants, split sales or sales via trusts/affiliates can show as "unmatched".
- **Trading days are approximated**: "N trading days without a Form 4" skips weekends only — **US market holidays are not modelled**, so around holidays a notice can be flagged stale up to ~1 day early.
- **Foreign private issuers** (FPIs, filing 20-F/40-F/6-K) historically have no Form 4 obligation. Detection is automatic from EDGAR submission form types:
  - no Form 4/144 in the window (e.g. GAU) → status "不适用(外国私人发行人)" (not applicable — FPI), not an error;
  - FPI **whose insiders do file** Form 4/144 (e.g. **ARM, NBIS**) → parsed and shown normally, with a note "FPI (20-F/6-K), but insiders still file Form 4/144";
  - newly listed companies with no insider filings yet → "未披露" (not disclosed).
- **`data/plans.json` (active 10b5-1 plans) is heuristic**: regex/text rules over 10-Q/10-K Item 408(a) sections extract person, dates, max shares and expiry, with a `confidence` (高 high / 低 low) and source link. Formats vary widely across issuers, so plans may be **missed, mis-parsed or duplicated**; `max_shares` is the plan cap, **not shares remaining**; plans with unknown expiry are treated as active. Always check the source filing. Not found → "未披露"; FPIs → "不适用(外国私人发行人)".
- Personal research tool only — **not investment advice**. EDGAR can lag or be amended (4/A); the SEC filing is authoritative.

### Data size & `transactions.json` growth

- Files in `data/` are trimmed to a **rolling 365-day window** (old rows and old accessions are pruned), so **file sizes are roughly stable**: with 39 tickers `data/transactions.json` is ~14 MB (~13k lines); the slimmed copies in `docs/data/` are ~2 MB (the page loads the last 90 days first, older rows on demand).
- **Git history does grow**: every substantive refresh adds a commit. Files are one-record-per-line with stable sort, so each diff is small (KBs to tens of KBs); at a few commits per day that's roughly tens to ~100–200 MB of `.git` growth per year — fine for a personal repo. `.gitattributes` marks `data/` and `docs/` as generated so GitHub collapses their diffs.
- If the watchlist or repo grows too large, options:
  1. **Trim history** periodically (e.g. keep data on an orphan branch, or `git filter-repo` old versions and force-push);
  2. **Git LFS** for `data/transactions.json` and other large files (mind LFS storage/bandwidth quotas);
  3. **Stop committing raw data**: commit only the slim `docs/data/`, keep `data/` in Actions cache/artifacts;
  4. Shorter window: `python -m insider fetch --days 180` (the "12-month" summary shrinks accordingly).

### The page

Five tabs: ① latest Form 4 transactions ② Form 144 notices (unmatched in orange) ③ per-ticker 12-month summary ④ active 10b5-1 plans ⑤ current alerts. Above the tables, a collapsed-by-default「小白速读」card explains Form 4, Form 144, Rule 10b5-1, and the common Form 4 codes in plain Chinese (on desktop the one-line signal hint stays visible while collapsed). Code P purchases are green, large sales red with 🚩. Filters for ticker / transaction code / 10b5-1 / date range / minimum amount, click-to-sort headers, mobile friendly. Deep-link a tab via the URL hash, e.g. `…/#alerts`, `…/#plans`.
