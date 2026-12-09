"""Static site generator: data/*.json -> docs/index.html + docs/data/*.json.

CLI: python -m insider site [--data-dir data] [--out-dir docs] [--recent-days 90]

The page is a single self-contained HTML file (inline CSS + JS, no CDN) that
fetches JSON from docs/data/ at runtime:

  site.json          manifest: generated time, which files exist, thresholds,
                     recent window boundary, code descriptions
  meta.json          copy of data/meta.json
  summary.json       copy of data/summary.json
  form144.json       data/form144.json minus redundant keys (sold_past_3m summarised)
  plans.json         data/plans.json minus per-report section excerpts
  alerts_current.json  copy of data/alerts_current.json (only if it exists;
                     produced by the alerts step)
  tx_recent.json     slim columnar transactions, filed within --recent-days
  tx_older.json      slim columnar transactions, older (loaded on demand)

Slim transaction format (version 1)::

  {"v": 1, "part": "recent", "filed_from": "...", "filed_to": "...",
   "f": [[ticker, cik, form, accession, filed, accepted_utc, insider, role_label], ...],
   "s": [string table: security / ownership / plan_adopted],
   "r": [[filing_idx, trade_date, code, shares, price, amount, acq_disp,
          flags, security_si, shares_after, ownership_si, plan_adopted_si], ...]}

  flags bitmask: 1 = 10b5-1, 2 = sell-to-cover, 4 = derivative, 8 = equity swap.
  The EDGAR index URL is derived: /Archives/edgar/data/{cik}/{acc-no-dashes}/{acc}-index.htm
"""
import datetime as dt
import json
import re
import os
import sys

from .timeutil import fmt_sgt, iso_utc, now_utc

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")

TX_COLS = ["fi", "trade_date", "code", "shares", "price", "amount", "acq_disp",
           "flags", "security", "shares_after", "ownership", "plan_adopted", "line_no"]
FILING_COLS = ["ticker", "cik", "form", "accession", "filed", "accepted_utc", "insider", "role_label"]

F_10B51, F_STC, F_DERIV, F_SWAP = 1, 2, 4, 8

# Display thresholds (red flag / green highlight). Overridable via config/alerts.json
# keys of the same name (the alerts step owns that file).
DEFAULT_THRESHOLDS = {
    "large_sell_shares": 100000,
    "large_sell_amount": 10000000,
    "purchase_amount_high": 100000,
}

CODE_DESC = {
    "S": "公开市场卖出",
    "P": "公开市场买入",
    "F": "扣税（以股抵税）",
    "G": "赠与",
    "M": "期权/RSU 行权或转换",
    "A": "授予/奖励",
    "C": "衍生证券转换",
    "J": "其他",
    "X": "期权行权（价内/到期）",
    "D": "处置给发行人",
    "W": "遗赠/继承",
}

F144_DROP = ("xml_url", "issuer_name", "issuer_cik", "cik", "id", "form", "accepted_sgt", "sold_past_3m")
PLAN_REPORT_KEEP = ("accession", "form", "filed", "period", "url", "status")


def slim_form144(r):
    """Drop keys the page never shows; sold_past_3m (big) becomes count + share total."""
    out = {k: v for k, v in r.items() if k not in F144_DROP}
    past = r.get("sold_past_3m") or []
    if past:
        out["sold_past_3m_n"] = len(past)
        out["sold_past_3m_shares"] = _num(sum(p.get("shares") or 0 for p in past))
    return out


def slim_plans(doc):
    """plans.json minus the long per-report section excerpts."""
    if not isinstance(doc, dict):
        return doc
    out = dict(doc)
    out["tickers"] = {}
    for tk, t in (doc.get("tickers") or {}).items():
        t = dict(t)
        t["reports"] = [{k: r.get(k) for k in PLAN_REPORT_KEEP if k in r} for r in t.get("reports") or []]
        out["tickers"][tk] = t
    return out


