"""Decide whether data/ + docs/ changed substantively vs HEAD.

CLI: python -m insider changed [paths...]   (default: data docs)
Exit 0 = substantive change (commit it), 1 = nothing / only volatile fields changed.

Every refresh rewrites generated_utc / site_generated_* / duration_sec / request counters
even when no new filing arrived. Those runs still deploy Pages (from the runner workspace,
so the page shows the fresh time) but skip the git commit, which keeps the history and the
repo size from growing by a 14 MB transactions.json rewrite every two hours.
"""
import json
import subprocess
import sys

VOLATILE_KEYS = frozenset({
    "generated_utc", "generated_sgt", "duration_sec", "http_requests", "cache_hits",
    "site_generated_utc", "site_generated_sgt", "data_generated_utc", "updated_utc",
    "reports_downloaded",
})


def strip_volatile(x):
    if isinstance(x, dict):
        return {k: strip_volatile(v) for k, v in x.items() if k not in VOLATILE_KEYS}
    if isinstance(x, list):
        return [strip_volatile(v) for v in x]
    return x


def _git(*args):
    return subprocess.run(["git", *args], capture_output=True, check=True).stdout


def changed_paths(paths):
    out = _git("status", "--porcelain", "-z", "--untracked-files=all", "--", *paths).decode("utf-8")
    entries = out.split("\0")
    res, i = [], 0
    while i < len(entries):
        e = entries[i]
        i += 1
        if not e:
            continue
        status, path = e[:2], e[3:]
        if "R" in status or "C" in status:
            i += 1  # skip the rename source
        res.append((status, path))
    return res


def substantive(status, path):
    if status.strip() != "M" or not path.endswith(".json"):
        return True  # added / deleted / renamed / non-JSON content
    try:
        old = json.loads(_git("show", "HEAD:" + path).decode("utf-8"))
        with open(path, encoding="utf-8") as fh:
            new = json.load(fh)
    except (subprocess.CalledProcessError, ValueError, OSError):
        return True
    return strip_volatile(old) != strip_volatile(new)


def run(args):
    paths = args.paths or ["data", "docs"]
    hits = [p for s, p in changed_paths(paths) if substantive(s, p)]
    for p in hits:
        print(p)
    if not args.quiet:
        print("substantive changes: %d file(s)" % len(hits), file=sys.stderr)
    return 0 if hits else 1
