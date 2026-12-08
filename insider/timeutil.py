"""Time helpers. All user-facing times are Singapore time (SGT, UTC+8)."""
import datetime as dt

UTC = dt.timezone.utc
SGT = dt.timezone(dt.timedelta(hours=8), "SGT")


def now_utc():
    return dt.datetime.now(UTC).replace(microsecond=0)


def iso_utc(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def fmt_sgt(t):
    return t.astimezone(SGT).strftime("%Y-%m-%d %H:%M:%S") + " SGT (UTC+8)"


def parse_edgar_acceptance(s):
    """submissions acceptanceDateTime, e.g. '2026-12-07T21:43:21.000Z' (true UTC)."""
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return t
