"""Pre-market Telegram digest (python -m insider digest).

Builds one short Chinese message (Telegram HTML) from data/*.json and sends it with the
Bot API. Runs from refresh.yml once per weekday (cron 12:35 UTC = 20:35 SGT) right after
the fetch, or on workflow_dispatch with send_digest=true.

Window: from the last digest actually sent (data/digest_state.json: last_sent_utc) to the
time of the data fetch (data/meta.json generated_utc). So Monday's digest covers the weekend.
Items already reported (state "reported" keys) are never repeated, which also makes filings
that EDGAR exposed late (accepted before the window start) show up in the next digest.

Credentials: env TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID. If either is missing the send is
skipped with a log line (exit 0). Secret values are never printed. State is only written
after every message part was delivered; --dry-run prints the message and writes nothing.

Only public EDGAR data is used; no holdings / cost / P&L exist in this repo.
"""
import datetime as dt
import html
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

from . import alerts as A
from .fetch import load_json, write_json
from .timeutil import SGT, UTC, iso_utc, now_utc, parse_edgar_acceptance

STATE_VERSION = 1
MAX_LEN = 3900
SITE_URL = "https://becks-w.github.io/insider-tracker/"
ISSUE_URL = "https://github.com/Becks-w/insider-tracker/issues/1"
GRACE_DAYS = 2            # re-check this far before the window start for late-exposed filings
RETENTION_DAYS = 60
CAPS = {"high": 10, "mid": 5, "buys": 5, "sells": 5, "f144": 5}
F144_RULES = ("F144_NEW", "F144_STALE")


# ------------------------------------------------------------------ state
def load_state(path):
    st = load_json(path, None)
    if not isinstance(st, dict) or not isinstance(st.get("reported"), dict):
        return {"version": STATE_VERSION, "last_sent_utc": "", "window_end_utc": "", "reported": {}}
    return st


def new_state(state, keys, sent_at, window_end):
    cutoff = (sent_at.date() - dt.timedelta(days=RETENTION_DAYS)).isoformat()
    rep = {k: v for k, v in state.get("reported", {}).items() if v >= cutoff}
    for k in keys:
        rep.setdefault(k, sent_at.date().isoformat())
    return {"version": STATE_VERSION, "last_sent_utc": iso_utc(sent_at), "window_end_utc": iso_utc(window_end),
            "reported": dict(sorted(rep.items()))}


# ------------------------------------------------------------------ formatting
def esc(s):
    return html.escape(str(s if s is not None else ""), quote=False)


def link(text, url):
    if not url:
        return esc(text)
    return '<a href="%s">%s</a>' % (html.escape(url, quote=True), esc(text))


def money(x):
    return "—" if not x else "${:,.0f}".format(x)


def short(s, n):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


_TITLES = (("chief executive officer", "CEO"), ("chief financial officer", "CFO"), ("chief operating officer", "COO"),
           ("chief revenue officer", "CRO"), ("chief legal officer", "CLO"), ("chief accounting officer", "CAO"),
           ("chief technology officer", "CTO"), ("general counsel", "GC"), ("president", "Pres"))


def role_short(role, n=30):
    """'董事/高管(Chief Executive Officer)/10%股东' -> '董事/高管(CEO)/10%股东'; long titles are cut."""
    r = " ".join(str(role or "").split())
    for long_, abbr in _TITLES:
        i = r.lower().find(long_)
        while i >= 0:
            r = r[:i] + abbr + r[i + len(long_):]
            i = r.lower().find(long_)
    return short(r, n)


def md(d):
    """'2026-12-07' -> '12-07'"""
    return (d or "")[5:10]


def plan_tag(is_plan, stc=False):
    if stc:
        return "sell-to-cover"
    return "10b5-1" if is_plan else "非 10b5-1"


def sgt_str(t):
    return t.astimezone(SGT).strftime("%m-%d %H:%M")


# ------------------------------------------------------------------ collection
def _ts(iso):
    return parse_edgar_acceptance(iso)


def in_window(ts, since, end, cutoff, key, reported):
    return ts is not None and ts > cutoff and ts <= end and key not in reported


