# Ghost → Hugo + Cloudflare Pages: agent playbook

You are helping a person move their Ghost blog to a static Hugo site hosted on Cloudflare Pages.
Work through the phases in order. Each phase ends with a **check**. Do not move on until it passes.
**STOP** marks a point where you must ask the person and wait for an answer.

## Ground rules

- **Never touch the old Ghost site or server** beyond reading from it. It is the rollback plan until the very end.
- **Never change DNS, nameservers, or registrar settings yourself.** Prepare the values and let the person click.
- **Never commit the Ghost export** (`*.ghost.*.json`). It contains user accounts, emails and settings. The template `.gitignore` excludes it.
- Ask before creating a GitHub repo, before pushing, and before deciding whether the repo is public or private.
- Do not print members' emails or other personal data from the export. The tools only report counts.
- Keep every old URL working. Post URLs stay `/<slug>/`. Everything else gets a 301 in `static/_redirects`.
- Work in two folders, side by side: this kit (read-only tools) and the new site repo (`../<site-name>`). Commands below assume the kit folder is named `ghost-to-hugo-kit`; adjust paths if it isn't.
- Some commands never exit on their own (`hugo server`). Run them in the background and stop them when done.

## Phase 0: Gather inputs  **STOP**

Ask the person for anything they haven't already told you. If a value they gave looks like a placeholder copied from the README (square brackets, `example.com`, `my-site`, or both hosting options left in), don't use it. Ask for the real value instead.

1. The site's public URL (e.g. `https://example.com`).
2. The path to the **Ghost JSON export** (Ghost Admin → Settings → Advanced → Import/Export → *Export your content*).
3. Is Ghost **self-hosted** (SSH access to the server) or **Ghost(Pro)**? This decides how images get copied.
4. A name for the new site folder/repo, and whether the GitHub repo should be public or private.
5. Theme: the templates are built for **PaperMod** (search, archive and menus). Use it unless the person insists on another theme. Another theme is possible but means adapting `hugo.toml` and the search/archive pages yourself.
6. **Does the domain also handle email?** (Microsoft 365, Google Workspace, Fastmail, ...) If yes, DNS needs extra care in Phase 7.

Check the local tools and install what's missing (macOS: `brew install hugo git python gh`; Linux: the distro's packages or the Hugo release binary; Windows: use WSL). Hugo must be v0.158 or newer (the current PaperMod requires it):

```bash
hugo version && git --version && python3 --version && gh --version && dig -v
```

`gh` is only needed in Phase 5 (they can also create the GitHub repo in the browser). `dig` is needed in Phase 7.

Set up the kit's Python environment:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

## Phase 1: Inventory the export  **STOP**

```bash
.venv/bin/python tools/ghost_to_hugo.py inventory /path/to/export.json
```

Summarize the output for the person in plain language. Get a decision on each item under "Decisions":

| Finding | What to tell them / ask |
|---|---|
| Members-only or paid posts | These become **drafts** by default. Publishing them makes them free for everyone (`--publish-gated`). Ask which they want. |
| Ghost older than 6.19.1 | Nearly every export shows this. It means the site was exposed to CVE-2026-26980, not that it was hacked. Mention it, and suggest rotating Ghost passwords and API keys. Treat it as a compromise only if other findings point that way. |
| Newsletters / Stripe products | Every Ghost site has a default newsletter, so this alone means nothing. Ask whether they actually have subscribers. If they do: members, subscribers and paid plans **do not move** to a static site. They should export members (Ghost Admin → Members → Export) and pick a newsletter service (Buttondown, Kit, beehiiv, etc.) before shutting Ghost down. If they rely on paid memberships, a static site may not be the right move. Say so. |
| Native comments | Ghost comments are lost. Optional replacement: giscus (GitHub Discussions) or none. |
| Site code injection | Copy the analytics ID into `hugo.toml`. Show them anything else in the code injection and ask whether it is still needed. Unknown scripts may be malicious (Ghost sites do get compromised). |
| Per-post code injection | List the posts. Port by hand only what's still needed. |
| Unknown script hosts | Scripts from hosts that are not well-known embed providers get removed by the converter. If a host looks like spam or an unfamiliar CDN, the site may have been compromised: see "Compromised site" at the end. |
| Published pages | Each becomes `content/<slug>.md` at the same URL. |

## Phase 2: Back up everything from Ghost  **STOP**

Ask the person to collect these. Do the parts you have access to. Skip what doesn't apply (most blogs have no custom redirects or routes).

