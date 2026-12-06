#!/usr/bin/env bash
# Smoke test: convert the synthetic export and check the output. Needs python deps + hugo.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; kit="$(dirname "$here")"
py="${PYTHON:-$kit/.venv/bin/python}"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/site" && printf 'baseURL = "https://blog.example.com/"\n' > "$tmp/site/hugo.toml"

"$py" "$kit/tools/ghost_to_hugo.py" inventory "$here/fixture.ghost.json" > "$tmp/inv.txt"
"$py" "$kit/tools/ghost_to_hugo.py" convert "$here/fixture.ghost.json" \
  --hugo-dir "$tmp/site" --site-url https://blog.example.com --no-download > /dev/null || true

c="$tmp/site/content"; post="$c/posts/cards.md"; fails=0
check() { if grep -qF -- "$2" "$1"; then echo "ok   $3"; else echo "FAIL $3"; fails=$((fails+1)); fi; }
nocheck() { if grep -qF -- "$2" "$1"; then echo "FAIL $3"; fails=$((fails+1)); else echo "ok   $3"; fi; }

check   "$tmp/inv.txt" "members-only/paid posts"           "inventory flags paid posts"
check   "$tmp/inv.txt" "G-TEST1234"                        "inventory finds analytics ID"
nocheck "$tmp/inv.txt" "alex@example.com"                  "inventory prints no emails"
check   "$post" "![A](/images/2024/01/a.png)"              "gallery image 1, size/format variant -> original"
check   "$post" "![B](/images/2024/01/b.jpg)"              "gallery image 2, absolute URL -> local"
check   "$post" "*Two pics*"                               "gallery caption"
check   "$post" "[An Article](https://example.org/article)" "bookmark card -> link"
check   "$post" 'class="twitter-tweet"'                    "tweet embed kept"
check   "$post" "platform.twitter.com/widgets.js"          "allowed embed script kept"
nocheck "$post" "evil.cdn.example"                         "unknown script removed"
check   "$post" "youtube.com/embed/abc"                    "iframe kept"
check   "$post" "*Video cap*"                              "embed caption"
check   "$post" "[Sign up](https://example.org/signup)"    "button card -> link"
check   "$post" '```python'                                "code language kept"
check   "$post" '\<interface>'                             "literal <tag> in prose escaped"
check   "$post" "](https://other.site/x)"                  "?ref= stripped"
check   "$post" "](/hello/)"                               "internal link made relative"
check   "$post" "](/tags/net/)"                            "/tag/ -> /tags/"
check   "$post" 'tags: ["Networking"]'                     "public tags only"
check   "$post" 'image: "/images/2024/01/cover.jpg"'       "feature image -> cover"
nocheck "$post" "srcset"                                   "srcset removed"
check   "$c/posts/paid.md" "draft: true"                   "paid post -> draft"
check   "$c/contact.md" 'url: "/contact/"'                 "page keeps its URL"
[[ ! -e "$c/posts/welcome-to-ghost.md" ]] && echo "ok   demo post skipped" || { echo "FAIL demo post skipped"; fails=$((fails+1)); }
check   "$tmp/site/migration/ghost-urls.txt" "/tag/net/"   "old tag URL listed"
check   "$tmp/site/migration/conversion-report.md" "removed external script" "report lists removed script"
check   "$tmp/inv.txt" "CVE-2026-26980 injection campaign"  "inventory flags CVE loader"
check   "$tmp/inv.txt" "older than 6.19.1"                 "inventory flags vulnerable version"
nocheck "$post" "ghost_once_footer_"                       "CVE loader removed"
check   "$post" "benign inline"                            "benign inline script kept"
check   "$tmp/site/migration/conversion-report.md" "matching CVE-2026-26980" "report lists CVE loader"

echo; [[ $fails -eq 0 ]] && echo "all passed" || { echo "$fails failed"; exit 1; }
