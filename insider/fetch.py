"""Fetch Form 4/4A + Form 144 for the watchlist from SEC EDGAR and write data/*.json.

Incremental: data/processed.json records every accession already handled (with parser
version); those filings are not downloaded again — their rows are carried over from the
previous data/transactions.json / data/form144.json. The raw documents are additionally
cached in .edgar_cache/ (gitignored).
"""
import datetime as dt
import json
import os
import re
import sys

from . import edgar, parse, timeutil
from .match import match_form144

FORM4 = ("4", "4/A")
FORM144 = ("144", "144/A")
FPI_FORMS = {"20-F", "20-F/A", "40-F", "40-F/A", "6-K", "6-K/A"}
DOMESTIC_FORMS = {"10-K", "10-K/A", "10-Q", "10-Q/A", "10-KT"}

STATUS_OK = "正常"
STATUS_FPI = "不适用(外国私人发行人)"
STATUS_NONE = "未披露"
STATUS_EMPTY = "窗口内无申报"
STATUS_NO_CIK = "未找到CIK"
STATUS_ERROR = "抓取失败"


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _dumps_compact(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


def write_json(path, obj):
    """Write JSON with one top-level list element per line: compact, yet git diffs stay readable."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    parts = []
    for k, v in obj.items():
        if isinstance(v, list):
            body = ",\n".join(_dumps_compact(x) for x in v)
            parts.append("%s:[\n%s\n]" % (json.dumps(k), body) if v else "%s:[]" % json.dumps(k))
        elif isinstance(v, dict) and v and all(isinstance(x, dict) for x in v.values()):
            body = ",\n".join("%s:%s" % (json.dumps(kk, ensure_ascii=False), _dumps_compact(vv)) for kk, vv in v.items())
            parts.append("%s:{\n%s\n}" % (json.dumps(k), body))
        else:
            parts.append("%s:%s" % (json.dumps(k), json.dumps(v, ensure_ascii=False, indent=1)))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("{\n" + ",\n".join(parts) + "\n}\n")
    os.replace(tmp, path)


def load_watchlist(path="config/watchlist.json"):
    j = load_json(path, None)
    if not j or not isinstance(j.get("tickers"), list):
        raise SystemExit("无法读取 %s" % path)
    return [t.strip().upper() for t in j["tickers"] if t.strip()]


# ---------------------------------------------------------------- submissions
def iter_filings(block):
    keys = ("accessionNumber", "filingDate", "acceptanceDateTime", "form", "primaryDocument", "reportDate")
    n = len(block.get("accessionNumber", []))
    for i in range(n):
        yield {k: (block.get(k) or [""] * n)[i] for k in keys}


def filings_since(client, subs, start_iso):
    """All filings with filingDate >= start, paging into older submission files when needed."""
    recent = subs.get("filings", {}).get("recent", {})
    out = list(iter_filings(recent))
    oldest = min((f["filingDate"] for f in out), default="9999")
    if oldest > start_iso:
        for page in subs.get("filings", {}).get("files", []):
            if page.get("filingTo", "") >= start_iso:
                j = client.submissions_page(page["name"])
                if j:
                    out.extend(iter_filings(j))
    seen, uniq = set(), []
    for f in out:
        if f["accessionNumber"] in seen:
            continue
        seen.add(f["accessionNumber"])
        uniq.append(f)
    return uniq


def classify_issuer(subs, all_filings):
    forms = {f["form"] for f in all_filings}
    has_dom = bool(forms & DOMESTIC_FORMS)
    has_fpi = bool(forms & FPI_FORMS)
    first = min((f["filingDate"] for f in all_filings), default="")
    return {
        "fpi": has_fpi and not has_dom,
        "first_filing": first,
        "entity_type": subs.get("entityType", ""),
        "exchanges": subs.get("exchanges", []),
    }


# ---------------------------------------------------------------- records
def _filing_common(tk, cik, issuer, f):
    acc = f["accessionNumber"]
    t = timeutil.parse_edgar_acceptance(f.get("acceptanceDateTime"))
    return {
        "ticker": tk,
        "issuer": issuer,
        "cik": cik,
        "form": f["form"],
        "accession": acc,
        "filed": f["filingDate"],
        "accepted_utc": timeutil.iso_utc(t) if t else "",
        "accepted_sgt": timeutil.fmt_sgt(t) if t else "",
        "url": edgar.index_url(cik, acc),
        "xml_url": edgar.archive_url(cik, acc, edgar.raw_xml_name(f["primaryDocument"])),
    }


_BOILERPLATE = re.compile(
    r"[^.]*(?:weighted average|prices? rang\w+ from|full information regarding the number of shares|"
    r"upon request[^.]*(?:staff|Commission|SEC))[^.]*\.?\s*", re.I)


def slim_footnotes(text, limit=500):
    """Drop weighted-average-price boilerplate; keep the informative footnote text (10b5-1, trusts, ...)."""
    t = _BOILERPLATE.sub("", text or "").strip()
    return t if len(t) <= limit else t[:limit] + "…"


def form4_records(tk, cik, issuer, f, parsed):
    base = _filing_common(tk, cik, issuer, f)
    out = []
    for r in parsed["rows"]:
        rec = dict(base)
        rec.update({
            "id": "%s#%s" % (f["accessionNumber"], r["line"]),
            "insider": parsed["insider"],
            "insider_ciks": parsed["insider_ciks"],
            "roles": parsed["roles"],
            "role_label": parsed["role_label"],
            "officer_title": parsed["officer_title"],
            "aff10b5one": parsed["aff10b5one"],
        })
        rec.update(r)
        rec["footnotes"] = slim_footnotes(rec["footnotes"])
        for k in ("xml_url", "accepted_sgt", "issuer"):  # derivable; keeps transactions.json small
            rec.pop(k, None)
        rec["code_desc"] = parse.CODE_DESC.get(r["code"], "")
        out.append(rec)
    return out


def form144_record(tk, cik, issuer, f, parsed):
    rec = _filing_common(tk, cik, issuer, f)
    rec["id"] = f["accessionNumber"]
    rec.update(parsed)
    return rec


# ---------------------------------------------------------------- summary
def dedupe_amendments(rows):
    """4/A usually restates the original lines; count each (person, date, code, shares, price) once."""
    seen, out = set(), []
    for r in sorted(rows, key=lambda x: (x["form"] != "4", x["filed"])):
        k = (r["insider"].lower(), r["trade_date"], r["code"], r["shares"], r["price"], r["derivative"])
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def build_summary(tk, info, rows, f144s, today):
    since = (today - dt.timedelta(days=365)).isoformat()
    nd = [r for r in dedupe_amendments(rows) if not r["derivative"] and r["trade_date"] >= since]
    s_rows = [r for r in nd if r["code"] == "S"]
    p_rows = [r for r in nd if r["code"] == "P"]
    f144_12m = [f for f in f144s if f["filed"] >= since]
    filings = [(r["filed"], r["accepted_utc"], r["form"], r["accession"], r["url"]) for r in rows] + \
              [(f["filed"], f["accepted_utc"], f["form"], f["accession"], f["url"]) for f in f144s]
    last = max(filings) if filings else None

    def tot(xs, key):
        return round(sum(x[key] or 0 for x in xs), 2)

    return {
        "ticker": tk,
        "issuer": info.get("issuer", ""),
        "cik": info.get("cik"),
        "status": info.get("status"),
        "status_note": info.get("note", ""),
        "fpi": bool(info.get("fpi")),
        "s_shares_12m": tot(s_rows, "shares"),
        "s_amount_12m": tot(s_rows, "amount"),
        "s_10b5_1_shares_12m": tot([r for r in s_rows if r["is_10b5_1"]], "shares"),
        "s_non_plan_shares_12m": tot([r for r in s_rows if not r["is_10b5_1"]], "shares"),
        "s_sell_to_cover_shares_12m": tot([r for r in s_rows if r.get("sell_to_cover")], "shares"),
        "s_count_12m": len(s_rows),
        "p_shares_12m": tot(p_rows, "shares"),
        "p_amount_12m": tot(p_rows, "amount"),
        "p_count_12m": len(p_rows),
        "f_shares_12m": tot([r for r in nd if r["code"] == "F"], "shares"),
        "g_shares_12m": tot([r for r in nd if r["code"] == "G"], "shares"),
        "form144_shares_12m": tot(f144_12m, "shares"),
        "form144_value_12m": tot(f144_12m, "value"),
        "form144_count_12m": len(f144_12m),
        "form144_unmatched_12m": sum(1 for f in f144_12m if not f.get("matched")),
        "form4_filings": len({r["accession"] for r in rows}),
        "last_filing": None if not last else {
            "filed": last[0], "accepted_utc": last[1],
            "accepted_sgt": timeutil.fmt_sgt(timeutil.parse_edgar_acceptance(last[1])) if last[1] else "",
            "form": last[2], "accession": last[3], "url": last[4]},
    }


# ---------------------------------------------------------------- main
def process_ticker(client, tk, cik, start_iso, processed, old_tx, old_144, limit, log):
    """Returns (info, tx_rows, f144_rows, errors)."""
    subs = client.submissions(cik)
    if not subs:
        raise edgar.EdgarError("submissions not found for CIK %s" % cik)
    issuer = subs.get("name", "")
    all_filings = filings_since(client, subs, start_iso)
    cls = classify_issuer(subs, all_filings)
    window = [f for f in all_filings if f["filingDate"] >= start_iso and f["form"] in FORM4 + FORM144]
    window.sort(key=lambda f: f["filingDate"])

    tx, f144, errors = [], [], []
    new_count = 0
    for f in window:
        acc = f["accessionNumber"]
        prev = processed.get(acc)
        if prev and prev.get("pv") == parse.PARSER_VERSION and prev.get("ticker") == tk:
            have = old_tx.get(acc) if f["form"] in FORM4 else ([old_144[acc]] if acc in old_144 else None)
            if have or prev.get("skip") or prev.get("n") == 0:
                (tx if f["form"] in FORM4 else f144).extend(have or [])
                continue
            # recorded as processed but rows missing from data/ -> reprocess
        if limit and new_count >= limit:
            continue
        new_count += 1
        fname = edgar.raw_xml_name(f["primaryDocument"])
        if not fname.lower().endswith(".xml"):
            errors.append({"accession": acc, "error": "primary document is not XML (%s)" % fname})
            processed[acc] = {"ticker": tk, "form": f["form"], "filed": f["filingDate"],
                              "pv": parse.PARSER_VERSION, "skip": "not-xml", "n": 0}
            continue
        try:
            xml = client.archive_doc(cik, acc, fname)
        except edgar.EdgarError as e:
            errors.append({"accession": acc, "error": str(e)})
            continue  # not marked processed -> retried next run
        if xml is None:
            errors.append({"accession": acc, "error": "404"})
            continue
        skip = ""
        n_before = len(tx) + len(f144)
        try:
            if f["form"] in FORM4:
                p = parse.parse_form4(xml)
                if p["issuer_cik"] and int(p["issuer_cik"]) != int(cik):
                    skip = "other-issuer"  # e.g. the company itself reporting as 10% owner elsewhere
                else:
                    tx.extend(form4_records(tk, cik, issuer, f, p))
            else:
                p = parse.parse_form144(xml)
                if p["issuer_cik"] and int(p["issuer_cik"]) != int(cik):
                    skip = "other-issuer"
                else:
                    f144.append(form144_record(tk, cik, issuer, f, p))
        except ValueError as e:
            errors.append({"accession": acc, "error": "parse: %s" % e})
            skip = "parse-error"
        processed[acc] = {"ticker": tk, "form": f["form"], "filed": f["filingDate"],
                          "pv": parse.PARSER_VERSION, "n": len(tx) + len(f144) - n_before}
        if skip:
            processed[acc]["skip"] = skip
    log("  %s: %d filings in window (%d new), %d tx rows, %d Form 144%s"
        % (tk, len(window), new_count, len(tx), len(f144), ", %d errors" % len(errors) if errors else ""))
    return {"cik": cik, "issuer": issuer, **cls}, tx, f144, errors


def decide_status(info, tx, f144, start_iso):
    if tx or f144:
        if info["fpi"]:
            return STATUS_OK, "外国私人发行人（20-F/6-K），但内部人仍提交了 Form 4/144"
        return STATUS_OK, ""
    if info["fpi"]:
        return STATUS_FPI, "提交 20-F/40-F/6-K，内部人无需提交 Form 4"
    if info["first_filing"] and info["first_filing"] >= start_iso:
        return STATUS_NONE, "新上市（首次申报 %s），尚无内部人申报" % info["first_filing"]
    return STATUS_EMPTY, "回看窗口内无 Form 4/144"


def run(args):
    log = (lambda *a: None) if getattr(args, "quiet", False) else edgar.eprint
    try:
        ua = edgar.user_agent_from_env()
    except edgar.EdgarError as e:
        print("错误: %s" % e, file=sys.stderr)
        return 1

    data_dir = args.data_dir
    full_watchlist = load_watchlist()
    tickers = [t.strip().upper() for t in args.tickers.split(",") if t.strip()] if args.tickers else full_watchlist
    partial = bool(args.tickers)
    today = timeutil.now_utc().date()
    start = today - dt.timedelta(days=args.days)
    start_iso = start.isoformat()
    t0 = timeutil.now_utc()

    client = edgar.EdgarClient(ua, cache_dir=args.cache_dir, log=log)

    p_tx = os.path.join(data_dir, "transactions.json")
    p_144 = os.path.join(data_dir, "form144.json")
    p_sum = os.path.join(data_dir, "summary.json")
    p_proc = os.path.join(data_dir, "processed.json")
    prev_tx = load_json(p_tx, {}).get("transactions", [])
    prev_144 = load_json(p_144, {}).get("form144", [])
    prev_sum = {s["ticker"]: s for s in load_json(p_sum, {}).get("tickers", [])}
    processed = load_json(p_proc, {}).get("accessions", {})
    old_tx, old_144 = {}, {}
    for r in prev_tx:
        old_tx.setdefault(r["accession"], []).append(r)
    for f in prev_144:
        old_144[f["accession"]] = f

    try:
        cikmap = client.company_tickers()
    except edgar.EdgarError as e:
        print("错误: 无法获取 company_tickers.json: %s" % e, file=sys.stderr)
        return 1

    log("fetch %d tickers, filings since %s" % (len(tickers), start_iso))
    all_tx, all_144, infos, failed, errors = [], [], {}, [], {}
    for tk in tickers:
        m = cikmap.get(tk) or cikmap.get(tk.replace(".", "-"))
        if not m:
            infos[tk] = {"cik": None, "issuer": "", "status": STATUS_NO_CIK, "note": "company_tickers.json 中无此代码"}
            failed.append({"ticker": tk, "reason": STATUS_NO_CIK})
            log("  %s: no CIK" % tk)
            continue
        try:
            info, tx, f144, errs = process_ticker(client, tk, m["cik"], start_iso, processed,
                                                  old_tx, old_144, args.limit, log)
        except edgar.EdgarError as e:
            infos[tk] = {"cik": m["cik"], "issuer": m["title"], "status": STATUS_ERROR, "note": str(e)}
            failed.append({"ticker": tk, "reason": str(e)})
            # keep last known data for this ticker rather than dropping it
            all_tx.extend(r for r in prev_tx if r["ticker"] == tk)
            all_144.extend(f for f in prev_144 if f["ticker"] == tk)
            log("  %s: FAILED %s" % (tk, e))
            continue
        info["status"], info["note"] = decide_status(info, tx, f144, start_iso)
        infos[tk] = info
        all_tx.extend(tx)
        all_144.extend(f144)
        if errs:
            errors[tk] = errs

    if partial:  # keep other tickers' previous data untouched
        all_tx.extend(r for r in prev_tx if r["ticker"] not in tickers)
        all_144.extend(f for f in prev_144 if f["ticker"] not in tickers)

    # drop anything that fell out of the window
    all_tx = [r for r in all_tx if r["filed"] >= start_iso]
    all_144 = [f for f in all_144 if f["filed"] >= start_iso]
    match_form144(all_144, all_tx)
    all_tx.sort(key=lambda r: (r["filed"], r["accepted_utc"], r["id"]), reverse=True)
    all_144.sort(key=lambda f: (f["filed"], f["accepted_utc"], f["id"]), reverse=True)

    summary = []
    order = tickers + ([t for t in prev_sum if t not in tickers] if partial else [])
    for tk in order:
        if tk in infos:
            summary.append(build_summary(tk, infos[tk],
                                         [r for r in all_tx if r["ticker"] == tk],
                                         [f for f in all_144 if f["ticker"] == tk], today))
        elif tk in prev_sum:
            summary.append(prev_sum[tk])

    # prune processed accessions older than window (keeps file small)
    processed = {a: v for a, v in sorted(processed.items()) if v.get("filed", "") >= start_iso}

    t1 = timeutil.now_utc()
    meta = {
        "generated_utc": timeutil.iso_utc(t1),
        "generated_sgt": timeutil.fmt_sgt(t1),
        "duration_sec": int((t1 - t0).total_seconds()),
        "range": {"filed_from": start_iso, "filed_to": today.isoformat(), "days": args.days},
        "tickers": [s["ticker"] for s in summary],
        "tickers_this_run": tickers,
        "partial_run": partial,
        "counts": {
            "transactions": len(all_tx),
            "form4_filings": len({r["accession"] for r in all_tx}),
            "form144": len(all_144),
            "form144_unmatched": sum(1 for f in all_144 if not f["matched"]),
            "code_S": sum(1 for r in all_tx if r["code"] == "S"),
            "code_P": sum(1 for r in all_tx if r["code"] == "P"),
            "http_requests": client.n_requests,
            "cache_hits": client.n_cache_hits,
        },
        "failed_tickers": failed,
        "filing_errors": errors,
        "status_by_ticker": {tk: infos[tk]["status"] for tk in infos},
        "source": "SEC EDGAR (data.sec.gov submissions + Archives Form 4/4A/144 XML)",
        "parser_version": parse.PARSER_VERSION,
    }

    write_json(p_tx, {"generated_utc": meta["generated_utc"], "transactions": all_tx})
    write_json(p_144, {"generated_utc": meta["generated_utc"], "form144": all_144})
    write_json(p_sum, {"generated_utc": meta["generated_utc"], "tickers": summary})
    write_json(p_proc, {"parser_version": parse.PARSER_VERSION, "accessions": processed})

    if not getattr(args, "no_plans", False):
        from . import plans
        try:
            meta["plans"] = plans.run(client, infos, data_dir, today, log)
        except Exception as e:  # best effort: never fail the fetch because of plans
            meta["plans"] = {"error": repr(e)}
            log("plans: FAILED %r" % e)
    meta["counts"]["http_requests"] = client.n_requests
    meta["counts"]["cache_hits"] = client.n_cache_hits
    write_json(os.path.join(data_dir, "meta.json"), meta)

    log("done: %d tx rows, %d Form 144 (%d unmatched), %d failed tickers, %d HTTP requests"
        % (len(all_tx), len(all_144), meta["counts"]["form144_unmatched"], len(failed), client.n_requests))
    return 0
