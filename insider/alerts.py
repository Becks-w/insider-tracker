"""Alert grading + new-item detection (SPEC §2).

CLI: python -m insider alerts [--dry-run | --write-state]

  (no flag)      write data/alerts_current.json + issue_body.md, leave state untouched
  --dry-run      print the issue body to stdout, write nothing
  --write-state  like (no flag), and record the new keys in data/alert_state.json

Levels (thresholds in config/alerts.json):
  [高]  code P purchase, filing total >= purchase_amount_high
        code S sale not under a 10b5-1 plan, filing total > large_sell_shares shares
            or > large_sell_amount dollars (sell-to-cover sales are [中] instead)
        large Form 144 still without a matching Form 4 after form144_stale_trading_days
  [中]  any other code P; large 10b5-1 sale; large sell-to-cover sale;
        new Form 144 (matched or not — the reason text says which)

Grouping: Form 4 rows are aggregated per (accession, insider, code, plan flag), i.e. one
alert per filing per kind ("单笔申报" = one filing; a CEO selling through five trusts in
one Form 4 is one alert). Derivative rows are ignored. A 4/A row that restates a line
already reported on an original Form 4 is dropped.

New-item detection: every alert has a stable key. An alert is "new" when its key is not in
data/alert_state.json AND its event time (EDGAR acceptance; for stale-144 escalations the
day the notice became stale) is within the lookback window — lookback_days_first_run
(default 3) when the state is empty, lookback_days otherwise. This keeps the first run and
runs after an outage from flooding the issue with a year of history. The issue table is
capped at max_issue_rows; the rest is summarised in an overflow note (all of them are
still recorded in the state and listed on the site).
"""
import datetime as dt
import json
import os
import re
import sys

from .fetch import load_json, write_json
from .timeutil import SGT, UTC, fmt_sgt, iso_utc, now_utc, parse_edgar_acceptance

DEFAULT_CONFIG = {
    "thresholds": {
        "large_sell_shares": 100000,
        "large_sell_amount": 10000000,
        "purchase_amount_high": 100000,
        "form144_stale_trading_days": 5,
    },
    "lookback_days_first_run": 3,
    "lookback_days": 10,
    "current_days": 14,
    "max_issue_rows": 40,
    "form144_new_min_value": 0,
    "state_retention_days": 400,
}

HIGH, MID = "高", "中"
LEVEL_RANK = {HIGH: 2, MID: 1}
STATE_VERSION = 1

REL_ZH = {"director": "董事", "officer": "高管", "10% owner": "10%股东", "10 percent owner": "10%股东",
          "affiliate": "关联人", "other": "其他"}


# ------------------------------------------------------------------ config / state
def load_config(path):
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    user = load_json(path, {}) if path else {}
    if not isinstance(user, dict):
        return cfg
    for k, v in user.items():
        if k == "thresholds" and isinstance(v, dict):
            for tk, tv in v.items():
                if isinstance(tv, (int, float)) and not isinstance(tv, bool):
                    cfg["thresholds"][tk] = tv
        elif k in cfg and isinstance(v, (int, float)) and not isinstance(v, bool):
            cfg[k] = v
    return cfg


def load_state(path):
    st = load_json(path, None)
    if not isinstance(st, dict) or not isinstance(st.get("notified"), dict):
        return {"version": STATE_VERSION, "notified": {}}
    return st


def updated_state(state, new_alerts, now, retention_days):
    cutoff = (now.date() - dt.timedelta(days=retention_days)).isoformat()
    notified = {k: v for k, v in state.get("notified", {}).items() if v >= cutoff}
    for a in new_alerts:
        notified.setdefault(a["key"], now.date().isoformat())
    return {"version": STATE_VERSION, "updated_utc": iso_utc(now),
            "notified": dict(sorted(notified.items()))}


