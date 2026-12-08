"""Command line entry: python -m insider <command> ..."""
import argparse
import sys


def _not_yet(name):
    def run(_args):
        print("'%s' 尚未实现 (not implemented yet)" % name, file=sys.stderr)
        return 2
    return run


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

    for name in ("alerts",):
        p = sub.add_parser(name, help="（后续步骤实现）")
        p.add_argument("rest", nargs=argparse.REMAINDER)
        p.set_defaults(func=_not_yet(name))

    args = ap.parse_args(argv)
    if args.cmd == "fetch":
        from . import fetch
        return fetch.run(args)
    if args.cmd == "site":
        from . import site
        return site.run(args)
    return args.func(args)
