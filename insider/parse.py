"""Parsers for Form 4/4A and Form 144 XML (EDGAR ownership schemas)."""
import re
import xml.etree.ElementTree as ET

PARSER_VERSION = 5

CODE_DESC = {
    "S": "公开市场卖出", "P": "公开市场买入", "F": "扣税(缴税扣股)", "G": "赠与",
    "M": "期权/RSU 行权或转换", "A": "授予/奖励", "D": "处置给发行人", "C": "衍生品转换",
    "X": "期权行权(价内)", "J": "其他", "W": "遗赠/继承", "I": "酌情交易", "K": "股权互换",
    "L": "小额收购", "Z": "表决信托", "U": "要约收购处置", "E": "短期衍生品到期", "H": "长仓衍生品到期",
    "O": "价外衍生品行权",
}
DERIV_CODES_KEPT = {"M", "X", "C"}

PLAN_RE = re.compile(r"10b5-?\s?1", re.I)
# "not pursuant to a 10b5-1 plan" / "was not made under ..." — treat as explicit negation
PLAN_NEG_RE = re.compile(
    r"\b(?:not|neither|nor)\b(?:\s+\w+){0,6}\s+(?:a\s+|any\s+)?(?:Rule\s+)?10b5-?\s?1", re.I)
COVER_RE = re.compile(
    r"sell[- ]to[- ]cover|to cover (?:the )?(?:reporting person.s )?tax|required to be sold[^.]{0,120}tax|"
    r"satisfy[^.]{0,80}tax withholding|tax withholding obligation|mandatory sale|automatic(?:ally)? sold[^.]{0,80}tax", re.I)
ADOPT_RE = re.compile(
    r"adopt\w*[^.;]{0,120}?((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}"
    r"|\d{1,2}/\d{1,2}/\d{2,4})", re.I)


def _strip_ns(root):
    for e in root.iter():
        if isinstance(e.tag, str) and "}" in e.tag:
            e.tag = e.tag.split("}", 1)[1]
    return root


def _xml_root(xml_text):
    text = xml_text.strip()
    # some filer agents prepend junk/BOM before the XML declaration
    i = text.find("<")
    if i > 0:
        text = text[i:]
    return _strip_ns(ET.fromstring(text.encode("utf-8")))


def _t(el, path, default=""):
    if el is None:
        return default
    x = el.find(path)
    if x is None or x.text is None:
        return default
    return x.text.strip()


def _num(s):
    if s in (None, ""):
        return None
    try:
        return float(str(s).replace(",", "").replace("$", ""))
    except ValueError:
        return None


def _flag(s):
    return (s or "").strip().lower() in ("1", "true", "y", "yes", "x")


def plan_from_text(text):
    """True if footnote text says 10b5-1 (and not explicitly negated), False if negated, None if silent."""
    if not text or not PLAN_RE.search(text):
        return None
    if PLAN_NEG_RE.search(text) and len(PLAN_RE.findall(text)) == len(PLAN_NEG_RE.findall(text)):
        return False
    return True


def _roles(rel):
    roles, labels = [], []
    if rel is None:
        return roles, "", ""
    title = _t(rel, "officerTitle")
    other = _t(rel, "otherText")
    if _flag(_t(rel, "isDirector")):
        roles.append("director"); labels.append("董事")
    if _flag(_t(rel, "isOfficer")):
        roles.append("officer"); labels.append("高管" + ("(%s)" % title if title else ""))
    if _flag(_t(rel, "isTenPercentOwner")):
        roles.append("10pct"); labels.append("10%股东")
    if _flag(_t(rel, "isOther")):
        roles.append("other"); labels.append("其他" + ("(%s)" % other if other else ""))
    return roles, title, "/".join(labels)