# ------------------------------------------------------------------ helpers
def _num(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else 0


def _event_ts(rec):
    t = parse_edgar_acceptance(rec.get("accepted_utc"))
    if t:
        return t
    d = rec.get("filed") or ""
    try:
        return dt.datetime.fromisoformat(d[:10]).replace(tzinfo=UTC)
    except ValueError:
        return None


def add_trading_days(d, n):
    """Weekdays only (US market holidays are not modelled — at most a day early)."""
    while n > 0:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def _norm(s):
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _large(shares, amount, th):
    return shares > th["large_sell_shares"] or amount > th["large_sell_amount"]


def rel_zh(rel):
    parts = [p.strip() for p in re.split(r"[,;/]", rel or "") if p.strip()]
    return "/".join(REL_ZH.get(p.lower(), p) for p in parts)


def drop_restated_amendments(rows):
    """4/A lines identical to an original Form 4 line (same person/date/code/shares/price)."""
    def k(r):
        return (_norm(r.get("insider")), r.get("trade_date"), r.get("code"), r.get("shares"),
                r.get("price"), bool(r.get("derivative")))
    orig = {k(r) for r in rows if r.get("form") == "4"}
    return [r for r in rows if r.get("form") == "4" or k(r) not in orig]


# ------------------------------------------------------------------ grading
def _form4_alert(level, rule, reason, rows, th):
    r0 = rows[0]
    shares = round(sum(_num(r.get("shares")) for r in rows), 4)
    amount = round(sum(_num(r.get("amount")) for r in rows), 2)
    dates = sorted({r.get("trade_date") or "" for r in rows} - {""})
    code = r0.get("code")
    plan = bool(r0.get("is_10b5_1"))
    action = {"P": "公开市场买入", "S": "公开市场卖出"}.get(code, code)
    if r0.get("form") != "4":
        action += "（%s 修正申报）" % r0.get("form")
    return {
        "key": "%s|%s|%s" % (rule, r0["accession"], _norm(r0.get("insider"))),
        "level": level, "rule": rule, "reason": reason,
        "source": "form4", "form": r0.get("form"), "accession": r0["accession"],
        "ticker": r0.get("ticker"), "insider": r0.get("insider"), "role": r0.get("role_label") or "",
        "code": code, "action": action, "shares": shares, "amount": amount or None,
        "price_avg": round(amount / shares, 4) if shares and amount else None,
        "is_10b5_1": plan, "plan_adopted": r0.get("plan_adopted") or "",
        "sell_to_cover": all(r.get("sell_to_cover") for r in rows),
        "trade_date": dates[0] if dates else "", "trade_date_end": dates[-1] if len(dates) > 1 else "",
        "filed": r0.get("filed"), "accepted_utc": r0.get("accepted_utc") or "",
        "rows": len(rows), "url": r0.get("url"),
    }


def grade_form4(transactions, th):
    rows = [r for r in drop_restated_amendments(transactions)
            if not r.get("derivative") and r.get("code") in ("P", "S")]
    groups = {}
    for r in rows:
        k = (r["accession"], _norm(r.get("insider")), r["code"], bool(r.get("is_10b5_1")))
        groups.setdefault(k, []).append(r)
    out = []
    for (_acc, _who, code, plan), g in groups.items():
        shares = sum(_num(r.get("shares")) for r in g)
        amount = sum(_num(r.get("amount")) for r in g)
        if code == "P":
            if amount >= th["purchase_amount_high"]:
                out.append(_form4_alert(HIGH, "P_HIGH", "公开市场买入 ≥ $%s" % _fmt_int(th["purchase_amount_high"]), g, th))
            else:
                out.append(_form4_alert(MID, "P", "公开市场买入", g, th))
            continue
        if not _large(shares, amount, th):
            continue
        if plan:
            out.append(_form4_alert(MID, "S_PLAN_LARGE", "大额卖出（10b5-1 计划内）", g, th))
        elif all(r.get("sell_to_cover") for r in g):
            out.append(_form4_alert(MID, "S_STC_LARGE", "大额卖出（sell-to-cover 缴税卖出，非 10b5-1）", g, th))
        else:
            out.append(_form4_alert(HIGH, "S_NONPLAN_LARGE", "大额卖出，非 10b5-1 计划", g, th))
    return out


def _f144_alert(level, rule, reason, f, event_ts):
    return {
        "key": "%s|%s" % (rule, f["accession"]),
        "level": level, "rule": rule, "reason": reason,
        "source": "form144", "form": f.get("form") or "144", "accession": f["accession"],
        "ticker": f.get("ticker"), "insider": f.get("insider"), "role": rel_zh(f.get("relationship")),
        "code": "", "action": "Form 144 拟卖出" + ("（约 %s）" % f["approx_sale_date"] if f.get("approx_sale_date") else ""),
        "shares": f.get("shares"), "amount": f.get("value"),
        "is_10b5_1": bool(f.get("is_10b5_1")), "matched": bool(f.get("matched")),
        "match_ratio": f.get("match_ratio"),
        "trade_date": "", "trade_date_end": "",
        "filed": f.get("filed"), "accepted_utc": f.get("accepted_utc") or "",
        "event_utc": iso_utc(event_ts) if event_ts else "",
        "url": f.get("url"),
    }


def grade_form144(f144s, th, cfg, today):
    n = int(th["form144_stale_trading_days"])
    out = []
    for f in f144s:
        shares, value = _num(f.get("shares")), _num(f.get("value"))
        ts = _event_ts(f)
        matched = bool(f.get("matched"))
        if value >= cfg["form144_new_min_value"]:
            reason = "新 Form 144；" + ("已有对应 Form 4 卖出" if matched else "尚无对应 Form 4（未匹配）")
            out.append(_f144_alert(MID, "F144_NEW", reason, f, ts))
        filed = (f.get("filed") or "")[:10]
        if matched or not filed or not _large(shares, value, th):
            continue
        stale_on = add_trading_days(dt.date.fromisoformat(filed), n)
        if stale_on <= today:
            sts = dt.datetime.combine(stale_on, dt.time(0, 0), UTC)
            out.append(_f144_alert(HIGH, "F144_STALE",
                                   "大额 Form 144 已超过 %d 个交易日仍无对应 Form 4" % n, f, sts))
    return out


def event_ts(a):
    return parse_edgar_acceptance(a.get("event_utc") or a.get("accepted_utc")) or \
        dt.datetime.fromisoformat((a.get("filed") or "1970-01-01")[:10]).replace(tzinfo=UTC)


def sort_alerts(alerts):
    return sorted(alerts, key=lambda a: (-LEVEL_RANK[a["level"]], -event_ts(a).timestamp(), a["key"]))


def suppress_superseded(alerts):
    """Drop the [中] new-144 entry when the same notice already has a [高] stale escalation."""
    stale = {a["accession"] for a in alerts if a["rule"] == "F144_STALE"}
    return [a for a in alerts if not (a["rule"] == "F144_NEW" and a["accession"] in stale)]


def evaluate(transactions, f144s, state, cfg, now):
    """Returns dict(all=[...], new=[...], current=[...], first_run=bool, lookback_days=int)."""
    th = cfg["thresholds"]
    alerts = grade_form4(transactions, th) + grade_form144(f144s, th, cfg, now.date())
    seen = set()
    uniq = []
    for a in alerts:  # identical keys can only come from duplicated input rows
        if a["key"] not in seen:
            seen.add(a["key"])
            uniq.append(a)
    notified = state.get("notified", {})
    first_run = not notified
    lookback = cfg["lookback_days_first_run"] if first_run else cfg["lookback_days"]
    since = now - dt.timedelta(days=lookback)
    current_since = now - dt.timedelta(days=cfg["current_days"])
    new, current = [], []
    for a in uniq:
        ts = event_ts(a)
        a["new"] = a["key"] not in notified and ts >= since
        if a["new"]:
            new.append(a)
        if ts >= current_since:
            current.append(a)
    return {"all": sort_alerts(uniq), "new": sort_alerts(new),
            "current": sort_alerts(suppress_superseded(current)),
            "first_run": first_run, "lookback_days": lookback}


# ------------------------------------------------------------------ rendering
def _fmt_int(x):
    if x is None or x == "":
        return "—"
    return "{:,.0f}".format(x)


def _fmt_money(x):
    return "—" if not x else "${:,.0f}".format(x)


def _md(s):
    return (str(s) if s is not None else "").replace("|", "\\|").replace("\n", " ").strip()


def _sgt_short(iso):
    t = parse_edgar_acceptance(iso)
    return t.astimezone(SGT).strftime("%Y-%m-%d %H:%M") if t else ""


def render_issue_body(new, now, cfg, first_run, lookback_days, site_url=""):
    if not new:
        return ""
    cap = int(cfg["max_issue_rows"])
    items = suppress_superseded(new)
    shown = items[:cap]
    hidden = len(items) - len(shown)
    n_hi = sum(1 for a in items if a["level"] == HIGH)
    n_mid = len(items) - n_hi
    lines = [
        "## 内部人交易提醒 · %s" % fmt_sgt(now),
        "",
        "本次新增 **[高] %d** 条、**[中] %d** 条%s。" % (
            n_hi, n_mid, "（首次运行：只包含近 %d 天的申报）" % lookback_days if first_run else ""),
        "",
        "| 级别 | Ticker | 人 / 角色 | 动作 | 股数 | 金额 | 10b5-1 | 日期 (SGT) | 链接 |",
        "|---|---|---|---|---:|---:|---|---|---|",
    ]
    for a in shown:
        lvl = "**[高]**" if a["level"] == HIGH else "[中]"
        who = _md(a["insider"]) + ("<br>" + _md(a["role"]) if a.get("role") else "")
        act = (a["code"] + " " if a.get("code") else "") + _md(a["action"]) + "<br>" + _md(a["reason"])
        if a["source"] == "form4" and a.get("price_avg"):
            act += "（均价 $%.2f）" % a["price_avg"]
        when = _sgt_short(a.get("accepted_utc")) or (a.get("filed") or "")
        if a["rule"] == "F144_STALE":
            when = "申报 " + when
        if a.get("trade_date"):
            td = a["trade_date"] + ("~" + a["trade_date_end"] if a.get("trade_date_end") else "")
            when += "<br>交易日 " + td
        plan = "是" if a.get("is_10b5_1") else "否"
        if a.get("is_10b5_1") and a.get("plan_adopted"):
            plan += "（采纳 %s）" % _md(a["plan_adopted"])
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | [EDGAR](%s) |" % (
            lvl, _md(a["ticker"]), who, act, _fmt_int(a.get("shares")), _fmt_money(a.get("amount")),
            plan, when, a.get("url") or ""))
    lines.append("")
    if hidden > 0:
        where = "[站点「当前提醒」页](%s)" % site_url if site_url else "站点「当前提醒」页"
        lines.append("> ⚠️ 另有 **%d** 条新提醒未在表中列出（表格上限 %d 条），完整列表见 %s 或 `data/alerts_current.json`。"
                     % (hidden, cap, where))
        lines.append("")
    th = cfg["thresholds"]
    lines.append("> 规则：[高] = 买入 ≥ $%s、非 10b5-1 单笔申报卖出 > %s 股或 > $%s、大额 Form 144 超过 %d 个交易日无对应 Form 4；"
                 "[中] = 其他买入、大额 10b5-1 / sell-to-cover 卖出、新 Form 144。阈值见 `config/alerts.json`。"
                 % (_fmt_int(th["purchase_amount_high"]), _fmt_int(th["large_sell_shares"]),
                    _fmt_int(th["large_sell_amount"]), int(th["form144_stale_trading_days"])))
    lines.append("> 同一申报同一人的多行已合并；金额 = 股数 × 申报价格（计算值）。数据来源 SEC EDGAR，时间为新加坡时间 (SGT, UTC+8)。非投资建议。")
    return "\n".join(lines) + "\n"