def merged_trades(transactions):
    """Form 4 P/S rows merged per (filing, insider, code, 10b5-1 flag) — same unit as the alerts."""
    rows = [r for r in A.drop_restated_amendments(transactions)
            if not r.get("derivative") and r.get("code") in ("P", "S")]
    groups = {}
    for r in rows:
        k = (r["accession"], A._norm(r.get("insider")), r["code"], bool(r.get("is_10b5_1")))
        groups.setdefault(k, []).append(r)
    out = []
    for (acc, who, code, plan), g in groups.items():
        r0 = g[0]
        shares = sum(A._num(r.get("shares")) for r in g)
        amount = sum(A._num(r.get("amount")) for r in g)
        dates = sorted({r.get("trade_date") or "" for r in g} - {""})
        out.append({
            "key": "TX|%s|%s|%s|%d" % (acc, who, code, plan), "accession": acc, "ticker": r0.get("ticker"),
            "insider": r0.get("insider"), "role": r0.get("role_label") or "", "code": code, "plan": plan,
            "stc": all(r.get("sell_to_cover") for r in g), "shares": shares, "amount": amount,
            "price_avg": amount / shares if shares and amount else None,
            "trade_date": dates[0] if dates else "", "trade_date_end": dates[-1] if len(dates) > 1 else "",
            "accepted_utc": r0.get("accepted_utc") or "", "url": r0.get("url"),
        })
    return out


def collect(tx_doc, f144_doc, cfg, state, since, end, has_prior, now):
    """Everything that belongs in this digest. Pure function of its inputs (unit-tested)."""
    reported = state.get("reported", {})
    cutoff = since - dt.timedelta(days=GRACE_DAYS) if has_prior else since
    transactions = tx_doc.get("transactions", []) if tx_doc else []
    f144s = f144_doc.get("form144", []) if f144_doc else []

    res = A.evaluate(transactions, f144s, {"notified": {}}, cfg, end)
    allal = A.suppress_superseded(res["all"])
    fresh = [a for a in allal if in_window(A.event_ts(a), since, end, cutoff, a["key"], reported)]
    high = [a for a in fresh if a["level"] == A.HIGH]
    mid = [a for a in fresh if a["level"] == A.MID and a["rule"] not in F144_RULES]
    shown_acc = {a["accession"] for a in high + mid}

    trades = [t for t in merged_trades(transactions)
              if in_window(_ts(t["accepted_utc"]), since, end, cutoff, t["key"], reported)]
    buys = sorted([t for t in trades if t["code"] == "P"], key=lambda t: -t["amount"])
    sells = sorted([t for t in trades if t["code"] == "S"], key=lambda t: -t["amount"])

    f144 = [f for f in f144s
            if in_window(_ts(f.get("accepted_utc")), since, end, cutoff, "F144|%s" % f["accession"], reported)]
    f144_rest = sorted([f for f in f144 if f["accession"] not in shown_acc],
                       key=lambda f: -A._num(f.get("value")))

    cur = A.suppress_superseded([a for a in res["all"] if A.event_ts(a) >= end - dt.timedelta(days=cfg["current_days"])])
    keys = ({a["key"] for a in fresh} | {t["key"] for t in trades}
            | {"F144|%s" % f["accession"] for f in f144})
    return {"high": high, "mid": mid, "shown_acc": shown_acc, "buys": buys, "sells": sells,
            "f144": f144, "f144_rest": f144_rest, "since": since, "end": end, "keys": keys,
            "cur_high": sum(1 for a in cur if a["level"] == A.HIGH),
            "cur_mid": sum(1 for a in cur if a["level"] == A.MID),
            "current_days": cfg["current_days"], "now": now,
            "empty": not (fresh or trades or f144)}


# ------------------------------------------------------------------ rendering
def _who(a):
    return "%s %s" % (a.get("ticker"), short(a.get("insider"), 34))


def alert_item(a):
    if a["source"] == "form144":
        head = link(_who(a) + " " + a["action"], a.get("url"))
        bits = [role_short(a.get("role")), money(a.get("amount")), "{:,.0f} 股".format(a.get("shares") or 0),
                plan_tag(a.get("is_10b5_1")), "已匹配 Form 4" if a.get("matched") else "未匹配 Form 4"]
        if a["rule"] == "F144_STALE":
            bits.append(a["reason"])
        return "• %s\n   %s" % (head, esc(" · ".join(bits)))
    head = link(_who(a) + " " + a["action"], a.get("url"))
    bits = [role_short(a.get("role")), money(a.get("amount")), "{:,.0f} 股".format(a.get("shares") or 0)]
    if a.get("price_avg"):
        bits.append("均价 $%.2f" % a["price_avg"])
    bits.append(plan_tag(a.get("is_10b5_1"), a.get("sell_to_cover")))
    if a.get("trade_date"):
        bits.append("交易日 " + md(a["trade_date"]) + ("–" + md(a["trade_date_end"]) if a.get("trade_date_end") else ""))
    return "• %s\n   %s" % (head, esc(" · ".join(bits)))