def parse_form4(xml_text):
    """Parse one Form 4/4A XML document.

    Returns dict(issuer_cik, issuer_name, ticker, owners=[...], aff10b5one, rows=[...]).
    Each row is one transaction line (non-derivative; derivative only for M/X/C).
    Raises ValueError for unparseable XML.
    """
    try:
        r = _xml_root(xml_text)
    except ET.ParseError as e:
        raise ValueError("bad Form 4 XML: %s" % e)
    if r.tag != "ownershipDocument":
        raise ValueError("not an ownershipDocument (%s)" % r.tag)

    owners = []
    for o in r.findall("reportingOwner"):
        roles, title, label = _roles(o.find("reportingOwnerRelationship"))
        owners.append({
            "cik": _t(o, "reportingOwnerId/rptOwnerCik").lstrip("0"),
            "name": _t(o, "reportingOwnerId/rptOwnerName"),
            "roles": roles, "officer_title": title, "role_label": label,
        })
    # merge roles across joint filers (e.g. a person + their fund)
    all_roles = []
    for o in owners:
        for x in o["roles"]:
            if x not in all_roles:
                all_roles.append(x)
    first_title = next((o["officer_title"] for o in owners if o["officer_title"]), "")
    role_label = next((o["role_label"] for o in owners if o["role_label"]), "")

    aff_el = r.find("aff10b5One")
    aff = _flag(aff_el.text) if aff_el is not None and aff_el.text else False
    footnotes = {f.get("id"): " ".join((f.text or "").split()) for f in r.findall("footnotes/footnote")}
    remarks = " ".join((_t(r, "remarks") or "").split())

    rows = []
    for table, tag, deriv in (("nonDerivativeTable", "nonDerivativeTransaction", False),
                              ("derivativeTable", "derivativeTransaction", True)):
        for i, t in enumerate(r.findall("%s/%s" % (table, tag))):
            code = _t(t, "transactionCoding/transactionCode").upper()
            if deriv and code not in DERIV_CODES_KEPT:
                continue
            fids = []
            for x in t.iter("footnoteId"):
                if x.get("id") and x.get("id") not in fids:
                    fids.append(x.get("id"))
            ftxt = " ".join(footnotes.get(i_, "") for i_ in fids).strip()
            shares = _num(_t(t, "transactionAmounts/transactionShares/value"))
            price = _num(_t(t, "transactionAmounts/transactionPricePerShare/value"))
            ad = _t(t, "transactionAmounts/transactionAcquiredDisposedCode/value").upper()
            nature = _t(t, "ownershipNature/directOrIndirectOwnership/value")
            nature_txt = _t(t, "ownershipNature/natureOfOwnership/value")
            rows.append({
                "line": ("D" if deriv else "N") + str(i),
                "derivative": deriv,
                "security": _t(t, "securityTitle/value"),
                "code": code,
                "equity_swap": _flag(_t(t, "transactionCoding/equitySwapInvolved")),
                "trade_date": _t(t, "transactionDate/value")[:10],
                "shares": shares,
                "price": price,
                "amount": round(shares * price, 2) if shares is not None and price is not None else None,
                "acq_disp": ad,
                "direction": "acquired" if ad == "A" else ("disposed" if ad == "D" else ""),
                "shares_after": _num(_t(t, "postTransactionAmounts/sharesOwnedFollowingTransaction/value")),
                "ownership": nature + ("-" + nature_txt if nature_txt else ""),
                "footnotes": ftxt,
            })

    # ---- 10b5-1 attribution ----
    all_fn = " ".join(footnotes.values()) + " " + remarks
    any_row_plan = False
    for x in rows:
        p = plan_from_text(x["footnotes"])
        x["_fn_plan"] = p
        if p:
            any_row_plan = True
    for x in rows:
        p = x.pop("_fn_plan")
        src = ""
        if p is True:
            plan, src = True, "footnote"
        elif p is False:
            plan, src = False, "footnote-negated"
        elif aff and x["code"] in ("S", "P") and not any_row_plan:
            # checkbox is per-filing; if no row is footnoted we attribute it to all open-market rows
            plan, src = True, "checkbox"
        elif not aff and not any_row_plan and x["code"] in ("S", "P") and plan_from_text(all_fn):
            # filing-level footnote / remark (not linked to a specific row)
            plan, src = True, "footnote-general"
        else:
            plan = False
        x["is_10b5_1"] = plan
        x["plan_source"] = src
        m = ADOPT_RE.search(x["footnotes"]) or (ADOPT_RE.search(all_fn) if plan else None)
        x["plan_adopted"] = m.group(1) if m else ""
        # issuer-mandated sale to cover RSU tax withholding (code S but not a discretionary sale)
        x["sell_to_cover"] = x["code"] == "S" and bool(COVER_RE.search(x["footnotes"]))

    return {
        "issuer_cik": _t(r, "issuer/issuerCik").lstrip("0"),
        "issuer_name": _t(r, "issuer/issuerName"),
        "ticker": _t(r, "issuer/issuerTradingSymbol").upper(),
        "period": _t(r, "periodOfReport"),
        "doc_type": _t(r, "documentType"),
        "owners": owners,
        "insider": " & ".join(o["name"] for o in owners),
        "insider_ciks": [o["cik"] for o in owners if o["cik"]],
        "roles": all_roles,
        "officer_title": first_title,
        "role_label": role_label,
        "aff10b5one": aff,
        "rows": rows,
    }


