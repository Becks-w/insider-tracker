"""Best-effort extraction of Rule 10b5-1 trading arrangements (Reg S-K Item 408(a))
from the latest 10-Q / 10-K filings.

Disclosures are free text or ad-hoc tables, so this is heuristic: each extracted plan
carries the source link and a text snippet, and `confidence` ("高"/"低"). Anything not
extracted is marked 「未披露」; foreign private issuers 「不适用(外国私人发行人)」.
"""
import datetime as dt
import html
import os
import re

from . import edgar, fetch, timeutil
from .parse import names_match

PLANS_VERSION = 5
MAX_REPORTS = 4            # latest N 10-Q/10-K per ticker (≈ one year)
LOOKBACK_DAYS = 400
PERIODIC = ("10-Q", "10-K", "10-K/A", "10-Q/A", "10-KT")

MONTHS = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"
DATE = r"(?:%s\s+\d{1,2},?\s+\d{4}|\d{1,2}/\d{1,2}/\d{2,4})" % MONTHS
DATE_RE = re.compile(DATE)
ACTION_RE = re.compile(r"\b(adopt\w*|terminat\w*|modif\w*|amend\w*|entered into)\b", re.I)
SHARES_RE = re.compile(
    r"(?:up to|aggregate of|maximum of|total of|sale of|sell|sold)\s+(?:up to\s+)?(?:an?\s+)?(?:aggregate\s+(?:of\s+)?)?"
    r"(?:approximately\s+)?([\d,]{3,})\s+(?:target\s+|total\s+)?(?:shares|of the|ordinary|Class)", re.I)
TABLE_SHARES_RE = re.compile(r"\bUp to\s+([\d,]{3,})\b", re.I)
EXPIRY_RE = re.compile(r"(?:until|through|expir\w*(?:\s+on)?|terminat\w*\s+(?:on|no later than)|end(?:s|ing)?\s+on|"
                       r"no later than|earlier of)\D{0,60}?(%s)" % DATE, re.I)
NONE_RE = re.compile(
    r"(?:no|none of (?:our|the Company.s))\s+(?:of\s+our\s+)?(?:directors?|officers?)[^.]{0,200}?"
    r"(?:adopted|terminated)|\bdid not adopt\b|Item 5\.?\s*Other Information\s*None", re.I)
_NOT_NAME = (r"(?:Director|Chief|Executive|Senior|Vice|President|General|Chair\w*|CEO|CFO|COO|CTO|CAO|EVP|SVP|"
             r"Former|Co-Founder|Founder|Member|Principal|Lead|Independent|Corporate|Head|Officer|Global|Treasurer|"
             r"Secretary|Controller|Name|Title|Action|Date|Expiration|Sold|Purchased|Arrangement|Stock|Shares|"
             r"Common|Total|Aggregate|Number|Rule|Trading|Adoption|Termination|Modification|Character|Class|N/A|"
             r"Inc|Corp|Company|LLC|During|On|In|The|Our|Item|Section|Board|Plan|Plans)\b")
_NAME_TOKEN = r"(?!%s)[A-Z][A-Za-z.'\-]*" % _NOT_NAME
TABLE_ROW_RE = re.compile(
    r"(%s(?:\s+%s){1,3})\s*(?:\(\d+\)\s*)*,?\s*([^0-9]{2,120}?)\s+"
    r"(Adoption|Adopted|Adopt|Termination|Terminated|Terminate|Modification|Modified|Amendment|Amended)\s+(%s)"
    % (_NAME_TOKEN, _NAME_TOKEN, DATE))
_ROLE_CHARS = r"(?:[^.;:•]|\b(?:Inc|Corp|Co|Ltd|Jr|Sr|[A-Z])\.)"
PERSON_RE = re.compile(
    r"(?:(?:Mr|Ms|Mrs|Dr)\.\s*)?(%s(?:\s+%s){1,3})\s*,\s*(%s{3,220}?)\s*,?\s+"
    r"(adopted|terminated|modified|entered into|amended)\b" % (_NAME_TOKEN, _NAME_TOKEN, _ROLE_CHARS))
ACTION_DATE_RE = re.compile(r"\bon\s+(%s)" % DATE)
TABLE_NUM_RE = re.compile(r"(?<![\w/(.,-])(\d{1,3}(?:,\d{3})+|\d{2,})(?![\w/).-]|,\d)")


def html_to_text(s):
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?is)<ix:header>.*?</ix:header>", " ", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = html.unescape(s).replace("\xa0", " ").replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s)