def trade_item(t):
    verb = "买入" if t["code"] == "P" else "卖出"
    head = link("%s %s %s" % (t["ticker"], short(t["insider"], 34), verb), t.get("url"))
    bits = [role_short(t["role"]), money(t["amount"]), "{:,.0f} 股".format(t["shares"])]
    if t["price_avg"]:
        bits.append("均价 $%.2f" % t["price_avg"])
    bits.append(plan_tag(t["plan"], t["stc"]))
    if t["trade_date"]:
        bits.append("交易日 " + md(t["trade_date"]) + ("–" + md(t["trade_date_end"]) if t["trade_date_end"] else ""))
    return "• %s\n   %s" % (head, esc(" · ".join(bits)))


def f144_item(f):
    head = link("%s %s 拟卖出" % (f.get("ticker"), short(f.get("insider"), 34)), f.get("url"))
    bits = [short(A.rel_zh(f.get("relationship")), 30), money(f.get("value")), "{:,.0f} 股".format(A._num(f.get("shares"))), plan_tag(f.get("is_10b5_1")),
            "已匹配 Form 4" if f.get("matched") else "未匹配 Form 4"]
    if f.get("approx_sale_date"):
        bits.append("约 " + md(f["approx_sale_date"]))
    return "• %s\n   %s" % (head, esc(" · ".join(bits)))


def _section(lines, title, items, cap, render, extra=""):
    if not items:
        return
    lines.append("<b>%s（%d）</b>%s" % (title, len(items), extra))
    for x in items[:cap]:
        lines.append(render(x))
    if len(items) > cap:
        lines.append("   …另有 %d 条，见网站" % (len(items) - cap))
    lines.append("")


def build_message(d, today_sgt):
    L = ["<b>内部人交易盘前摘要 · %s</b>" % today_sgt,
         "统计窗口：%s → %s SGT" % (sgt_str(d["since"]), sgt_str(d["end"])), ""]
    if d["empty"]:
        L += ["本期无新增内部人申报。", ""]
    else:
        _section(L, "[高] 新增提醒", d["high"], CAPS["high"], alert_item)
        _section(L, "[中] 新增提醒", d["mid"], CAPS["mid"], alert_item)

        buys, sells = d["buys"], d["sells"]
        if buys or sells:
            sell_amt = sum(t["amount"] for t in sells)
            plan_amt = sum(t["amount"] for t in sells if t["plan"])
            L.append("<b>本期公开市场交易（Form 4，按申报合并）</b>")
            L.append("买入 %d 笔 %s ｜ 卖出 %d 笔 %s（其中 10b5-1 %s）" % (
                len(buys), money(sum(t["amount"] for t in buys)), len(sells), money(sell_amt), money(plan_amt)))
            rb = [t for t in buys if t["accession"] not in d["shown_acc"]]
            rs = [t for t in sells if t["accession"] not in d["shown_acc"]]
            if rb:
                L.append("买入前 %d（已在上方的不重复）：" % min(len(rb), CAPS["buys"]))
                L += [trade_item(t) for t in rb[:CAPS["buys"]]]
                if len(rb) > CAPS["buys"]:
                    L.append("   …另有 %d 笔，见网站" % (len(rb) - CAPS["buys"]))
            if rs:
                L.append("卖出前 %d（已在上方的不重复）：" % min(len(rs), CAPS["sells"]))
                L += [trade_item(t) for t in rs[:CAPS["sells"]]]
                if len(rs) > CAPS["sells"]:
                    L.append("   …另有 %d 笔，见网站" % (len(rs) - CAPS["sells"]))
            L.append("")

        _section(L, "新 Form 144 拟卖出", d["f144_rest"], CAPS["f144"], f144_item,
                 "" if len(d["f144_rest"]) == len(d["f144"]) else "，另有 %d 条已列在上方" % (len(d["f144"]) - len(d["f144_rest"])))

    L.append("近 %d 天提醒：[高] %d · [中] %d" % (d["current_days"], d["cur_high"], d["cur_mid"]))
    L.append('<a href="%s#alerts">网页（当前提醒）</a> ｜ <a href="%s">提醒 Issue #1</a>' % (SITE_URL, ISSUE_URL))
    return "\n".join(L)