def _mdy_to_iso(s):
    m = re.match(r"\s*(\d{1,2})/(\d{1,2})/(\d{4})", s or "")
    if not m:
        return ""
    return "%s-%02d-%02d" % (m.group(3), int(m.group(1)), int(m.group(2)))


def parse_form144(xml_text):
    """Parse one Form 144 XML document. Raises ValueError if not a 144."""
    try:
        r = _xml_root(xml_text)
    except ET.ParseError as e:
        raise ValueError("bad Form 144 XML: %s" % e)
    fd = r.find("formData")
    if fd is None:
        raise ValueError("Form 144 without formData")
    rels = [x.text.strip() for x in fd.iter("relationshipToIssuer") if x.text and x.text.strip()]
    adopt = [_mdy_to_iso(x.text) for x in fd.iter("planAdoptionDate") if x.text and x.text.strip()]
    infos = fd.findall("securitiesInformation")
    shares = 0.0
    value = 0.0
    any_shares = any_value = False
    sale_dates, brokers, classes = [], [], []
    for si in infos:
        n = _num(_t(si, "noOfUnitsSold"))
        v = _num(_t(si, "aggregateMarketValue"))
        if n is not None:
            shares += n; any_shares = True
        if v is not None:
            value += v; any_value = True
        d = _mdy_to_iso(_t(si, "approxSaleDate"))
        if d and d not in sale_dates:
            sale_dates.append(d)
        b = _t(si, "brokerOrMarketmakerDetails/name")
        if b and b not in brokers:
            brokers.append(b)
        c = _t(si, "securitiesClassTitle")
        if c and c not in classes:
            classes.append(c)
    sold3 = []
    for s in fd.findall("securitiesSoldInPast3Months"):
        sold3.append({"date": _mdy_to_iso(_t(s, "saleDate")), "shares": _num(_t(s, "amountOfSecuritiesSold")),
                      "proceeds": _num(_t(s, "grossProceeds"))})
    return {
        "filer_cik": _t(r, "headerData/filerInfo/filer/filerCredentials/cik").lstrip("0"),
        "issuer_cik": _t(fd, "issuerInfo/issuerCik").lstrip("0"),
        "issuer_name": _t(fd, "issuerInfo/issuerName"),
        "insider": _t(fd, "issuerInfo/nameOfPersonForWhoseAccountTheSecuritiesAreToBeSold"),
        "relationship": "/".join(rels),
        "shares": shares if any_shares else None,
        "value": round(value, 2) if any_value else None,
        "approx_sale_date": min(sale_dates) if sale_dates else "",
        "security_class": "; ".join(classes),
        "broker": "; ".join(brokers),
        "is_10b5_1": bool(adopt),
        "plan_adoption_dates": [d for d in adopt if d],
        "notice_date": _mdy_to_iso(_t(fd, "noticeSignature/noticeDate")),
        "sold_past_3m": sold3,
    }


_NAME_STOP = {"a", "jr", "sr", "inc", "trust", "the", "and", "of", "llc", "lp", "ltd", "ii", "iii", "iv",
              "family", "living", "revocable", "dtd", "ua", "u", "dr", "mr", "ms", "mrs", "phd", "md",
              "co", "corp", "fund", "foundation", "irrevocable", "dated", "trustee", "ttee", "as"}


def name_tokens(name):
    n = re.sub(r"\(.*?\)", " ", (name or "").lower())
    return {w for w in re.sub(r"[^a-z ]", " ", n).split() if len(w) > 1 and w not in _NAME_STOP}


def names_match(a, b):
    """Fuzzy person-name match tolerant of 'HUANG JEN HSUN' vs 'Jen-Hsun Huang'."""
    ta, tb = name_tokens(a), name_tokens(b)
    common = ta & tb
    if len(common) >= 2:
        return True
    if len(common) == 1 and min(len(ta), len(tb)) <= 2:
        # one shared surname plus a compatible first initial
        rest_a, rest_b = ta - common, tb - common
        if not rest_a or not rest_b:
            return len(next(iter(common))) >= 4
        return bool({w[0] for w in rest_a} & {w[0] for w in rest_b}) and len(next(iter(common))) >= 3
    return False