1. **Images (originals).**
   - Self-hosted: `rsync -av user@server:/var/www/<site>/content/images/ ./ghost-backup/images/` (run `ghost ls` on the server to find the path). Pass `--images-dir ghost-backup/images` to the converter.
   - Ghost(Pro) or no SSH: leave out `--images-dir`. The converter downloads each referenced image from the live site.
2. **Custom redirects:** Ghost Admin → Settings → Labs → *Redirects* → Download. Convert each rule into a line in `static/_redirects` (`/from /to 301`).
3. **Routes** (`routes.yaml`, same Labs page). If it has custom collections or channels, tell the person which URLs those served. Those URLs need redirects or Hugo sections.
4. **Members CSV**, if they have members (see Phase 1).
5. **Themes / site design:** not migrated. The new theme replaces it.

**Check:** the export file and images exist locally, outside the new site's git tree or in a gitignored folder.

## Phase 3: Scaffold the Hugo site

```bash
cd ..   # sibling of this kit
hugo new site <site-name> && cd <site-name>
git init -b main
git submodule add --depth=1 https://github.com/adityatelange/hugo-PaperMod themes/PaperMod
rm -f hugo.toml   # replaced by the template below
cp ../ghost-to-hugo-kit/templates/hugo.toml .
cp ../ghost-to-hugo-kit/templates/gitignore .gitignore
cp -R ../ghost-to-hugo-kit/templates/static/. static/
cp -R ../ghost-to-hugo-kit/templates/content/. content/
```

Fill in every `__PLACEHOLDER__` in `hugo.toml` using the inventory output (title, description, timezone, author, base URL).
Uncomment and set the Google Analytics ID if they had one. Add any custom Ghost redirects to `static/_redirects`.

**Check:** `grep -n __ hugo.toml` returns nothing; `hugo` builds without errors (with no posts yet).

## Phase 4: Convert the content

From the kit folder:

```bash
.venv/bin/python tools/ghost_to_hugo.py convert /path/to/export.json \
  --hugo-dir ../<site-name> --site-url https://example.com \
  [--images-dir ghost-backup/images] [--include-drafts] [--publish-gated]
```

- `--include-drafts` brings unpublished Ghost drafts across as `draft: true`. Ask if they want them.
- Only if the site had injected spam: copy `cleanup.example.json` to `cleanup.json`, fill in the bad domains and keywords, and add `--cleanup-config cleanup.json`.

Read `../<site-name>/migration/conversion-report.md`:
- **Leftovers** must be zero. The command exits non-zero if not. Fix them in the converter or by hand.
- **Image problems:** fix every one (missing file, failed download).
- **Removed / flagged content:** show the person the list. They must confirm that anything removed on keywords alone was really junk. Inline scripts that were kept need a look too.

Then preview. Start the server **in the background** (it never exits):

```bash
cd ../<site-name> && hugo server -D
```

Check, at a minimum: the home page, the 3 most recent posts, the oldest post, one post with code blocks, one with images,
one with an embed (YouTube/gist/tweet), a tag page, `/search/`, `/about/`, and `/index.xml`.
If you have a browser tool, look at them yourself. Otherwise fetch them with `curl -s http://localhost:1313/<path>/` and ask the person to open `http://localhost:1313` and look.
Fix rendering problems in the Markdown (or in the converter, then re-run with `--force`). Stop the server when done.

**Check:**

```bash
cd ../<site-name> && hugo --gc --minify && cd ../ghost-to-hugo-kit
.venv/bin/python tools/verify.py local --hugo-dir ../<site-name>
```

Must print `OK`. A "tag page missing" failure means Hugo named a tag differently from Ghost. Add the explicit redirect it suggests.

## Phase 5: Commit and push  **STOP**