def split_message(text, limit=MAX_LEN):
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:            # never happens with our items; keep the guard anyway
            if cur:
                parts.append(cur.rstrip("\n")); cur = ""
            parts.append(line[:limit]); line = line[limit:]
        if len(cur) + len(line) + 1 > limit and cur:
            parts.append(cur.rstrip("\n")); cur = ""
        cur += line + "\n"
    if cur.strip():
        parts.append(cur.rstrip("\n"))
    return parts


# ------------------------------------------------------------------ sending
def send_part(token, chat, text, timeout=20):
    data = urllib.parse.urlencode({"chat_id": chat, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    req = urllib.request.Request("https://api.telegram.org/bot%s/sendMessage" % token, data=data)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r).get("ok") is True


def send_all(token, chat, parts, sender=None, log=print):
    sender = sender or send_part      # resolved at call time (tests patch send_part)
    for i, p in enumerate(parts, 1):
        try:
            ok = sender(token, chat, p)
        except urllib.error.HTTPError as ex:     # str(ex) has no URL; body is Telegram's error JSON
            body = ex.read()[:200].decode("utf-8", "replace") if hasattr(ex, "read") else ""
            log("Telegram 发送失败（第 %d/%d 段）：HTTP %s %s" % (i, len(parts), ex.code, body))
            return False
        except Exception as ex:                   # never format the request (it contains the token)
            log("Telegram 发送失败（第 %d/%d 段）：%s" % (i, len(parts), type(ex).__name__))
            return False
        if not ok:
            log("Telegram 发送失败（第 %d/%d 段）：接口返回 ok=false" % (i, len(parts)))
            return False
    return True


# ------------------------------------------------------------------ CLI
def window_bounds(state, end, since_hours=None):
    """(since, has_prior). Without prior digest: 24 h back (72 h on a Monday SGT, to span the weekend)."""
    if since_hours:
        return end - dt.timedelta(hours=since_hours), False
    last = _ts(state.get("last_sent_utc"))
    if last:
        # window end of the previous digest = where the data was cut; fall back to its send time
        prev_end = _ts(state.get("window_end_utc")) or last
        return prev_end, True
    hours = 72 if end.astimezone(SGT).weekday() == 0 else 24
    return end - dt.timedelta(hours=hours), False


def run(args):
    def log(*a):
        print(*a, file=sys.stderr)

    now = now_utc()
    tx_doc = load_json(os.path.join(args.data_dir, "transactions.json"), None)
    f144_doc = load_json(os.path.join(args.data_dir, "form144.json"), None)
    if tx_doc is None or f144_doc is None:
        log("%s/transactions.json 或 form144.json 不存在：请先运行 python -m insider fetch" % args.data_dir)
        return 1
    meta = load_json(os.path.join(args.data_dir, "meta.json"), {}) or {}
    end = _ts(meta.get("generated_utc")) or now
    cfg = A.load_config(args.config)
    state_path = os.path.join(args.data_dir, "digest_state.json")
    state = load_state(state_path)
    since, has_prior = window_bounds(state, end, args.since_hours)
    d = collect(tx_doc, f144_doc, cfg, state, since, end, has_prior, now)
    text = build_message(d, end.astimezone(SGT).strftime("%Y-%m-%d"))
    parts = split_message(text)
    log("摘要：窗口 %s → %s；[高] %d / [中] %d / 买入 %d / 卖出 %d / Form 144 %d；%d 字符，%d 段" % (
        sgt_str(since), sgt_str(end), len(d["high"]), len(d["mid"]), len(d["buys"]), len(d["sells"]),
        len(d["f144"]), len(text), len(parts)))

    if args.dry_run:
        for i, p in enumerate(parts, 1):
            if len(parts) > 1:
                print("----- 第 %d/%d 段（%d 字符）-----" % (i, len(parts), len(p)))
            print(p)
        return 0

    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        log("digest: 未设置 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID，跳过发送（不影响刷新；状态未更新）")
        return 0
    if not send_all(token, chat, parts, log=log):
        return 1
    write_json(state_path, new_state(state, d["keys"], now, end))
    log("digest: 已发送 %d 段，state → %s" % (len(parts), state_path))
    return 0
