# politewatch

Phone alerts when a web page changes, respecting each site's robots.txt.

![politewatch demo: refuses a page robots.txt forbids, watches one it allows](docs/demo.gif)

Real output, recorded 2026-11-23.

politewatch is a small command-line tool. You list pages in a text file, it checks them every 5 minutes (or slower, if you like), and it sends a push notification to your phone (through [ntfy](https://ntfy.sh/), Telegram, Discord or Slack) when something changes. It runs on your own PC or server, needs Python 3.10 or newer, and needs no account.

- With an AI coding agent: [install the skill](#install-the-skill) and tell the agent what to watch.
- Without one: go to [Install](#install) and [Quick start](#quick-start).

## Tell an agent what to watch

> User: Tell me when https://www.python.org/downloads/ gets a new Python release.
>
> Agent: I checked robots.txt for python.org and it allows downloads. Before I set up the watch: some sites' terms forbid automated access even where robots.txt allows it. Have you checked python.org's terms of use?
>
> User: Yes, that's fine.
>
> Agent: I'll watch the page every 5 minutes and alert your phone when the version changes. Writing this to `watches.yml` and running a dry-run now.

### Install the skill

Install the politewatch skill for any AI coding agent in two commands:

```bash
pip install politewatch
politewatch install-skill
```

For project-level installation, pass `--project`: `politewatch install-skill --project`.

#### Claude Code plugin

```
/plugin marketplace add Zune2004/politewatch
/plugin install politewatch@politewatch
```

#### Other installers

```bash
npx skills add Zune2004/politewatch
gh skill install Zune2004/politewatch politewatch
```

#### Manual copy paths

Copy the `skills/politewatch` folder to your agent's skills directory:

| Agent | User-level path | Project-level path |
|---|---|---|
| Claude Code | `~/.claude/skills/politewatch` | `.claude/skills/politewatch` |
| OpenAI Codex CLI | `~/.agents/skills/politewatch` | `.agents/skills/politewatch` |
| Gemini CLI | `~/.agents/skills/politewatch` | `.agents/skills/politewatch` |
| GitHub Copilot CLI | `~/.agents/skills/politewatch` | `.github/skills/politewatch` |
| Cursor | `~/.agents/skills/politewatch` | `.agents/skills/politewatch` |
| opencode | `~/.agents/skills/politewatch` | `.opencode/skills/politewatch` |
| Kilo Code | `~/.agents/skills/politewatch` | `.kilo/skills/politewatch` |
| Cline | `~/.agents/skills/politewatch` | `.agents/skills/politewatch` |
| Amp | `~/.agents/skills/politewatch` | `.agents/skills/politewatch` |
| Goose | `~/.agents/skills/politewatch` | `.agents/skills/politewatch` |

#### Aider (no skills)

In `.aider.conf.yml`:

```yaml
read: [skills/politewatch/SKILL.md]
```

`install-skill` changes nothing if an older, different copy is already there; add `--force` to replace it after an upgrade, or `--dry-run` to see the folders first.

## Plays by the rules

politewatch only notifies. It never buys, books, logs in, or fills forms.

- It obeys `robots.txt` (RFC 9309) with `*` and `$` wildcards. Blank lines inside groups and percent-encoding are handled. Rules match the path as sent, including `;params`. Rules past the first 500 KiB of a `robots.txt` file are ignored, as RFC 9309 allows.
- It refuses disallowed pages, including every redirect hop in both plain and browser mode.
- In browser mode, every request (including the page itself, redirect hops, scripts, XHR, and frames) is checked against `robots.txt` before it is made, and service workers are blocked. A redirect of a POST, or of a request with an `Authorization` header to another host, is not followed. It makes one plain pre-check first to check redirects and headers; a 4xx or 5xx on the pre-check backs off before the browser starts.
- In plain mode, it saves each page's `ETag` and `Last-Modified` headers and sends conditional requests (`If-None-Match` / `If-Modified-Since`) so `304 Not Modified` responses skip re-downloading; it still makes a full request at least once every 24 hours.
- It checks one site at most once every 5 minutes (to within a second), or once per `Crawl-delay` if that is larger. All watches on a site share this, and so do `run`, `--dry-run` and `check-url`. One check can take more than one request: `robots.txt` (once a day per scheme, host and port), a redirect inside the site, and in browser mode a plain pre-check plus the scripts and data the page itself loads. A redirect to another site counts as a check of that site too. While it waits, it prints `waiting (site pacing, try again in N s)` or `waiting (back-off, try again in N s)`.
- It sends an honest User-Agent: `politewatch/0.2 (+https://github.com/Zune2004/politewatch)`.
- A `robots.txt` response of 401 or 403 means "stay away" (stricter than RFC 9309, on purpose); politewatch stays away and retries after 10 minutes, doubling up to 24 hours (longer if `Retry-After` asks, up to 7 days). A 429 or any 5xx also waits 10 minutes, doubling up to 6 hours (or longer if `Retry-After` says so). A network error means "try again in 10 minutes". Other 4xx responses mean "no rules".
- It backs off on 403, 429, and 503 responses and on challenge pages (titles like "Just a moment", "Attention Required", or "captcha") in both plain and browser mode, doubling the pause from 10 minutes up to 6 hours. A site's own `Retry-After` header is honoured in full, up to 7 days, on any error response. In browser mode, a page's own scripts do not reach a site that is in back-off either. It never tries to get past a CAPTCHA, Cloudflare check, or login.

robots.txt is not the whole story: some sites' terms of use forbid automated access even where robots.txt allows it. Read the terms of a site before you watch it. You are responsible for what you watch.

If you own the site or have the owner's written permission, add `i_have_permission` to the watch. This applies to the watch's own host only; other hosts are checked and paced normally. It skips `robots.txt` and the 5-minute gap on that host, with a 30-second floor. Back-off still applies.

## What it is good for

- A new item in a list, such as a job, a release or a blog post: `new_links`. Each alert carries the exact link.
- Something back in stock, on a site whose terms allow monitoring (many shops' terms do not): `alert_when_appears: 'in stock'`.
- A page that announces a date or a status: no extra key (you get the changed lines), or `alert_when_appears`.
- Your own site's status page, checked more often with `i_have_permission`.

It reads web pages. It does not read RSS feeds, PDFs or pages behind a login.

## When to use something else

- [changedetection.io](https://changedetection.io/): self-hosted with a web UI and visual selector.
- [Distill](https://distill.io/) or [Visualping](https://visualping.io/): hosted cloud monitors with point-and-click selection for non-technical users.
- [urlwatch](https://github.com/thp/urlwatch): mature CLI with many filters and reporters (including built-in ntfy).

politewatch is for users and agents who want polite, guarded monitoring: the rules guard is on by default, `new_links` puts the exact link in each alert, and the agent skill in `skills/` sets up watches from plain descriptions.

## Install

You need Python 3.10 or newer.

```
pip install politewatch
```

If your terminal then says `politewatch` is not found, Python's scripts folder is not on your PATH. Use `python -m politewatch` instead; it does the same. If that says `No module named politewatch`, the install did not finish or went to another Python: run `python -m pip install politewatch` and try again. The same command repairs an install that is `not complete`.

Only for pages that need JavaScript (`browser: true`), also install the browser part:

```
pip install "politewatch[browser]"
python -m playwright install chromium
```

## Quick start

Make a folder for your watches and run every command in it. politewatch reads `watches.yml` and `.env` from the current folder and keeps its memory in `state/`.

1. **Set up your phone.** Install the [ntfy](https://ntfy.sh/) app and subscribe to a topic. Pick a long random name: anyone who knows it can read your notifications. Put it in a file called `.env`:

   ```
   NTFY_TOPIC=your-long-random-topic
   ```

   Run `politewatch test-notify`. Your phone should get a test alert.

2. **Look at the page the way politewatch sees it:**

   ```
   politewatch check-url https://www.python.org/downloads/ --selector ".download-for-current-os"
   ```

   This prints the robots.txt verdict and the first 40 lines of text. `--selector` is optional; it keeps only one part of the page. The page is cached for 10 minutes, so you can try other selectors at once without a new request.

3. **Write `watches.yml`:**

```yaml
watches:
  - name: python-downloads
    url: "https://www.python.org/downloads/"
    selector: ".download-for-current-os"
```

4. **Start it:**

   ```
   politewatch run --every 300
   ```

   The first check saves a baseline and sends nothing. If you ran `check-url` on that same URL (with the same `--browser` setting) within the last 10 minutes, a new watch takes its baseline from the `check-url` cache right away with no new request. After that you get an alert when the text changes. Stop it with Ctrl+C.

If you see `waiting (site pacing, try again in N s)` for an existing watch or another page on the same site, nothing is wrong: politewatch leaves 5 minutes between requests to a site. Leave it running, or come back after that time.

`politewatch run --dry-run` prints alerts instead of sending them and does not save a baseline. Before the first real `run` it can only show that the page is readable; afterwards it shows what would be sent. With watches on different pages of one site, a dry run checks only the first; use `--only NAME` to pick another.

## watches.yml reference

The top level must be a mapping with a `watches` list. Each watch is a mapping.

| key | type | default | limits |
| --- | --- | --- | --- |
| `name` | string | required | non-empty and unique |
| `url` | string | required | must start with `http://` or `https://` |
| `selector` | string | none | CSS selector for the part to read |
| `browser` | bool | `false` | render with Playwright |
| `alert_when_appears` | regex string | none | alert when the regex appears in the text |
| `alert_when_gone` | regex string | none | alert when the regex disappears from the text |
| `ignore` | list of regex strings | `[]` | matched text is removed before comparing |
| `new_links` | regex string | none | alert on each new link whose text or URL matches; text changes are then ignored |
| `every` | int (seconds) | `300` | at least `300`, or `30` with `i_have_permission` |
| `priority` | int | `4` | `1` to `5` |
| `i_have_permission` | string | none | who allowed it and when; skips robots.txt and uses the 30-second floor |

Errors name the key that is wrong. Unknown top-level keys and unknown keys in a watch are errors. A missing or empty `name`, a duplicate name, a `url` that does not start with `http://` or `https://`, a non-list `ignore`, a `browser` that is not `true` or `false`, and a `priority` outside `1` to `5` are errors too. Syntax errors in a CSS `selector` or in regex strings (`ignore`, `alert_when_appears`, `alert_when_gone`, `new_links`) are reported as configuration errors naming the watch and the bad pattern.

How the keys behave:

- With no `alert_...` or `new_links` key, every change in the text is an alert.
- `alert_when_appears` alerts when the text was missing at the last check and is there now. If it is already there at the first check, you get no alert until it goes away and comes back; `run` tells you so when it saves the baseline. `'in stock'` also matches "not in stock", so look at the page text first.
- `alert_when_gone` is the opposite: there at the last check, missing now.
- Regexes ignore upper and lower case. A space also matches a line break, so `'in stock'` finds "in **stock**".
- `new_links` cannot be combined with `alert_when_appears` or `alert_when_gone`; use two watches.
- If you change the `url`, `selector`, `new_links` or `browser` of a watch, it saves a new baseline and does not alert for the edit. The watch is recognised by its `name`; a renamed watch starts again.

Put regexes in single quotes in YAML:

```yaml
alert_when_appears: '3\.\d+'
```

In double quotes, `\.` is a YAML error.

## Keeping it running

### Windows

Run at logon with Task Scheduler. Save this as `politewatch.cmd` in your watches folder:

```bat
@echo off
cd /d "%~dp0"
politewatch run --every 300 --log state\politewatch.log
```

Create a logon task (replace the path):

```
schtasks /Create /SC ONLOGON /TN politewatch /TR "C:\path\to\politewatch.cmd" /RL LIMITED
```

If this says "Access is denied", run it from an administrator prompt, or open Task Scheduler and add a task that runs `politewatch.cmd` at logon. `--log` creates the log file and its folder; with it, nothing is printed on the screen.

### Linux and macOS

cron, every 5 minutes (use the full path that `which politewatch` prints):

```
*/5 * * * * cd /path/to/watches && /usr/local/bin/politewatch run --log state/politewatch.log
```

cron can start a second early, and then a round prints `waiting` and the next one checks.

Or a systemd user service. Save this as `~/.config/systemd/user/politewatch.service`:

```ini
[Unit]
Description=politewatch

[Service]
WorkingDirectory=/path/to/watches
ExecStart=/usr/local/bin/politewatch run --every 300 --log state/politewatch.log
Restart=on-failure

[Install]
WantedBy=default.target
```

Then:

```
systemctl --user daemon-reload
systemctl --user enable --now politewatch
```

### GitHub Actions

Running politewatch on GitHub Actions is possible but at your own risk. GitHub's terms for Actions do not allow runners to be used for work unrelated to the repository's software project; a personal page watch may count as that. Private repositories get 2,000 free minutes a month, and every-5-minutes checks use them up in about a week. In addition, the state file must be committed back after every run, including when the run exits 1.

## Notifications

ntfy:

- `NTFY_TOPIC` (required for ntfy)
- `NTFY_SERVER` (default `https://ntfy.sh`)
- `NTFY_TOKEN` (optional; sent as a Bearer token)

Telegram:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

Discord, Slack or your own server:

- `WEBHOOK_URL`: a Discord or Slack incoming webhook address. Any other address gets a JSON POST with `title`, `message`, `url` and `priority`. Treat the address as a secret: anyone who has it can post there.

Set one or more. politewatch sends to every channel that is configured. If none is configured, it reports an error. Real environment variables win over `.env`. The `.env` file is read from the current folder: one `NAME=value` per line. Keep it out of git.

If an alert cannot be sent, politewatch prints `ALERT NOT SENT` and tries again at the next check (only "Watch OK again" is not repeated). A very long alert is cut and says `message cut`; open the page for the rest.

## Commands and exit codes

| command | what it does | exit codes |
| --- | --- | --- |
| `politewatch --version` | print the version | 0 |
| `politewatch run` | check every watch once | 0 no watch failed, 1 a watch failed, 2 config error |
| `politewatch run --only NAME` | check one watch | same |
| `politewatch run --dry-run` | print alerts; send nothing, save pacing | same |
| `politewatch run --every SECONDS` | loop; at least 30 seconds. Each watch still keeps its own `every` | runs until Ctrl+C (130); 2 if `watches.yml` is wrong at the start. A later mistake in the file is printed and the loop goes on |
| `politewatch run --log PATH` | append output to a file | same |
| `politewatch run --watches PATH` | use another watches file (default `watches.yml`) | same |
| `politewatch run --state PATH` | use another state file (default `state/state.json`) | same |
| `politewatch check-url URL` | show the robots verdict and page text (saves only pacing and a 10-minute page cache) | 0 shown, waiting or disallowed by robots.txt; 1 the site or its robots.txt could not be read, or the selector matched nothing; 2 bad URL or selector |
| `politewatch check-url URL --selector CSS` | show only the matching part | same |
| `politewatch check-url URL --browser` | render with Playwright first | same |
| `politewatch check-url URL --state PATH` | use another state file (default `state/state.json`) | same |
| `politewatch test-notify` | send one test notification | 0 success, 1 failure |
| `politewatch install-skill` | copy the agent skill to your home folder (`--project`, `--dry-run`, `--force`) | 0 success, 1 a different copy exists |

With no command, politewatch prints help and exits 0.

## Limits to know

- It does not log in, fill forms, buy or book, and it does not get past CAPTCHAs or Cloudflare checks. A challenge page (title with "Just a moment", "Attention Required" or "captcha") makes it back off.
- Without `browser: true` it reads the HTML the server sends and runs no JavaScript. If `check-url` finds no text, try `check-url URL --browser`.
- With `browser: true` it renders in headless Chromium, skips images, media and fonts, and waits for the selector or for the page to settle.
- It compares text, not pixels. `script`, `style`, `noscript`, `template` and `svg` are removed, and whitespace is collapsed.
- It compares the first 1,000,000 characters of a page and says so when a page is longer.
- Watches on different pages of one site take turns: two pages are each checked about every 10 minutes, three every 15. Watches on the same `url` share one request, so they do not slow each other down (browser watches must also have the same `selector`).
- Three failed checks in a row send one "Watch broken" alert. A later success sends "Watch OK again". One failing watch does not stop the others.
- A robots.txt refusal sends one alert. politewatch does not fetch the page while the rule stands.
- A corrupt state file is renamed `*.corrupt-<timestamp>` and a fresh one is started, so every watch saves a new baseline.
- Run one politewatch per folder. Two at the same time overwrite each other's state.
- ntfy, Telegram and one webhook (Discord, Slack or your own) are the only channels.
- There are no proxy or login settings. Without `browser: true`, the usual `HTTP_PROXY` and `HTTPS_PROXY` environment variables work.

## Licence

MIT. See [LICENSE](https://github.com/Zune2004/politewatch/blob/main/LICENSE).

## Upgrading

`pip install --upgrade politewatch`, then `politewatch install-skill --force` if you use the skill. Your `watches.yml`, `.env` and `state/` keep working. What changed is listed under [Releases](https://github.com/Zune2004/politewatch/releases).

## Development

```
git clone https://github.com/Zune2004/politewatch
cd politewatch
pip install -e . pytest
python checks.py
```

`checks.py` runs the project checks and all tests. The tests need no network and no browser. Found a bug? [Open an issue](https://github.com/Zune2004/politewatch/issues) with the `check-url` output.
