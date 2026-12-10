#!/usr/bin/env python3
"""Check a converted site before and after it goes live. Standard library only.

  local   After `hugo --gc --minify`: every old Ghost URL has a page in public/,
          every Ghost tag slug matches a Hugo tag page, no Ghost leftovers in content/.

      python tools/verify.py local --hugo-dir ../my-site

  remote  Against the deployed site (the *.pages.dev preview, then the real domain):
          every old URL ends in 200, Ghost-style URLs redirect with 301, RSS/sitemap OK.

      python tools/verify.py remote --hugo-dir ../my-site --base-url https://my-site.pages.dev
"""
from __future__ import annotations

import argparse
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

UA = {"User-Agent": "ghost-to-hugo-kit-verify/1.0"}
LEFTOVERS = re.compile(r"__GHOST_URL__|/content/images/|kg-card-begin")


def read_urls(hugo: Path) -> list[str]:
    f = hugo / "migration" / "ghost-urls.txt"
    if not f.exists():
        sys.exit(f"{f} not found. Run ghost_to_hugo.py convert first.")
    return [u.strip() for u in f.read_text().splitlines() if u.strip()]


def cmd_local(args) -> int:
    hugo = args.hugo_dir.resolve()
    pub = hugo / "public"
    if not (pub / "index.html").exists():
        sys.exit(f"{pub} is empty. Run `hugo --gc --minify` in {hugo} first.")
    fails: list[str] = []
    urls = read_urls(hugo)
    for u in urls:
        if u in ("/rss/", "/sitemap.xml"):
            continue
        if u.startswith("/tag/"):
            slug = u[len("/tag/"):].strip("/")
            if not (pub / "tags" / slug / "index.html").exists():
                fails.append(f"tag page missing: {u} -> /tags/{slug}/ (Hugo named the tag differently; "
                             f"add an explicit line to static/_redirects: `/tag/{slug}/ /tags/<hugo-slug>/ 301`)")
            continue
        if not (pub / u.strip("/") / "index.html").exists():
            fails.append(f"no page for {u}")
    for need in ("index.xml", "sitemap.xml", "robots.txt", "_redirects", "_headers"):
        if not (pub / need).exists():
            fails.append(f"public/{need} missing")
    for f in (hugo / "content").rglob("*.md"):
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if LEFTOVERS.search(line):
                fails.append(f"Ghost leftover {f.relative_to(hugo)}:{i}: {line[:120]}")
    for f in pub.rglob("*.html"):
        if "localhost:1313" in f.read_text(encoding="utf-8", errors="ignore"):
            fails.append(f"localhost URL in {f.relative_to(hugo)} (was public/ built by `hugo server`?)")
            break
    return report(fails, len(urls))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


def first_hop(url: str) -> tuple[int, str]:
    opener = urllib.request.build_opener(NoRedirect)
    try:
        r = opener.open(urllib.request.Request(url, headers=UA), timeout=20)
        return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Location", "")
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


def final(url: str) -> tuple[int, str, bytes]:
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20)
        return r.status, r.headers.get("Content-Type", ""), r.read(4096)
    except urllib.error.HTTPError as e:
        return e.code, "", b""
    except Exception:  # noqa: BLE001
        return 0, "", b""


def cmd_remote(args) -> int:
    base = args.base_url.rstrip("/")
    urls = read_urls(args.hugo_dir.resolve())
    fails: list[str] = []
    for i, u in enumerate(urls, 1):
        code, loc = first_hop(base + u)
        if u.startswith("/tag/") or u == "/rss/":
            if code != 301:
                fails.append(f"{u}: expected 301, got {code}")
                continue
        status, _, _ = final(base + u)
        if status != 200:
            fails.append(f"{u}: final status {status}" + (f" (redirects to {loc})" if loc else ""))
        if i % 25 == 0:
            print(f"  checked {i}/{len(urls)}", file=sys.stderr)
        time.sleep(args.delay)

    status, ctype, body = final(base + "/index.xml")
    if status != 200 or b"<rss" not in body:
        fails.append(f"/index.xml is not RSS (status {status}, {ctype})")
    post = next((u for u in urls if re.fullmatch(r"/[^/]+/", u) and u != "/rss/"), None)
    if post:
        code, loc = first_hop(base + post + "amp/")
        if code != 301 or not loc.rstrip("/").endswith(post.rstrip("/")):
            fails.append(f"{post}amp/ should 301 to {post} (got {code} {loc}); old AMP links will break")
    code, _ = first_hop(base + "/ghost/")
    if code != 301:
        fails.append(f"/ghost/ should 301 (got {code}); old admin URL is reachable or 404s")
    try:
        r = urllib.request.urlopen(urllib.request.Request(base + "/", headers=UA), timeout=20)
        if "strict-transport-security" not in {k.lower() for k in r.headers}:
            fails.append("no HSTS header on / (is static/_headers deployed?)")
    except Exception as e:  # noqa: BLE001
        fails.append(f"/ failed: {e}")
    return report(fails, len(urls))


def report(fails: list[str], n: int) -> int:
    if fails:
        print(f"FAIL: {len(fails)} problem(s) across {n} old URLs")
        for f in fails:
            print("  -", f)
        return 1
    print(f"OK: {n} old URLs checked, no problems")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    lo = sub.add_parser("local")
    lo.add_argument("--hugo-dir", type=Path, required=True)
    lo.set_defaults(func=cmd_local)
    re_ = sub.add_parser("remote")
    re_.add_argument("--hugo-dir", type=Path, required=True)
    re_.add_argument("--base-url", required=True)
    re_.add_argument("--delay", type=float, default=0.1, help="seconds between requests")
    re_.set_defaults(func=cmd_remote)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