Confirm with the person: repo name, public or private, GitHub account. If `gh auth status` fails, ask them to run `gh auth login` themselves (it's interactive), or to create an empty repo on github.com and give you its URL.

```bash
cd ../<site-name>
git add -A && git status   # make sure no *.ghost.*.json or ghost-backup/ is staged
git commit -m "Migrate from Ghost to Hugo"
gh repo create <name> --private --source . --push   # or --public, as they chose
# without gh: git remote add origin <url> && git push -u origin main
```

## Phase 6: Cloudflare Pages  **STOP** (the person does the clicks)

Give them these exact settings. Cloudflare dashboard → Workers & Pages → Create → choose the **Pages** tab (not Workers) → **Import an existing Git repository** → pick the repo:

- Production branch: `main`
- Framework preset: **Hugo**
- Build command: `hugo --gc --minify`
- Build output directory: `public`
- Environment variables: `HUGO_VERSION` = the exact version from `hugo version` (e.g. `0.170.1`), `HUGO_ENV` = `production`

When they give you the `*.pages.dev` URL:

```bash
.venv/bin/python tools/verify.py remote --hugo-dir ../<site-name> --base-url https://<project>.pages.dev
```

**Check:** prints `OK`. Common failures: a wrong `HUGO_VERSION` (the theme needs a recent Hugo), or the theme submodule not checked out (make sure `.gitmodules` is committed).

## Phase 7: DNS cutover  **STOP** (the person does the clicks)

Snapshot DNS first, from the kit folder:

```bash
tools/dns_inventory.sh example.com > ../<site-name>/migration/dns-before.txt
```

Add any subdomains the person knows about as extra arguments. Show them anything in the snapshot that looks wrong (for example, email in use but no DKIM records). Then explain the plan, in this order:

1. If the domain's nameservers are **already Cloudflare** (the snapshot's first lines say so), skip to step 5.
2. Cloudflare → *Add a domain* → Free plan. Cloudflare scans and imports records.
3. **Compare Cloudflare's imported list against `dns-before.txt` line by line.** Add anything missing, **especially MX, SPF/TXT, DKIM (`*._domainkey`), DMARC, and autodiscover**. Set mail-related records to **DNS only** (grey cloud). Leave the apex and `www` records pointing at Ghost for now, so the old site keeps working during the switch.
4. At the registrar, switch the nameservers to the two Cloudflare gives them. Wait until Cloudflare shows the domain as **Active**.
5. Delete the apex and `www` A/AAAA/CNAME records that point at the Ghost server, then right away: Pages project → Custom domains → add `example.com` and `www.example.com`. Pages creates the new records itself.
6. Add a Redirect Rule `www` → apex (or the reverse, matching their old canonical host).

After propagation (minutes to hours), run the checks again against the real domain:

```bash
.venv/bin/python tools/verify.py remote --hugo-dir ../<site-name> --base-url https://example.com
tools/dns_inventory.sh example.com | diff ../<site-name>/migration/dns-before.txt -
```

The DNS diff should show only the web records you meant to change. If the domain has email, ask the person to send and receive a test email.

## Phase 8: After cutover

- Google Search Console: submit `https://example.com/sitemap.xml`. Watch for crawl errors over the next week.
- Analytics: confirm hits in real time.
- Newsletter: if they moved subscribers, they should send a short "we moved" email from the new service.
- **About a week later:** stop (don't delete) the old Ghost server or cancel Ghost(Pro). Keep a final backup or snapshot for a few months. Remind the person to rotate any credentials or API keys that lived on that server.
- Writing from now on: `hugo new posts/my-post.md`, `hugo server -D`, set `draft: false`, `git push`. Pages rebuilds in about 30 seconds.

## Compromised site

Ghost before 6.19.1 is vulnerable to **CVE-2026-26980**, an unauthenticated SQL injection in the Content API ([advisory](https://github.com/TryGhost/Ghost/security/advisories/GHSA-w52v-v783-gw97)). From May 2026, attackers used it to steal Admin API keys and rewrite posts on hundreds of sites. They added script loaders at the bottom of posts (strings like `ghost_once_footer_`, `sj.ssc/ipa/`, or `atob(` together with `appendChild`) that lead readers to fake CAPTCHA "ClickFix" pages. Other compromises add spam paragraphs and links to unrelated shops. The inventory flags Ghost versions older than 6.19.1 and posts with matching scripts.

If the inventory or report shows any of this, or scripts from unknown CDNs, or paragraphs about unrelated topics (spam often uses costumes, jerseys, casinos or pharmacy terms):

1. Tell the person right away, with the evidence. Updating Ghost does not remove content that was already injected. Suggest they change the Ghost admin passwords, rotate the Admin and Content API keys, remove unknown staff users and integrations, and keep a backup or snapshot of the server for forensics.
2. Look for an older, clean export or backup from before the injection. If one exists, converting it is better than cleaning.
3. Otherwise, rely on the converter: it removes scripts from unknown hosts and inline loaders that match the campaign. For spam text, build a `cleanup.json` from the evidence and re-run with `--cleanup-config`. The person must review every removal in the report.
4. Use `ignore_updated_at_after` in `cleanup.json` so `lastmod` dates don't show the attacker's edits as the author's updates.
5. Migrating to a static site removes the attack surface going forward. Shut down the old Ghost server soon after cutover.