def to_iso(d):
    d = re.sub(r"\bSept\b", "Sep", d.strip())
    for fmt in ("%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b. %d, %Y", "%b %d %Y", "%b. %d %Y", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return dt.datetime.strptime(d, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def find_section(text):
    """Return the Item 408(a) disclosure text or ''."""
    # preferred: the last "Item 5 / Item 9B. Other Information" heading (skips the table of contents)
    heads = [m.start() for m in re.finditer(r"Item\s*(?:5|9B)\.?\s*Other\s+Information", text, re.I)]
    if heads:
        chunk = text[heads[-1]:heads[-1] + 15000]
        end = re.search(r"Item\s*6\.?\s|Item\s*9C\b|PART\s+III\b|\bSIGNATURES\b", chunk[30:])
        chunk = chunk[:30 + end.start()] if end else chunk[:6000]
        if re.search(r"10b5-1|Item\s*408|trading arrangement", chunk, re.I):
            return chunk
    cands = [m.start() for m in re.finditer(
        r"(?:Insider|Director and Officer|Securities)?\s*Trading\s+(?:Arrangements|Plans)|Rule\s+10b5-1\s+Trading", text, re.I)]
    # skip table-of-contents hits: take the last heading-like hit that is followed by 10b5-1 text
    for pos in reversed(cands):
        chunk = text[pos:pos + 12000]
        if re.search(r"10b5-1|Item\s*408", chunk[:3000], re.I):
            end = re.search(r"Item\s*6\.?\s+Exhibits|ITEM\s*6\b|Item\s*9C\b|PART\s+III|\bSIGNATURES?\b|Exhibit\s+Number|"
                            r"Exhibit\s+Index", chunk[50:], re.I)
            return chunk[:50 + end.start()] if end else chunk[:6000]
    return ""


def _action(word):
    w = word.lower()
    if w.startswith("terminat"):
        return "终止"
    if w.startswith(("modif", "amend")):
        return "修改"
    return "采纳"


def _clean_name(n):
    n = re.sub(r"^(?:On|During|In|Also|Additionally|And)\s+", "", n.strip())
    return re.sub(r"^(?:Mr\.|Ms\.|Mrs\.|Dr\.)\s*", "", n).strip()


def extract_plans(section):
    """Parse the section text into plan dicts (heuristic)."""
    out = []
    if not section:
        return out
    # 1) table rows: "Name, Role Adoption 09/14/2026 X Up to 280,935 09/30/2027"
    rows = list(TABLE_ROW_RE.finditer(section))
    for i, m in enumerate(rows):
        tail = section[m.end(): rows[i + 1].start() if i + 1 < len(rows) else m.end() + 300]
        clean = re.sub(r"10b5-1(?:\(c\))?|\(\d+\)", " ", tail)
        sh = TABLE_SHARES_RE.search(clean) or TABLE_NUM_RE.search(clean)
        rest = clean[sh.end():] if sh else clean
        exp = DATE_RE.search(rest[:80])
        out.append({
            "person": _clean_name(m.group(1)), "role": m.group(2).strip(" ,"), "action": _action(m.group(3)),
            "date": to_iso(m.group(4)), "max_shares": int(sh.group(1).replace(",", "")) if sh else None,
            "expiry": to_iso(exp.group(0)) if exp else "", "snippet": (m.group(0) + tail)[:400],
            "confidence": "高" if (sh and exp) else "低",
        })
    if out:
        return out
    # 2) prose: one block per person mention ("Name, Role, adopted ... on DATE ... up to N shares ... until DATE")
    text = re.sub(r"(?:quarter|period|months?|year)\s+ended\s+%s" % DATE, "period ended [date]", section, flags=re.I)
    starts = list(PERSON_RE.finditer(text))
    for i, m in enumerate(starts):
        block = text[m.start(): starts[i + 1].start() if i + 1 < len(starts) else len(text)]
        after = text[m.start(3): starts[i + 1].start() if i + 1 < len(starts) else len(text)]
        ad = ACTION_DATE_RE.search(after[:160])
        if ad:
            adopt_date = to_iso(ad.group(1))
        else:  # "On September 14, 2026, Name, Role, entered into ..."
            before = DATE_RE.findall(text[max(0, m.start() - 40): m.start()])
            adopt_date = to_iso(before[-1]) if before else ""
        sh = SHARES_RE.search(block)
        expiry = ""
        for e in EXPIRY_RE.finditer(block):
            d = to_iso(e.group(1))
            if d and d != adopt_date and not re.search(r"originally|first trade", e.group(0), re.I):
                expiry = d
                break
        out.append({
            "person": _clean_name(m.group(1)), "role": m.group(2).strip(" ,"), "action": _action(m.group(3)),
            "date": adopt_date, "max_shares": int(sh.group(1).replace(",", "")) if sh else None,
            "expiry": expiry, "snippet": block[:600],
            "confidence": "高" if (adopt_date and sh and expiry) else "低",
        })
    return out


def mark_active(plans, today_iso):
    """A plan is 现行 if adopted/modified, not expired, and not terminated later by the same person."""
    terms = [p for p in plans if p["action"] == "终止" and p["date"]]

    def terminated_after(p):
        return any(t["date"] >= (p["date"] or "9999") and names_match(t["person"], p["person"]) for t in terms)

    for p in plans:
        if p["action"] == "终止":
            p["state"] = "已终止"
        elif p["expiry"] and p["expiry"] < today_iso:
            p["state"] = "已到期"
        elif terminated_after(p):
            p["state"] = "已终止"
        else:
            p["state"] = "现行" if p["expiry"] else "现行(到期日未知)"
    return plans


def run(client, infos, data_dir, today, log):
    path = os.path.join(data_dir, "plans.json")
    prev = fetch.load_json(path, {})
    prev_reports = {}
    if prev.get("version") == PLANS_VERSION:
        for tk, v in prev.get("tickers", {}).items():
            for r in v.get("reports", []):
                prev_reports[r["accession"]] = r
    since = (today - dt.timedelta(days=LOOKBACK_DAYS)).isoformat()
    out = dict(prev.get("tickers", {})) if prev.get("version") == PLANS_VERSION else {}
    n_reports = 0
    for tk, info in infos.items():
        if not info.get("cik"):
            out[tk] = {"status": "未披露", "note": info.get("note", ""), "plans": [], "reports": []}
            continue
        if info.get("fpi"):
            out[tk] = {"status": "不适用(外国私人发行人)", "note": "外国私人发行人无需 Item 408(a) 季度披露",
                       "plans": [], "reports": []}
            continue
        try:
            subs = client.submissions(info["cik"])
        except edgar.EdgarError as e:
            log("  plans %s: %s" % (tk, e))
            continue
        periodic = [f for f in fetch.iter_filings(subs["filings"]["recent"])
                    if f["form"] in PERIODIC and f["filingDate"] >= since]
        periodic.sort(key=lambda f: f["filingDate"], reverse=True)
        periodic = periodic[:MAX_REPORTS]
        reports = []
        for f in periodic:
            acc = f["accessionNumber"]
            if acc in prev_reports:
                reports.append(prev_reports[acc])
                continue
            try:
                doc = client.periodic_doc(info["cik"], acc, f["primaryDocument"])
            except edgar.EdgarError as e:
                log("  plans %s %s: %s" % (tk, acc, e))
                continue
            n_reports += 1
            section = find_section(html_to_text(doc or ""))
            plans = extract_plans(section)
            if plans:
                status = "已抽取"
            elif section and NONE_RE.search(section):
                status = "无"
            elif section:
                status = "需人工核对"
            else:
                status = "未找到段落"
            reports.append({
                "accession": acc, "form": f["form"], "filed": f["filingDate"], "period": f.get("reportDate", ""),
                "url": edgar.archive_url(info["cik"], acc, f["primaryDocument"]),
                "index_url": edgar.index_url(info["cik"], acc),
                "status": status, "section_excerpt": section[:1500], "plans": plans,
            })
        allp = []
        for r in reports:
            for p in r["plans"]:
                q = dict(p)
                q["source"] = {"form": r["form"], "filed": r["filed"], "url": r["url"]}
                allp.append(q)
        mark_active(allp, today.isoformat())
        if not periodic:
            status, note = "未披露", "回看期内无 10-Q/10-K（可能新上市）"
        elif allp:
            status, note = "已抽取", "启发式抽取，请以来源原文为准"
        elif any(r["status"] == "无" for r in reports) and all(r["status"] in ("无", "未找到段落") for r in reports):
            status, note = "无", "所查 10-Q/10-K 披露无采纳/终止"
        else:
            status, note = "未披露", "未能自动抽取，请查看来源原文"
        out[tk] = {"status": status, "note": note, "plans": allp, "reports": reports,
                   "active_count": sum(1 for p in allp if p["state"].startswith("现行"))}
        log("  plans %s: %s, %d plans (%d active) from %d reports"
            % (tk, status, len(allp), out[tk]["active_count"], len(reports)))
    t = timeutil.now_utc()
    fetch.write_json(path, {
        "version": PLANS_VERSION,
        "generated_utc": timeutil.iso_utc(t),
        "generated_sgt": timeutil.fmt_sgt(t),
        "note": "Item 408(a) 启发式抽取（best effort）；max_shares 为计划上限而非剩余股数；以来源原文为准。",
        "tickers": out,
    })
    return {"tickers": len(out), "reports_downloaded": n_reports,
            "by_status": {s: sum(1 for v in out.values() if v["status"] == s) for s in {v["status"] for v in out.values()}}}