def _load(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


def _dump(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)
    return os.path.getsize(path)


def _num(x):
    """Floats that are whole become ints (smaller JSON); None stays None."""
    if x is None:
        return None
    if isinstance(x, float) and x.is_integer() and abs(x) < 2 ** 53:
        return int(x)
    if isinstance(x, float):
        return round(x, 4)
    return x


def edgar_index_url(cik, accession):
    return "https://www.sec.gov/Archives/edgar/data/%s/%s/%s-index.htm" % (
        int(cik), accession.replace("-", ""), accession)


def line_no(t):
    """Position of the row inside its filing XML (document order): N0,N1... non-derivative,
    D0,D1... derivative (offset by 100000 so derivative rows sort after non-derivative)."""
    ln = str(t.get("line") or "")
    m = re.match(r"([ND])(\d+)$", ln)
    if not m:
        return None
    return int(m.group(2)) + (100000 if m.group(1) == "D" else 0)


def tx_flags(t):
    return ((F_10B51 if t.get("is_10b5_1") else 0) | (F_STC if t.get("sell_to_cover") else 0)
            | (F_DERIV if t.get("derivative") else 0) | (F_SWAP if t.get("equity_swap") else 0))


def slim_transactions(rows, part="", filed_from="", filed_to=""):
    """Encode transaction dicts into the compact columnar format (see module doc)."""
    filings, fidx = [], {}
    strings, sidx = [""], {"": 0}

    def si(s):
        s = s or ""
        if s not in sidx:
            sidx[s] = len(strings)
            strings.append(s)
        return sidx[s]

    out = []
    for t in rows:
        key = (t["accession"], t.get("insider") or "", t.get("role_label") or "")
        if key not in fidx:
            fidx[key] = len(filings)
            filings.append([t["ticker"], int(t["cik"]), t.get("form") or "4", t["accession"],
                            t.get("filed") or "", t.get("accepted_utc") or "",
                            t.get("insider") or "", t.get("role_label") or ""])
        out.append([fidx[key], t.get("trade_date") or "", t.get("code") or "",
                    _num(t.get("shares")), _num(t.get("price")), _num(t.get("amount")),
                    t.get("acq_disp") or "", tx_flags(t), si(t.get("security")),
                    _num(t.get("shares_after")), si(t.get("ownership")), si(t.get("plan_adopted")),
                    line_no(t)])
    return {"v": 1, "part": part, "filed_from": filed_from, "filed_to": filed_to,
            "cols": TX_COLS, "filing_cols": FILING_COLS, "f": filings, "s": strings, "r": out}


def expand_transactions(slim):
    """Inverse of slim_transactions (used by tests; mirrors the JS decoder)."""
    res = []
    for r in slim["r"]:
        f = slim["f"][r[0]]
        res.append({
            "ticker": f[0], "cik": f[1], "form": f[2], "accession": f[3], "filed": f[4],
            "accepted_utc": f[5], "insider": f[6], "role_label": f[7],
            "url": edgar_index_url(f[1], f[3]),
            "trade_date": r[1], "code": r[2], "shares": r[3], "price": r[4], "amount": r[5],
            "acq_disp": r[6], "is_10b5_1": bool(r[7] & F_10B51), "sell_to_cover": bool(r[7] & F_STC),
            "derivative": bool(r[7] & F_DERIV), "equity_swap": bool(r[7] & F_SWAP),
            "security": slim["s"][r[8]], "shares_after": r[9], "ownership": slim["s"][r[10]],
            "plan_adopted": slim["s"][r[11]],
            "line_no": r[12] if len(r) > 12 else None,
        })
    return res


def split_recent(rows, ref_date, recent_days):
    """Split rows by filed date: (recent, older, cutoff_iso)."""
    cutoff = (ref_date - dt.timedelta(days=recent_days)).isoformat()
    recent = [t for t in rows if (t.get("filed") or "") >= cutoff]
    older = [t for t in rows if (t.get("filed") or "") < cutoff]
    return recent, older, cutoff


def _sort_key(t):
    return (t.get("accepted_utc") or t.get("filed") or "", t.get("id") or "")


def load_thresholds(config_path):
    th = dict(DEFAULT_THRESHOLDS)
    cfg = _load(config_path, {}) or {}
    if isinstance(cfg, dict):
        src = cfg.get("thresholds") if isinstance(cfg.get("thresholds"), dict) else cfg
        for k in th:
            v = src.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                th[k] = v
    return th


def _ref_date(meta, now):
    g = (meta or {}).get("generated_utc") or ""
    try:
        return dt.date.fromisoformat(g[:10])
    except ValueError:
        return now.date()


def build_html():
    with open(os.path.join(WEB_DIR, "index.html"), encoding="utf-8") as fh:
        html = fh.read()
    with open(os.path.join(WEB_DIR, "style.css"), encoding="utf-8") as fh:
        css = fh.read()
    with open(os.path.join(WEB_DIR, "app.js"), encoding="utf-8") as fh:
        js = fh.read()
    # </script> inside inline JS would end the tag early.
    js = js.replace("</script", "<\\/script")
    return html.replace("/*__CSS__*/", css).replace("/*__JS__*/", js)


def generate(data_dir="data", out_dir="docs", recent_days=90, config_path="config/alerts.json",
             now=None, log=None):
    log = log or (lambda *_: None)
    now = now or now_utc()
    meta = _load(os.path.join(data_dir, "meta.json"))
    if meta is None:
        raise FileNotFoundError("%s/meta.json 不存在：请先运行 python -m insider fetch" % data_dir)
    tx_doc = _load(os.path.join(data_dir, "transactions.json"), {}) or {}
    tx = tx_doc.get("transactions", []) if isinstance(tx_doc, dict) else list(tx_doc)
    f144_doc = _load(os.path.join(data_dir, "form144.json"), {}) or {}
    f144 = f144_doc.get("form144", []) if isinstance(f144_doc, dict) else list(f144_doc)
    summary = _load(os.path.join(data_dir, "summary.json"), {"tickers": []})
    plans = _load(os.path.join(data_dir, "plans.json"))
    alerts = _load(os.path.join(data_dir, "alerts_current.json"))

    ddir = os.path.join(out_dir, "data")
    os.makedirs(ddir, exist_ok=True)
    sizes = {}

    ref = _ref_date(meta, now)
    tx = sorted(tx, key=_sort_key, reverse=True)
    recent, older, cutoff = split_recent(tx, ref, recent_days)
    rng = meta.get("range") or {}
    sizes["tx_recent.json"] = _dump(os.path.join(ddir, "tx_recent.json"),
                                    slim_transactions(recent, "recent", cutoff, rng.get("filed_to", "")))
    sizes["tx_older.json"] = _dump(os.path.join(ddir, "tx_older.json"),
                                   slim_transactions(older, "older", rng.get("filed_from", ""), cutoff))

    f144_slim = [slim_form144(r) for r in sorted(f144, key=_sort_key, reverse=True)]
    sizes["form144.json"] = _dump(os.path.join(ddir, "form144.json"),
                                  {"generated_utc": f144_doc.get("generated_utc") if isinstance(f144_doc, dict) else None,
                                   "form144": f144_slim})
    sizes["meta.json"] = _dump(os.path.join(ddir, "meta.json"), meta)
    sizes["summary.json"] = _dump(os.path.join(ddir, "summary.json"), summary)

    files = {"meta": "meta.json", "summary": "summary.json", "form144": "form144.json",
             "tx_recent": "tx_recent.json", "tx_older": "tx_older.json"}
    for name, obj in (("plans", slim_plans(plans)), ("alerts", alerts)):
        fname = "plans.json" if name == "plans" else "alerts_current.json"
        path = os.path.join(ddir, fname)
        if obj is not None:
            sizes[fname] = _dump(path, obj)
            files[name] = fname
        elif os.path.exists(path):
            os.remove(path)  # stale copy from an earlier run

    site = {
        "v": 1,
        "site_generated_utc": iso_utc(now),
        "site_generated_sgt": fmt_sgt(now),
        "data_generated_utc": meta.get("generated_utc"),
        "recent_days": recent_days,
        "recent_cutoff": cutoff,
        "counts": {"tx_recent": len(recent), "tx_older": len(older), "form144": len(f144)},
        "files": files,
        "thresholds": load_thresholds(config_path),
        "code_desc": CODE_DESC,
    }
    sizes["site.json"] = _dump(os.path.join(ddir, "site.json"), site)

    html = build_html()
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(html)
    sizes["index.html"] = len(html.encode("utf-8"))
    # Pages: serve files as-is (no Jekyll processing).
    with open(os.path.join(out_dir, ".nojekyll"), "w") as fh:
        fh.write("")
    for k, v in sorted(sizes.items()):
        log("  %-22s %9.1f KB" % (k, v / 1024.0))
    return site


def run(args):
    def log(*a):
        if not args.quiet:
            print(*a, file=sys.stderr)
    try:
        site = generate(args.data_dir, args.out_dir, args.recent_days, args.config, log=log)
    except FileNotFoundError as e:
        print(str(e), file=sys.stderr)
        return 1
    log("站点已生成 → %s/index.html（近 %d 天 %d 条，更早 %d 条）" % (
        args.out_dir, site["recent_days"], site["counts"]["tx_recent"], site["counts"]["tx_older"]))
    return 0
