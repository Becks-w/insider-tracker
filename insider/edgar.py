"""Minimal SEC EDGAR HTTP client: User-Agent from env, rate limiting, retries, disk cache.

SEC fair access: identify yourself via SEC_USER_AGENT ("Name email"), stay <= 10 req/s.
"""
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

SEC_UA_ENV = "SEC_USER_AGENT"
MIN_INTERVAL = 0.12  # seconds between requests (~8.3 req/s, under the 10 req/s limit)

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/%s"
ARCHIVE_ROOT = "https://www.sec.gov/Archives/edgar/data"


class EdgarError(Exception):
    pass


def user_agent_from_env():
    ua = (os.environ.get(SEC_UA_ENV) or "").strip()
    if not ua:
        raise EdgarError(
            "环境变量 %s 未设置。SEC 要求标明身份，例如：export %s=\"Your Name you@example.com\""
            % (SEC_UA_ENV, SEC_UA_ENV))
    return ua


class RateLimiter:
    def __init__(self, interval=MIN_INTERVAL, clock=time.monotonic, sleep=time.sleep):
        self.interval = interval
        self._clock = clock
        self._sleep = sleep
        self._last = None

    def wait(self):
        now = self._clock()
        if self._last is not None:
            delay = self.interval - (now - self._last)
            if delay > 0:
                self._sleep(delay)
                now = self._clock()
        self._last = now


class EdgarClient:
    """HTTP GET with rate limit + retry/backoff + on-disk cache.

    cache policy per call:
      ttl=None  -> immutable (Archives documents): cache forever
      ttl=N     -> refetch if cached copy older than N seconds; stale copy used if fetch fails
    """

    def __init__(self, user_agent, cache_dir=".edgar_cache", retries=5, timeout=40,
                 limiter=None, opener=None, log=None):
        self.ua = user_agent
        self.cache_dir = cache_dir
        self.retries = retries
        self.timeout = timeout
        self.limiter = limiter or RateLimiter()
        self._open = opener or urllib.request.urlopen
        self.log = log or (lambda *a: None)
        self.n_requests = 0
        self.n_cache_hits = 0

    # ---------- cache ----------
    def _cache_path(self, key):
        key = re.sub(r"[^A-Za-z0-9._-]", "_", key)
        sub = key[:3] if key.startswith(("doc", "sub", "per")) else "misc"
        return os.path.join(self.cache_dir, sub, key)

    def cache_has(self, key):
        return os.path.exists(self._cache_path(key))

    def _read_cache(self, path):
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8", "replace")

    def _write_cache(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(text.encode("utf-8"))
        os.replace(tmp, path)

    # ---------- http ----------
    def _http(self, url):
        """Return text, or None on 404. Raises EdgarError after exhausting retries."""
        last_err = None
        for attempt in range(self.retries):
            self.limiter.wait()
            self.n_requests += 1
            req = urllib.request.Request(url, headers={
                "User-Agent": self.ua,
                "Accept-Encoding": "gzip",
            })
            try:
                with self._open(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                    if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                        raw = gzip.decompress(raw)
                    return raw.decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                if e.code == 429 or 500 <= e.code < 600:
                    last_err = "HTTP %d" % e.code
                    retry_after = e.headers.get("Retry-After") if e.headers else None
                    try:
                        backoff = float(retry_after)
                    except (TypeError, ValueError):
                        backoff = min(60.0, 2.0 * (2 ** attempt))
                    self.log("  ! %s %s, retry in %.0fs" % (last_err, url, backoff))
                    time.sleep(backoff)
                    continue
                raise EdgarError("HTTP %d for %s" % (e.code, url))
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                last_err = repr(e)
                backoff = min(60.0, 2.0 * (2 ** attempt))
                self.log("  ! %s %s, retry in %.0fs" % (last_err, url, backoff))
                time.sleep(backoff)
        raise EdgarError("giving up on %s (%s)" % (url, last_err))

    def get(self, url, key, ttl=None):
        path = self._cache_path(key)
        if os.path.exists(path):
            age = time.time() - os.path.getmtime(path)
            if ttl is None or age < ttl:
                self.n_cache_hits += 1
                return self._read_cache(path)
        try:
            text = self._http(url)
        except EdgarError:
            if os.path.exists(path):  # stale but better than nothing
                self.log("  ! using stale cache for %s" % url)
                return self._read_cache(path)
            raise
        if text is not None:
            self._write_cache(path, text)
        return text

    def get_json(self, url, key, ttl=None):
        text = self.get(url, key, ttl=ttl)
        return None if text is None else json.loads(text)

    # ---------- EDGAR endpoints ----------
    def company_tickers(self):
        """{TICKER: {"cik": int, "title": str}}"""
        j = self.get_json(TICKERS_URL, "misc_company_tickers.json", ttl=24 * 3600)
        if not j:
            raise EdgarError("company_tickers.json unavailable")
        out = {}
        for v in j.values():
            out[str(v["ticker"]).upper()] = {"cik": int(v["cik_str"]), "title": v.get("title", "")}
        return out

    def submissions(self, cik, ttl=1800):
        name = "CIK%010d.json" % int(cik)
        return self.get_json(SUBMISSIONS_URL % name, "sub_" + name, ttl=ttl)

    def submissions_page(self, fname):
        # older pages are immutable except the newest, give them a long ttl
        return self.get_json(SUBMISSIONS_URL % fname, "sub_" + fname, ttl=7 * 24 * 3600)

    def archive_doc(self, cik, accession, filename):
        url = archive_url(cik, accession, filename)
        return self.get(url, "doc_%s_%s" % (accession, filename), ttl=None)

    def periodic_doc(self, cik, accession, filename):
        url = archive_url(cik, accession, filename)
        return self.get(url, "per_%s_%s" % (accession, filename), ttl=None)


def archive_url(cik, accession, filename):
    return "%s/%d/%s/%s" % (ARCHIVE_ROOT, int(cik), accession.replace("-", ""), filename)


def index_url(cik, accession):
    """Human-readable EDGAR filing index page."""
    return "%s/%d/%s/%s-index.htm" % (ARCHIVE_ROOT, int(cik), accession.replace("-", ""), accession)


def raw_xml_name(primary_document):
    """submissions' primaryDocument for XML forms points at the XSL-rendered view
    ("xslF345X05/form4.xml"); the raw XML lives at the bare filename."""
    return primary_document.rsplit("/", 1)[-1]


def eprint(*a):
    print(*a, file=sys.stderr, flush=True)
