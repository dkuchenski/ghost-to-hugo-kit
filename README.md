# ghost-to-hugo-kit

Move a Ghost blog to a static [Hugo](https://gohugo.io) site on [Cloudflare Pages](https://pages.cloudflare.com), with an AI coding agent such as [Claude Code](https://claude.com/claude-code) doing most of the work.

The result: no server to patch, no admin login exposed to the internet, $0/month hosting, and every old URL still works.

The converter can also strip injected spam and scripts from a Ghost site affected by [CVE-2026-26980](https://github.com/TryGhost/Ghost/security/advisories/GHSA-w52v-v783-gw97). That flaw is a SQL injection in Ghost's Content API, fixed in Ghost 6.19.1. In 2026, attackers used it to rewrite posts on hundreds of unpatched Ghost sites.

## What's in the kit

| File | What it does |
|---|---|
| `MIGRATE.md` | Step-by-step playbook for the agent, with stop points where it asks you |
| `CLAUDE.md`, `AGENTS.md` | Tell Claude Code (or another agent) to follow the playbook |
| `tools/ghost_to_hugo.py inventory` | Read-only summary of your export, plus a list of things that won't carry over |
| `tools/ghost_to_hugo.py convert` | Ghost JSON → Hugo Markdown + images, with a review report |
| `tools/verify.py local/remote` | Checks that every old URL works, locally and after deploy |
| `tools/dns_inventory.sh` | Snapshots your DNS so nothing (like email) gets lost when you move nameservers |
| `templates/` | `hugo.toml`, `_redirects` for Ghost's URL patterns, `_headers`, `.gitignore`, search and archive pages |
| `cleanup.example.json` | Rules for stripping injected spam, only if you need them |

## Before you start

You need:

- **Your Ghost JSON export:** Ghost Admin → Settings → Advanced → Import/Export → *Export your content*
- **Your images.** Server access (SSH) if you self-host. Without it (for example on Ghost(Pro)), the converter downloads them from your live site.
- Free **GitHub** and **Cloudflare** accounts
- Access to your **domain registrar**, to change nameservers
- **Claude Code** (or another coding agent), plus `git`, `hugo`, `python3` and optionally the GitHub CLI (`gh`). The agent can install these for you.
- **macOS or Linux.** On Windows, use WSL.

Decide these up front:

- **Members, newsletters, paid subscriptions and native comments don't carry over** to a static site. If your blog depends on them, plan a replacement (a newsletter service, giscus for comments) or stay on Ghost.
- **If your domain also handles email,** the DNS move needs care. The playbook covers it, but know it's there.

## Run it

```bash
git clone https://github.com/dkuchenski/ghost-to-hugo-kit.git
cd ghost-to-hugo-kit
claude
```

Then tell Claude:

> Migrate my Ghost blog to Hugo + Cloudflare Pages.

The agent asks for your site URL, the path to your export, and how you host Ghost.

To skip those questions, give the details up front. Replace each `[bracketed]` part with your own values:

> Migrate my Ghost blog to Hugo + Cloudflare Pages. My blog is [your blog URL], the export is at [path to your Ghost export .json], and I [self-host Ghost with SSH access / use Ghost(Pro)].

The agent inventories your export, asks about anything that won't carry over, builds the site next to the kit, converts your posts, and checks every old URL. It stops before each step that only you can do, such as connecting Cloudflare or changing nameservers, and gives you the exact settings.

## Doing it by hand

Everything works without an agent. Follow `MIGRATE.md` yourself. The short version:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python tools/ghost_to_hugo.py inventory export.json
# hugo new site ../my-site, add PaperMod, copy templates/ (see MIGRATE.md phase 3)
.venv/bin/python tools/ghost_to_hugo.py convert export.json --hugo-dir ../my-site --site-url https://example.com
(cd ../my-site && hugo --gc --minify)
.venv/bin/python tools/verify.py local --hugo-dir ../my-site
```

## What the converter handles

- Uses Ghost's rendered HTML, so it works whether your posts are mobiledoc or lexical
- Keeps code-block languages, tables, iframes, and embeds (YouTube, gists, X/Twitter, CodePen, ...)
- Converts Ghost's image, gallery, bookmark, button, video and audio cards
- Uses original images, not Ghost's resized `size/w*/` or `format/webp/` copies
- Rewrites internal links, `/tag/` → `/tags/`, and strips Ghost's `?ref=yourdomain` tracking
- Removes `<script>` tags from unknown hosts, plus inline loaders matching the CVE-2026-26980 campaign, and reports them
- Members-only posts become drafts unless you choose to publish them
- Writes a report of everything it removed or couldn't do, and fails if Ghost leftovers remain

Limitations: no members, newsletters, comments or theme. Ghost `routes.yaml` collections need a manual mapping.

## License

MIT
