#!/usr/bin/env python3
"""Ghost JSON export -> Hugo content.

Two subcommands:

  inventory  Read-only summary of the export: post/page counts, drafts,
             members-only posts, newsletters, code injection, tags, authors.
             Run this first; it lists the decisions to make before converting.

      python tools/ghost_to_hugo.py inventory export.json

  convert    Write Markdown posts/pages + images into a Hugo site.

      python tools/ghost_to_hugo.py convert export.json \
          --hugo-dir ../my-site --site-url https://example.com \
          [--images-dir ghost-backup/images] [--no-download] \
          [--include-drafts] [--cleanup-config cleanup.json] [--force]

What convert does:
  * published posts -> content/posts/<slug>.md   (drafts too with --include-drafts)
  * published pages -> content/<slug>.md with url: /<slug>/
  * members-only / paid posts are written as draft: true unless --publish-gated
  * uses Ghost's rendered `html` field (works for mobiledoc and lexical posts alike)
  * keeps code-block languages, iframes and known embed scripts (gist, X/Twitter, ...)
  * converts Ghost cards: image, gallery, bookmark, embed, video/audio, button
  * rewrites Ghost image URLs to /images/..., using originals (not size/w*/ or format/* variants)
  * rewrites internal links, /tag/ -> /tags/, strips Ghost's ?ref=<your-domain> tracking
  * removes <script> tags from unknown hosts and inline loaders matching the
    CVE-2026-26980 campaign (all reported), optional stripping of all inline scripts
  * optional block removal from a cleanup config (for sites with injected spam)
  * copies images from --images-dir, or downloads them from the live site
  * writes <hugo-dir>/migration/conversion-report.md and migration/ghost-urls.txt
  * exits non-zero if Ghost leftovers or configured "residual markers" remain
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

try:
    from bs4 import BeautifulSoup, Comment, Tag
    from markdownify import MarkdownConverter
except ImportError:  # pragma: no cover
    sys.exit("Missing dependencies. Run: pip install -r requirements.txt")

# Ghost's built-in demo / placeholder content
DEFAULT_SKIP_SLUGS = {"welcome-to-ghost", "coming-soon", "welcome", "the-editor", "publishing-options",
                      "admin-settings", "organising-your-content", "managing-users", "private-sites",
                      "advanced-markdown", "themes", "apps-integrations", "using-tags", "creating-a-custom-theme"}

# <script src=...> hosts that are legitimate embeds and are kept as raw HTML
EMBED_SCRIPT_HOSTS = {
    "gist.github.com", "platform.twitter.com", "www.instagram.com", "instagram.com",
    "embed.redditmedia.com", "assets.codepen.io", "static.codepen.io", "cpwebassets.codepen.io",
    "www.tiktok.com", "connect.facebook.net", "speakerdeck.com", "asciinema.org",
}
EMBED_BLOCKQUOTE_CLASSES = {"twitter-tweet", "instagram-media", "reddit-card", "tiktok-embed", "codepen"}


# --- cleanup config ----------------------------------------------------------
class Cleanup:
    """Optional spam / unwanted-content rules, loaded from JSON. See cleanup.example.json."""

    def __init__(self, cfg: dict | None):
        cfg = cfg or {}
        doms = cfg.get("remove_blocks_linking_to", [])
        self.domains = re.compile("|".join(re.escape(d) for d in doms), re.I) if doms else None
        kws = cfg.get("remove_blocks_with_keywords", [])
        self.keywords = re.compile(r"\b(" + "|".join(kws) + r")\b", re.I) if kws else None
        self.threshold = int(cfg.get("keyword_threshold", 2))
        res = cfg.get("residual_markers", [])
        self.residual = re.compile("|".join(res), re.I) if res else None
        self.ignore_updated_after = cfg.get("ignore_updated_at_after")  # ISO date string
        self.extra_skip = set(cfg.get("skip_slugs", []))
        self.extra_script_hosts = set(cfg.get("allow_script_hosts", []))

    def is_spam_block(self, el: Tag) -> tuple[bool, str]:
        if self.domains and self.domains.search(str(el)):
            return True, "blocked-link"
        if self.keywords and el.name in ("p", "li", "blockquote", "div") and not el.find(["pre", "code", "img", "table"]):
            hits = {m.lower() for m in self.keywords.findall(block_text(el))}
            if len(hits) >= self.threshold:
                return True, "keywords: " + ", ".join(sorted(hits))
        return False, ""

    @property
    def active(self) -> bool:
        return bool(self.domains or self.keywords)


# --- HTML -> Markdown --------------------------------------------------------
def raw(el: Tag) -> str:
    return f"\n\n{el}\n\n"


class Converter(MarkdownConverter):
    def escape(self, text):
        # a literal "<name>" in prose must not be treated as raw HTML (Hugo unsafe=true)
        return re.sub(r"<(?=[A-Za-z/!])", r"\\<", super().escape(text))

    def convert_iframe(self, el, text, convert_as_inline=False, **kw):
        return raw(el)

    def convert_video(self, el, text, convert_as_inline=False, **kw):
        return raw(el)

    def convert_audio(self, el, text, convert_as_inline=False, **kw):
        return raw(el)

    def convert_script(self, el, text, convert_as_inline=False, **kw):
        return raw(el)  # only allowed scripts survive clean_html

    def convert_blockquote(self, el, text, convert_as_inline=False, **kw):
        if EMBED_BLOCKQUOTE_CLASSES & set(el.get("class") or []):
            return raw(el)
        return super().convert_blockquote(el, text, convert_as_inline, **kw)

    def convert_pre(self, el, text, convert_as_inline=False, **kw):
        code = el.get_text().rstrip().strip("\n")
        if not code:
            return ""
        fence = "~~~" if "```" in code else "```"
        return f"\n\n{fence}{code_lang(el)}\n{code}\n{fence}\n\n"

    def convert_div(self, el, text, convert_as_inline=False, **kw):
        cls = set(el.get("class") or [])
        if "kg-button-card" in cls:
            a = el.find("a")
            if a is not None:
                return f"\n\n[{a.get_text(strip=True)}]({a.get('href', '')})\n\n"
        if {"kg-video-card", "kg-audio-card", "kg-file-card", "kg-product-card", "kg-header-card"} & cls:
            return raw(el)
        return text

    def convert_figure(self, el, text, convert_as_inline=False, **kw):
        cls = set(el.get("class") or [])
        cap = el.find("figcaption")
        caption = ""
        if cap is not None:
            caption = MarkdownConverter(heading_style="ATX").convert(str(cap)).strip()
            caption = caption.replace('"', "'").replace("\n", " ")

        if "kg-bookmark-card" in cls:
            a = el.find("a")
            title = el.find(class_="kg-bookmark-title")
            href = a.get("href", "") if a else ""
            label = title.get_text(strip=True) if title else href
            return f"\n\n[{label}]({href})\n\n"
        if "kg-embed-card" in cls or "kg-video-card" in cls or el.find(["iframe", "video", "audio"]):
            if cap is not None:
                cap.extract()
            inner = "".join(str(c) for c in el.contents).strip()
            out = f"\n\n{inner}\n\n"
            return out + (f"*{caption}*\n\n" if caption else "")

        imgs = el.find_all("img")
        if not imgs:
            return text
        parts = []
        for img in imgs:
            src = img.get("src", "")
            alt = (img.get("alt") or "").replace('"', "'").replace("]", ")")
            parts.append(f"![{alt}]({src})")
        if len(imgs) == 1 and caption:
            src = imgs[0].get("src", "")
            alt = (imgs[0].get("alt") or "").replace('"', "'")
            return f'\n\n{{{{< figure src="{src}" alt="{alt}" caption="{caption}" >}}}}\n\n'
        out = "\n\n" + "\n\n".join(parts) + "\n\n"
        return out + (f"*{caption}*\n\n" if caption else "")


def code_lang(el: Tag) -> str:
    code = el.find("code") if el.name == "pre" else el
    classes = (code.get("class") if code is not None else None) or el.get("class") or []
    for c in classes:
        if c.startswith("language-"):
            lang = c[len("language-"):]
            return "" if lang in ("no-highlight", "plaintext", "none") else lang
    return ""


def to_markdown(html: str) -> str:
    md = Converter(
        heading_style="ATX",
        bullets="-",
        code_language_callback=code_lang,
        newline_style="BACKSLASH",
        escape_underscores=False,
        escape_misc=False,
    ).convert(html)
    return re.sub(r"\n{3,}", "\n\n", md).strip() + "\n"


# --- cleanup -------------------------------------------------------------------
def looks_malicious(script: str) -> bool:
    """Inline loaders injected via CVE-2026-26980 (Ghost < 6.19.1), as published by QiAnXin XLab."""
    return ("ghost_once_footer_" in script or "sj.ssc/ipa/" in script
            or ("atob(" in script and "appendChild" in script))


def block_text(el: Tag) -> str:
    return " ".join(el.get_text(" ").split())


def clean_html(html: str, report: list[tuple[str, str]], cleanup: Cleanup, strip_inline: bool) -> str:
    soup = BeautifulSoup(html or "", "html.parser")
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()  # Ghost card markers (<!--kg-card-begin: html-->)

    allowed = EMBED_SCRIPT_HOSTS | cleanup.extra_script_hosts
    for s in soup.find_all("script"):
        host = urllib.parse.urlparse(s.get("src") or "").hostname or ""
        if host and host not in allowed:
            report.append(("removed external script", str(s)[:300]))
            s.decompose()
        elif not host and looks_malicious(str(s)):
            report.append(("removed inline script matching CVE-2026-26980 loader", str(s)[:300]))
            s.decompose()
        elif not host and strip_inline:
            report.append(("removed inline script", str(s)[:300]))
            s.decompose()
        elif not host:
            report.append(("kept inline script (review)", str(s)[:300]))

    if cleanup.active:
        for el in reversed(soup.find_all(["p", "li", "blockquote", "h2", "h3", "h4", "div", "span", "a"])):
            if el.decomposed:
                continue
            spam, why = cleanup.is_spam_block(el)
            if not spam:
                continue
            if el.name == "div" and el.find(["p", "li"]):
                continue  # remove the innermost block, not the whole container
            target = (el.find_parent(["p", "li"]) or el) if el.name in ("a", "span") else el
            report.append((why, block_text(target)[:400]))
            target.decompose()

    for p in soup.find_all(["p", "li"]):
        if not p.get_text(strip=True) and not p.find(["img", "iframe", "video", "audio"]):
            p.decompose()
    return str(soup)


# --- URL rewriting + images ----------------------------------------------------
class Rewriter:
    def __init__(self, site_url: str):
        u = urllib.parse.urlparse(site_url)
        self.site = f"{u.scheme}://{u.netloc}"
        host = re.escape(u.netloc.removeprefix("www."))
        self.host_re = rf"https?://(?:www\.)?{host}"
        self.img_re = re.compile(
            rf"(?:__GHOST_URL__|{self.host_re})?/content/images/"
            r"(?:size/w\d+(?:h\d+)?/)?(?:format/[a-z0-9]+/)?([^\s\"')?#,]+)"
        )
        self.ref_re = re.compile(rf"([?&])ref={host}(&amp;|&)?")

    def __call__(self, html: str, images: set[str]) -> str:
        def img_sub(m: re.Match) -> str:
            rel = urllib.parse.unquote(m.group(1))
            images.add(rel)
            return "/images/" + rel

        html = self.img_re.sub(img_sub, html)
        html = re.sub(r'\s(srcset|sizes)="[^"]*"', "", html)  # originals only
        html = self.ref_re.sub(lambda m: m.group(1) if m.group(2) else "", html)
        html = re.sub(r'\?(")', r"\1", html)  # a "?" left dangling by the line above
        html = html.replace("__GHOST_URL__", "")
        html = re.sub(rf'href="{self.host_re}(/[^"]*)?"', lambda m: f'href="{m.group(1) or "/"}"', html)
        html = html.replace('href="/tag/', 'href="/tags/')
        return html


def fetch_image(rel: str, dest: Path, site: str, images_dir: Path | None, download: bool) -> str | None:
    if dest.exists():
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    if images_dir and (images_dir / rel).exists():
        shutil.copy2(images_dir / rel, dest)
        return None
    if not download:
        return f"missing (not in --images-dir, downloads off): {rel}"
    url = f"{site}/content/images/{urllib.parse.quote(rel)}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ghost-to-hugo-kit/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            ctype = r.headers.get("Content-Type", "")
            data = r.read()
        if not ctype.startswith(("image/", "video/", "audio/", "application/pdf")):
            return f"not a media file ({ctype}): {rel}"
        dest.write_bytes(data)
        return None
    except Exception as e:  # noqa: BLE001
        return f"download failed ({e}): {rel}"


# --- front matter --------------------------------------------------------------
def yq(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)  # JSON strings are valid YAML scalars


def front_matter(fields: dict) -> str:
    out = ["---"]
    for k, v in fields.items():
        if v is None or v == [] or v == "":
            continue
        if isinstance(v, bool):
            out.append(f"{k}: {'true' if v else 'false'}")
        elif isinstance(v, list):
            out.append(f"{k}: [{', '.join(yq(x) for x in v)}]")
        elif isinstance(v, dict):
            out.append(f"{k}:")
            for k2, v2 in v.items():
                out.append(f"  {k2}: {yq(v2) if isinstance(v2, str) else str(v2).lower()}")
        else:
            out.append(f"{k}: {yq(str(v))}")
    out.append("---")
    return "\n".join(out) + "\n\n"


# --- export loading ------------------------------------------------------------
def load_export(path: str) -> dict:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if "db" in doc:
        db = doc["db"][0]
        return {"meta": db.get("meta", {}), **db["data"]}
    if "data" in doc:
        return {"meta": doc.get("meta", {}), **doc["data"]}
    sys.exit("This does not look like a Ghost JSON export (no 'db' or 'data' key).")


def public_tags(data: dict) -> tuple[dict, dict]:
    tags = {t["id"]: t for t in data.get("tags", [])}
    post_tags: dict[str, list[dict]] = defaultdict(list)
    for pt in sorted(data.get("posts_tags", []), key=lambda x: x.get("sort_order", 0)):
        t = tags.get(pt["tag_id"])
        if t and t.get("visibility", "public") == "public" and not t["name"].startswith("#"):
            post_tags[pt["post_id"]].append(t)
    return tags, post_tags


def setting(data: dict, key: str):
    for s in data.get("settings", []):
        if s.get("key") == key:
            return s.get("value")
    return None


# --- inventory -----------------------------------------------------------------
def cmd_inventory(args) -> int:
    data = load_export(args.export)
    posts = data.get("posts", [])
    kinds = Counter((p["type"], p["status"]) for p in posts)
    gated = [p["slug"] for p in posts if p.get("visibility", "public") != "public" and p["status"] == "published"]
    no_html = [p["slug"] for p in posts if p["status"] == "published" and not p.get("html")]
    inj = [p["slug"] for p in posts if p.get("codeinjection_head") or p.get("codeinjection_foot")]
    cards = Counter()
    hosts = Counter()
    suspicious = [p["slug"] for p in posts
                  if any(looks_malicious(m) for m in re.findall(r"<script\b.*?</script>", p.get("html") or "", re.S))]
    for p in posts:
        html = p.get("html") or ""
        cards.update(re.findall(r"kg-[a-z]+(?:-[a-z]+)*-card", html))
        hosts.update(urllib.parse.urlparse(u).hostname or "" for u in re.findall(r'<script[^>]+src="([^"]+)"', html))
    _, post_tags = public_tags(data)
    used_tags = {t["slug"]: t["name"] for ts in post_tags.values() for t in ts}
    authors = {u["id"]: u.get("name") for u in data.get("users", [])}
    pa = Counter(a["author_id"] for a in data.get("posts_authors", []))
    nav = setting(data, "navigation")
    head = setting(data, "codeinjection_head") or ""
    foot = setting(data, "codeinjection_foot") or ""
    ga = re.findall(r"G-[A-Z0-9]{6,}|UA-\d+-\d+", head + foot)

    print(f"Ghost version:   {data['meta'].get('version', '?')}")
    print(f"Site title:      {setting(data, 'title')!r}")
    print(f"Description:     {setting(data, 'description')!r}")
    print(f"Timezone:        {setting(data, 'timezone')}")
    print(f"Language:        {setting(data, 'locale') or setting(data, 'lang')}")
    print()
    for (t, s), n in sorted(kinds.items()):
        print(f"{t:5} {s:10} {n}")
    print(f"\nPublic tags in use: {len(used_tags)}")
    print(f"Authors with posts: {sum(1 for a in pa if a in authors)} ({', '.join(str(authors[a]) for a in pa if a in authors)})")
    print(f"Ghost cards used:   {dict(cards) or 'none'}")
    print(f"Script hosts:       {dict(hosts) or 'none'}")
    if nav:
        try:
            print("Navigation:        ", ", ".join(f"{n['label']} -> {n['url']}" for n in json.loads(nav)))
        except Exception:  # noqa: BLE001
            pass

    print("\n--- Decisions / things that will NOT carry over automatically ---")
    issues = 0
    if gated:
        issues += 1
        print(f"* {len(gated)} members-only/paid posts. They become drafts unless --publish-gated: {', '.join(gated[:10])}")
    nl = data.get("newsletters", [])
    stripe = data.get("stripe_products", []) or data.get("stripe_prices", [])
    if nl or stripe:
        issues += 1
        print(f"* Ghost newsletters ({len(nl)}) / Stripe products ({len(stripe)}). Every site has a default newsletter, so this "
              "only matters if you have subscribers. Members are NOT in this export: export them from Ghost Admin -> "
              "Members (CSV) and move them to a newsletter service.")
    if any(p.get("comment_id") for p in posts) and setting(data, "comments_enabled") not in (None, "off"):
        issues += 1
        print("* Native Ghost comments are enabled. Comments are not in the export and will be lost.")
    if head.strip() or foot.strip():
        issues += 1
        print(f"* Site code injection present (head {len(head)} chars, foot {len(foot)} chars). "
              f"Analytics IDs found: {ga or 'none'}. Review the rest by hand; it will not be copied.")
    if inj:
        issues += 1
        print(f"* Per-post code injection on {len(inj)} posts (not copied): {', '.join(inj[:10])}")
    if no_html:
        issues += 1
        print(f"* {len(no_html)} published posts have no rendered html in the export: {', '.join(no_html[:10])}")
    if suspicious:
        issues += 1
        print(f"* {len(suspicious)} posts contain inline scripts that match the CVE-2026-26980 injection campaign "
              f"(removed on convert). The site was likely compromised; see 'Compromised site' in MIGRATE.md: "
              f"{', '.join(suspicious[:10])}")
    ver = data["meta"].get("version", "")
    if ver and tuple(int(x) for x in re.findall(r"\d+", ver)[:3]) < (6, 19, 1):
        issues += 1
        print(f"* Ghost {ver} is older than 6.19.1 and was exposed to CVE-2026-26980 while it ran. "
              "Rotate Ghost admin passwords and API keys, and check posts for injected content.")
    other_pages = [p["slug"] for p in posts if p["type"] == "page" and p["status"] == "published"]
    if other_pages:
        print(f"* Published pages that will become content/<slug>.md: {', '.join(other_pages)}")
    if not issues:
        print("* Nothing unusual. Plain blog; conversion should be straightforward.")
    return 0


# --- convert -------------------------------------------------------------------
def cmd_convert(args) -> int:
    hugo = args.hugo_dir.resolve()
    if not (hugo / "hugo.toml").exists() and not (hugo / "config.toml").exists() and not (hugo / "hugo.yaml").exists():
        sys.exit(f"{hugo} does not look like a Hugo site (no hugo.toml). Run `hugo new site` first.")
    posts_dir = hugo / "content" / "posts"
    existing = [f for f in posts_dir.glob("*.md") if f.name != "_index.md"] if posts_dir.exists() else []
    if existing and not args.force:
        sys.exit(f"{posts_dir} already has {len(existing)} posts. Pass --force to overwrite them.")

    cleanup = Cleanup(json.loads(args.cleanup_config.read_text()) if args.cleanup_config else None)
    rewrite = Rewriter(args.site_url)
    data = load_export(args.export)
    _, post_tags = public_tags(data)
    meta = {m["post_id"]: m for m in data.get("posts_meta", [])}
    users = {u["id"]: u.get("name") for u in data.get("users", [])}
    post_authors = defaultdict(list)
    for a in sorted(data.get("posts_authors", []), key=lambda x: x.get("sort_order", 0)):
        if a["author_id"] in users:
            post_authors[a["post_id"]].append(users[a["author_id"]])
    multi_author = len({n for v in post_authors.values() for n in v}) > 1
    skip = DEFAULT_SKIP_SLUGS | cleanup.extra_skip | set(args.skip or [])

    if posts_dir.exists():
        shutil.rmtree(posts_dir)
    posts_dir.mkdir(parents=True)
    (posts_dir / "_index.md").write_text(front_matter({"title": "Posts"}))

    images: set[str] = set()
    removed: dict[str, list[tuple[str, str]]] = {}
    old_urls: list[str] = []
    gated_drafts: list[str] = []
    used_tag_slugs: set[str] = set()
    written = 0

    for p in data["posts"]:
        slug = p["slug"]
        if slug in skip:
            continue
        is_page = p["type"] == "page"
        published = p["status"] == "published"
        if not published and not args.include_drafts:
            continue
        gated = p.get("visibility", "public") != "public"

        report: list[tuple[str, str]] = []
        html = clean_html(p.get("html") or "", report, cleanup, args.strip_inline_scripts)
        html = rewrite(html, images)
        if report:
            removed[slug] = report
        body = to_markdown(html)

        date = p.get("published_at") or p["created_at"]
        lastmod = p.get("updated_at")
        if lastmod and cleanup.ignore_updated_after and lastmod >= cleanup.ignore_updated_after:
            lastmod = None
        if lastmod and lastmod[:10] <= (date or "")[:10]:
            lastmod = None
        m = meta.get(p["id"], {})
        cover = None
        if p.get("feature_image"):
            cover = {"image": rewrite(p["feature_image"], images),
                     "alt": m.get("feature_image_alt") or p["title"], "hidden": False}
        tags = post_tags.get(p["id"], [])
        draft = not published or (gated and not args.publish_gated)
        if published and gated and not args.publish_gated:
            gated_drafts.append(slug)

        fm = {
            "title": p["title"],
            "date": date,
            "lastmod": lastmod,
            "slug": None if is_page else slug,
            "url": f"/{slug}/" if is_page else None,
            "draft": draft,
            "author": post_authors.get(p["id"]) if multi_author and not is_page else None,
            "tags": [] if is_page else [t["name"] for t in tags],
            "description": p.get("custom_excerpt") or m.get("meta_description"),
            "cover": cover,
            "canonicalURL": p.get("canonical_url"),
        }
        if is_page:
            fm.update({"ShowReadingTime": False, "ShowPostNavLinks": False, "hidemeta": True})
            out = hugo / "content" / f"{slug}.md"
        else:
            out = posts_dir / f"{slug}.md"
            if not draft:
                used_tag_slugs.update(t["slug"] for t in tags)
        out.write_text(front_matter(fm) + body, encoding="utf-8")
        written += 1
        if not draft:
            old_urls.append(f"/{slug}/")

    old_urls += [f"/tag/{s}/" for s in sorted(used_tag_slugs)]
    old_urls += ["/rss/", "/sitemap.xml"]

    img_problems = []
    for rel in sorted(images):
        msg = fetch_image(rel, hugo / "static" / "images" / rel, rewrite.site, args.images_dir, not args.no_download)
        if msg:
            img_problems.append(msg)

    leftovers = re.compile(r"__GHOST_URL__|/content/images/|[?&]ref=" + re.escape(urllib.parse.urlparse(args.site_url).netloc.removeprefix("www.")))
    residual = []
    for f in (hugo / "content").rglob("*.md"):
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if leftovers.search(line) or (cleanup.residual and cleanup.residual.search(line)):
                residual.append(f"{f.relative_to(hugo)}:{i}: {line[:200]}")

    mig = hugo / "migration"
    mig.mkdir(exist_ok=True)
    (mig / "ghost-urls.txt").write_text("\n".join(old_urls) + "\n")
    n_removed = sum(len(v) for v in removed.values())
    lines = [
        "# Ghost to Hugo conversion report", "",
        f"Generated {datetime.now():%Y-%m-%d %H:%M} from `{Path(args.export).name}`.", "",
        f"- Files written: **{written}**",
        f"- Members-only posts written as drafts: **{len(gated_drafts)}** {', '.join(gated_drafts)}",
        f"- Posts with removed/flagged blocks: **{len(removed)}** ({n_removed} items)",
        f"- Images referenced: **{len(images)}**, problems: **{len(img_problems)}**",
        f"- Leftover Ghost URLs / residual markers: **{len(residual)}**",
        f"- Old URLs to verify after deploy: `migration/ghost-urls.txt` ({len(old_urls)})", "",
    ]
    if residual:
        lines += ["## Leftovers (must fix)", ""] + [f"- `{r}`" for r in residual] + [""]
    if img_problems:
        lines += ["## Image problems", ""] + [f"- {x}" for x in img_problems] + [""]
    if removed:
        lines += ["## Removed or flagged content, by post", "",
                  "Check every `keywords:` entry: those were removed on topic words alone.", ""]
        for slug, items in sorted(removed.items()):
            lines.append(f"### {slug}")
            lines += [f"- **{why}**: {text.replace('|', '/').replace('<', '&lt;')}" for why, text in items]
            lines.append("")
    (mig / "conversion-report.md").write_text("\n".join(lines))

    print(f"wrote {written} files; {len(gated_drafts)} gated->draft; {len(removed)} posts with removed/flagged blocks "
          f"({n_removed}); {len(images)} images ({len(img_problems)} problems); leftovers: {len(residual)}")
    print(f"report: {(mig / 'conversion-report.md')}")
    return 1 if residual else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    inv = sub.add_parser("inventory", help="summarize the export (read-only)")
    inv.add_argument("export")
    inv.set_defaults(func=cmd_inventory)

    cv = sub.add_parser("convert", help="write Hugo content")
    cv.add_argument("export")
    cv.add_argument("--hugo-dir", type=Path, required=True, help="root of the Hugo site (has hugo.toml)")
    cv.add_argument("--site-url", required=True, help="the Ghost site's public URL, e.g. https://example.com")
    cv.add_argument("--images-dir", type=Path, help="copy of Ghost's content/images directory")
    cv.add_argument("--no-download", action="store_true", help="never fetch images from the live site")
    cv.add_argument("--include-drafts", action="store_true", help="also convert Ghost drafts (as draft: true)")
    cv.add_argument("--publish-gated", action="store_true", help="publish members-only/paid posts publicly")
    cv.add_argument("--strip-inline-scripts", action="store_true", help="remove inline <script> blocks from posts")
    cv.add_argument("--cleanup-config", type=Path, help="JSON rules for removing injected/unwanted content")
    cv.add_argument("--skip", nargs="*", help="extra slugs to skip")
    cv.add_argument("--force", action="store_true", help="overwrite existing content/posts")
    cv.set_defaults(func=cmd_convert)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
