"""Match Form 144 notices to subsequent Form 4 code-S sales."""
import datetime as dt

from .parse import name_tokens, names_match

WINDOW_BEFORE_DAYS = 5    # Form 4 trade may precede the 144 filing date by a few days
WINDOW_AFTER_DAYS = 90    # a Form 144 notice covers sales within ~3 months
MATCH_MIN_RATIO = 0.5     # matched shares >= 50% of proposed shares => "大致吻合"


def _d(s):
    return dt.date.fromisoformat(s[:10])


def same_person(f144, tx):
    if f144.get("filer_cik") and f144["filer_cik"] in (tx.get("insider_ciks") or []):
        return True
    return names_match(f144.get("insider", ""), tx.get("insider", ""))


def _preference(f, t):
    """Rank candidate 144s for a Form 4 sale row.

    1. the 144 seller name matches the row's indirect-ownership text (e.g. 144 filed for
       "Casa Alameda 2007, LLC" vs Form 4 row "I-By Casa Alameda 2007, LLC");
    2. the 144 still has unallocated capacity;
    3. filed on/before the trade, the most recent one; otherwise the earliest one after it.
    """
    own = len(name_tokens(f.get("insider", "")) & name_tokens(t.get("ownership", "")))
    capacity = (f.get("shares") or 0) - f["matched_shares"] > 0
    before = f["filed"] <= t["trade_date"]
    recency = f["filed"] if before else "".join(chr(255 - ord(c)) for c in f["filed"])
    return (own, capacity, before, recency, f["accession"])


def match_form144(f144_list, transactions):
    """Mutates each Form 144 dict: matched, match_ratio, matched_shares, matched_accessions.

    Rule: same ticker + same person; Form 4 code S, non-derivative; Form 4 filed on/after the
    144 filing date; trade date within [144 date - 5d, 144 date + 90d]. Each Form 4 row is
    attributed to the most recent eligible 144 (by filing date) of that person. A 144 is
    matched when the attributed shares are >= 50% of the proposed shares.
    """
    sales = [t for t in transactions if t["code"] == "S" and not t.get("derivative") and t.get("shares")]
    by_ticker = {}
    for f in f144_list:
        f["matched"] = False
        f["match_ratio"] = 0.0
        f["matched_shares"] = 0.0
        f["matched_accessions"] = []
        by_ticker.setdefault(f["ticker"], []).append(f)

    for t in sales:
        cands = []
        for f in by_ticker.get(t["ticker"], []):
            if t["filed"] < f["filed"]:
                continue
            fdate, tdate = _d(f["filed"]), _d(t["trade_date"])
            if not (fdate - dt.timedelta(days=WINDOW_BEFORE_DAYS) <= tdate <= fdate + dt.timedelta(days=WINDOW_AFTER_DAYS)):
                continue
            if not same_person(f, t):
                continue
            cands.append(f)
        if not cands:
            continue
        f = max(cands, key=lambda x: _preference(x, t))
        f["matched_shares"] += t["shares"]
        if t["accession"] not in f["matched_accessions"]:
            f["matched_accessions"].append(t["accession"])

    for f in f144_list:
        proposed = f.get("shares") or 0
        if proposed > 0:
            f["match_ratio"] = round(f["matched_shares"] / proposed, 3)
            f["matched"] = f["match_ratio"] >= MATCH_MIN_RATIO
        else:
            f["matched"] = f["matched_shares"] > 0
        f["matched_shares"] = round(f["matched_shares"], 4)
    return f144_list
