#!/usr/bin/env python3
"""Mine GitHub stargazers of adjacent repos to find Koine's audience.

`people`: takes the most recent stargazers of agent-protocol / agent-framework repos, ranks
people who starred several of them (and recently), then enriches the top ones with public
profile fields: company, blog, X handle, bio, followers. Excludes people who already starred us.

`lists`: finds maintained awesome-lists and directories to submit Koine to.

Stdlib only. Token: GITHUB_TOKEN / GH_TOKEN, else `gh auth token`. Output: marketing/data/*.csv.

Collects no email addresses on purpose: GitHub's Acceptable Use Policy forbids using API data
for unsolicited email. Use the output to engage in public, choose channels, and pitch
maintainers and writers one by one.

  python marketing/stargazers.py people
  python marketing/stargazers.py people --repos a2aproject/A2A google/adk-python --pages 30
  python marketing/stargazers.py lists
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

API = "https://api.github.com"
STAR_ACCEPT = "application/vnd.github.star+json"
OURS = "Kingliameus/KOINE"
OUT = Path(__file__).resolve().parent / "data"

# Small, protocol-heavy seed set: overlap across these is a strong signal.
SEEDS = [
    "a2aproject/A2A",
    "a2aproject/a2a-python",
    "modelcontextprotocol/python-sdk",
    "google/adk-python",
    "langchain-ai/langgraph",
    "crewAIInc/crewAI",
    "pydantic/pydantic-ai",
    "openai/openai-agents-python",
]

KEYWORDS = (
    "agent",
    "a2a",
    "mcp",
    "llm",
    "protocol",
    "multi-agent",
    "agentic",
    "infra",
    "founder",
    "cto",
    "maintainer",
    "devrel",
    "ai engineer",
    "distributed",
)

LIST_QUERIES = [
    "awesome mcp in:name",
    "awesome a2a in:name",
    "awesome agents in:name",
    "awesome ai-agents in:name",
    "awesome agentic in:name",
    "mcp servers in:name,description",
    "topic:awesome-list agents",
    "topic:awesome-list mcp",
]


def get_token() -> str:
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        return tok
    try:
        return subprocess.run(
            ["gh", "auth", "token"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        sys.exit("No token: set GITHUB_TOKEN or run `gh auth login`.")


class GH:
    def __init__(self, token: str) -> None:
        self.token = token
        self.calls = 0

    def get(self, path: str, params: dict | None = None, accept: str | None = None):
        """GET → (status, json|None, headers). Sleeps through rate limits; never raises on 4xx."""
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": accept or "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "koine-audience-miner",
            },
        )
        for attempt in range(6):
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    self.calls += 1
                    self._throttle(r.headers)
                    return r.status, json.loads(r.read() or b"null"), r.headers
            except urllib.error.HTTPError as e:
                self.calls += 1
                if e.code in (403, 429) and self._wait_limit(e.headers):
                    continue
                if e.code >= 500 and attempt < 5:
                    time.sleep(2**attempt)
                    continue
                return e.code, None, e.headers
            except urllib.error.URLError:
                if attempt == 5:
                    raise
                time.sleep(2**attempt)
        return 0, None, {}

    @staticmethod
    def _wait_limit(h) -> bool:
        if h.get("Retry-After"):
            time.sleep(int(h["Retry-After"]) + 1)
            return True
        if h.get("X-RateLimit-Remaining") == "0":
            wait = max(1, int(h.get("X-RateLimit-Reset", time.time() + 60)) - int(time.time()))
            print(f"  rate limit: sleeping {wait}s", file=sys.stderr)
            time.sleep(wait + 1)
            return True
        return False

    @staticmethod
    def _throttle(h) -> None:
        rem = h.get("X-RateLimit-Remaining")
        if rem is not None and int(rem) < 20:
            wait = max(1, int(h.get("X-RateLimit-Reset", time.time())) - int(time.time()))
            print(f"  {rem} calls left: sleeping {wait}s", file=sys.stderr)
            time.sleep(wait + 1)


# ---------------------------------------------------------------- stargazers


def _page(gh: GH, repo: str, page: int):
    status, data, headers = gh.get(
        f"/repos/{repo}/stargazers", {"per_page": 100, "page": page}, STAR_ACCEPT
    )
    return (data if status == 200 else None), headers


def recent_stargazers(gh: GH, repo: str, pages: int) -> list[tuple[str, str]]:
    """(login, starred_at) for the newest `pages`×100 stargazers. The API lists oldest first
    and caps deep pagination, so find the deepest reachable page and walk backwards."""
    first, headers = _page(gh, repo, 1)
    if first is None:
        print(f"  {repo}: not reachable, skipped", file=sys.stderr)
        return []
    m = re.search(r'[?&]page=(\d+)[^>]*>;\s*rel="last"', headers.get("Link", "") or "")
    last = int(m.group(1)) if m else 1
    if last > 1 and _page(gh, repo, last)[0] is None:  # past the pagination cap
        lo, hi = 1, last
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _page(gh, repo, mid)[0]:
                lo = mid
            else:
                hi = mid - 1
        last = lo
    rows: list[tuple[str, str]] = []
    for p in range(last, max(0, last - pages), -1):
        data = first if p == 1 else _page(gh, repo, p)[0]
        for r in data or []:
            u = r.get("user") or {}
            if u.get("type") == "User" and not u.get("login", "").endswith("[bot]"):
                rows.append((u["login"], r.get("starred_at", "")))
    print(
        f"  {repo}: {len(rows)} recent stargazers (pages {max(1, last - pages + 1)}-{last})",
        file=sys.stderr,
    )
    return rows


def _days_ago(ts: str) -> float:
    if not ts:
        return 9999.0
    return (datetime.now(UTC) - datetime.fromisoformat(ts)).total_seconds() / 86400


def score(overlap: int, last_starred: str, profile: dict) -> float:
    text = " ".join(str(profile.get(k) or "") for k in ("bio", "company")).lower()
    kw = sum(1 for k in KEYWORDS if k in text)
    s = 3.0 * overlap
    s += 2.0 * math.log10(1 + (profile.get("followers") or 0))
    s += min(kw, 4)
    s += 1.0 if profile.get("twitter_username") or profile.get("blog") else 0.0
    s += 1.0 if _days_ago(last_starred) <= 30 else 0.0
    return round(s, 2)


def cmd_people(gh: GH, args) -> None:
    starred: dict[str, dict[str, str]] = defaultdict(dict)
    for repo in args.repos:
        for login, ts in recent_stargazers(gh, repo, args.pages):
            starred[login][repo] = ts
    ours = {login for login, _ in recent_stargazers(gh, args.ours, 10_000)} if args.ours else set()

    cands = [
        (login, repos)
        for login, repos in starred.items()
        if login not in ours and len(repos) >= args.min_overlap
    ]
    cands.sort(key=lambda c: (len(c[1]), max(c[1].values())), reverse=True)
    print(
        f"{len(starred)} people, {len(cands)} with overlap ≥{args.min_overlap}; "
        f"enriching top {min(args.top, len(cands))}",
        file=sys.stderr,
    )

    rows = []
    for login, repos in cands[: args.top]:
        status, p, _ = gh.get(f"/users/{login}")
        if status != 200 or not p:
            continue
        last = max(repos.values())
        rows.append(
            {
                "score": score(len(repos), last, p),
                "login": login,
                "overlap": len(repos),
                "repos": ";".join(sorted(repos)),
                "last_starred": last[:10],
                "followers": p.get("followers") or 0,
                "name": p.get("name") or "",
                "company": (p.get("company") or "").strip(),
                "location": p.get("location") or "",
                "blog": p.get("blog") or "",
                "x": p.get("twitter_username") or "",
                "bio": " ".join((p.get("bio") or "").split()),
                "url": p.get("html_url") or f"https://github.com/{login}",
            }
        )
    rows.sort(key=lambda r: r["score"], reverse=True)
    path = _write(rows, args.out or OUT / f"people-{_stamp()}.csv")

    print(f"\n{'score':>5}  {'login':<22} {'ov':>2} {'fol':>6}  company / bio")
    for r in rows[:25]:
        blurb = (r["company"] or r["bio"])[:60]
        print(f"{r['score']:>5}  {r['login']:<22} {r['overlap']:>2} {r['followers']:>6}  {blurb}")
    print(f"\n{len(rows)} rows → {path}  ({gh.calls} API calls)")


# ---------------------------------------------------------------- lists


def cmd_lists(gh: GH, args) -> None:
    seen: dict[str, dict] = {}
    for q in args.queries:
        status, data, _ = gh.get(
            "/search/repositories", {"q": q, "sort": "stars", "order": "desc", "per_page": 25}
        )
        if status != 200 or not data:
            print(f"  search failed ({status}): {q}", file=sys.stderr)
            continue
        for r in data.get("items", []):
            if r["archived"] or _days_ago(r["pushed_at"]) > args.max_age:
                continue
            seen.setdefault(
                r["full_name"],
                {
                    "repo": r["full_name"],
                    "stars": r["stargazers_count"],
                    "pushed": r["pushed_at"][:10],
                    "open_issues": r["open_issues_count"],
                    "description": " ".join((r.get("description") or "").split())[:140],
                    "url": r["html_url"],
                    "query": q,
                },
            )
        time.sleep(2.5)  # search API: 30 req/min
    rows = sorted(seen.values(), key=lambda r: r["stars"], reverse=True)
    path = _write(rows, args.out or OUT / f"lists-{_stamp()}.csv")
    print(f"\n{'stars':>7}  {'pushed':<10}  repo")
    for r in rows[:40]:
        print(f"{r['stars']:>7}  {r['pushed']:<10}  {r['repo']}")
    print(f"\n{len(rows)} rows → {path}  ({gh.calls} API calls)")


# ---------------------------------------------------------------- io


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%d-%H%M")


def _write(rows: list[dict], path: Path | str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        if rows:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    return path


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("people", help="rank recent stargazers of adjacent repos")
    p.add_argument("--repos", nargs="+", default=SEEDS)
    p.add_argument("--pages", type=int, default=20, help="newest N×100 stargazers per repo")
    p.add_argument("--min-overlap", type=int, default=2, help="starred at least N seed repos")
    p.add_argument("--top", type=int, default=300, help="profiles to enrich (1 call each)")
    p.add_argument("--ours", default=OURS, help="exclude people who already starred this repo")
    p.add_argument("--out")

    q = sub.add_parser("lists", help="find awesome-lists / directories to submit to")
    q.add_argument("--queries", nargs="+", default=LIST_QUERIES)
    q.add_argument("--max-age", type=int, default=120, help="skip lists not pushed in N days")
    q.add_argument("--out")

    args = ap.parse_args(argv)
    gh = GH(get_token())
    {"people": cmd_people, "lists": cmd_lists}[args.cmd](gh, args)


if __name__ == "__main__":
    main()
