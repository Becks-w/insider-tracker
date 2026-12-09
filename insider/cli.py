"""Command line entry: python -m insider <command> ..."""
import argparse


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m insider", description="SEC EDGAR 内部人买卖跟踪器")
    sub = ap.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="抓取 Form 4/4A 与 Form 144，写 data/*.json")
    f.add_argument("--tickers", default="", help="逗号分隔；默认读 config/watchlist.json")
    f.add_argument("--days", type=int, default=365, help="回看天数（默认 365）")
    f.add_argument("--limit", type=int, default=0, help="每个 ticker 最多处理的新申报数（调试用，0=不限）")
    f.add_argument("--no-plans", action="store_true", help="跳过 10-Q/10-K Item 408(a) 计划抽取")
    f.add_argument("--data-dir", default="data")
    f.add_argument("--cache-dir", default=".edgar_cache")
    f.add_argument("-q", "--quiet", action="store_true")

    s = sub.add_parser("site", help="生成静态页面 docs/index.html + docs/data/*.json")
    s.add_argument("--data-dir", default="data")
    s.add_argument("--out-dir", default="docs")
    s.add_argument("--recent-days", type=int, default=90, help="首屏交易表默认窗口（天），更早数据按需加载")
    s.add_argument("--config", default="config/alerts.json", help="阈值配置（可选）")
    s.add_argument("-q", "--quiet", action="store_true")

    a = sub.add_parser("alerts", help="提醒分级，生成 issue_body.md + data/alerts_current.json")
    mode = a.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只打印 issue body，不写任何文件、不改 state")
    mode.add_argument("--write-state", action="store_true", help="把本次新增提醒记入 data/alert_state.json")
    a.add_argument("--data-dir", default="data")
    a.add_argument("--config", default="config/alerts.json")
    a.add_argument("--out", default="issue_body.md", help="issue 正文输出路径（无新增提醒时删除）")
    a.add_argument("--site-url", default="", help="站点 URL（用于溢出提示中的链接，可选）")
    a.add_argument("-q", "--quiet", action="store_true")

    g = sub.add_parser("digest", help="盘前 Telegram 摘要（需 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID；缺失则跳过）")
    g.add_argument("--dry-run", action="store_true", help="只打印消息，不发送、不写 state")
    g.add_argument("--since-hours", type=int, default=0, help="忽略 state，统计最近 N 小时（测试用）")
    g.add_argument("--data-dir", default="data")
    g.add_argument("--config", default="config/alerts.json")

    c = sub.add_parser("changed", help="data/ docs/ 相对 HEAD 是否有实质变更（忽略时间戳）；有=exit 0")
    c.add_argument("paths", nargs="*")
    c.add_argument("-q", "--quiet", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd == "fetch":
        from . import fetch
        return fetch.run(args)
    if args.cmd == "site":
        from . import site
        return site.run(args)
    if args.cmd == "alerts":
        from . import alerts
        return alerts.run(args)
    if args.cmd == "digest":
        from . import digest
        return digest.run(args)
    if args.cmd == "changed":
        from . import changes
        return changes.run(args)
    return 2