PUBLIC_KEYS = ("level", "rule", "reason", "source", "form", "ticker", "insider", "role", "code", "action",
               "shares", "amount", "price_avg", "is_10b5_1", "plan_adopted", "sell_to_cover", "matched",
               "trade_date", "trade_date_end", "filed", "accepted_utc", "event_utc", "url", "key", "new")


def current_doc(result, now, cfg):
    cur = [{k: a[k] for k in PUBLIC_KEYS if k in a and a[k] not in (None, "")} for a in result["current"]]
    for a, src in zip(cur, result["current"]):
        a["new"] = bool(src.get("new"))
        a["is_10b5_1"] = bool(src.get("is_10b5_1"))
    return {
        "v": 1,
        "generated_utc": iso_utc(now),
        "generated_sgt": fmt_sgt(now),
        "window_days": cfg["current_days"],
        "counts": {"high": sum(1 for a in cur if a["level"] == HIGH),
                   "mid": sum(1 for a in cur if a["level"] == MID),
                   "new": len(result["new"])},
        "thresholds": cfg["thresholds"],
        "alerts": cur,
    }


# ------------------------------------------------------------------ CLI
def _write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def run(args):
    def log(*a):
        if not args.quiet:
            print(*a, file=sys.stderr)

    now = now_utc()
    cfg = load_config(args.config)
    tx_doc = load_json(os.path.join(args.data_dir, "transactions.json"), None)
    f144_doc = load_json(os.path.join(args.data_dir, "form144.json"), None)
    if tx_doc is None or f144_doc is None:
        print("%s/transactions.json 或 form144.json 不存在：请先运行 python -m insider fetch" % args.data_dir,
              file=sys.stderr)
        return 1
    state_path = os.path.join(args.data_dir, "alert_state.json")
    state = load_state(state_path)
    res = evaluate(tx_doc.get("transactions", []), f144_doc.get("form144", []), state, cfg, now)
    body = render_issue_body(res["new"], now, cfg, res["first_run"], res["lookback_days"], args.site_url)

    n_hi = sum(1 for a in res["all"] if a["level"] == HIGH)
    log("提醒：全部 [高] %d / [中] %d；近 %d 天当前 %d 条；新增 %d 条（%s，回看 %d 天）" % (
        n_hi, len(res["all"]) - n_hi, cfg["current_days"], len(res["current"]), len(res["new"]),
        "首次运行" if res["first_run"] else "已有 state %d 个 key" % len(state["notified"]),
        res["lookback_days"]))

    if args.dry_run:
        sys.stdout.write(body or "（没有新的 [高]/[中] 提醒）\n")
        return 0

    cur_path = os.path.join(args.data_dir, "alerts_current.json")
    write_json(cur_path, current_doc(res, now, cfg))  # one alert per line (diff-friendly)
    if body:
        _write(args.out, body)
        log("issue body → %s" % args.out)
    elif os.path.exists(args.out):
        os.remove(args.out)  # no new items: no body (workflow checks for the file)
    if args.write_state:
        st = updated_state(state, res["new"], now, cfg["state_retention_days"])
        write_json(state_path, st)
        log("state → %s（%d 个 key）" % (state_path, len(st["notified"])))
    return 0
