# politewatch

Phone alerts when a web page changes, respecting each site's robots.txt.

![politewatch demo: refuses a page robots.txt forbids, watches one it allows](docs/demo.gif)

Real output, recorded 2026-11-23.

## Tell an agent what to watch

> User: Tell me when https://www.python.org/downloads/ gets a new Python release.
>
> Agent: I checked robots.txt for python.org and it allows downloads. Before I set up the watch: some sites' terms forbid automated access even where robots.txt allows it. Have you checked python.org's terms of use?
>
> User: Yes, that's fine.
>
> Agent: I'll watch the page every 5 minutes and alert your phone when the version changes. Writing this to `watches.yml` and running a dry-run now.

### Install the skill

Install the politewatch skill for any AI coding agent in one command:

```bash
pip install politewatch && politewatch install-skill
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

Without an AI agent, you can use politewatch as a plain CLI tool on your PC or server.

## Plays by the rules

politewatch only notifies. It never buys, books, logs in, or fills forms.

- It obeys `robots.txt` (RFC 9309) with `*` and `$` wildcards. Blank lines inside groups and percent-encoding are handled. Rules match the path as sent, including `;params`. Rules past the first 500 KiB of a `robots.txt` file are ignored, as RFC 9309 allows.
- It refuses disallowed pages, including every redirect hop in both plain and browser mode.
- In browser mode, every request (including the page itself, redirect hops, scripts, XHR, and frames) is checked against `robots.txt` before it is made, and service workers are blocked. It makes one plain pre-check first to check redirects and headers; a 4xx or 5xx on the pre-check backs off before the browser starts.
- It waits at least 5 minutes between requests to one site (to within a second), or the site's `Crawl-delay` if that is larger. Every request, including each redirect hop and the browser pre-check, counts toward that host's 5-minute pacing. Pacing applies to `politewatch run`, `--dry-run`, and `check-url`. When waiting, `run` prints `waiting (site pacing, try again in N s)` or `waiting (back-off, try again in N s)`.
- It sends an honest User-Agent: `politewatch/0.1 (+https://github.com/Zune2004/politewatch)`.
- A `robots.txt` response of 401 or 403 means "stay away" (stricter than RFC 9309, on purpose); politewatch stays away and retries after 10 minutes, doubling up to 24 hours. A 429, 5xx, or network error means "try again in 10 minutes". Other 4xx responses mean "no rules".
- It backs off on 403, 429, and 503 responses and on challenge pages (titles like "Just a moment", "Attention Required", or "captcha") in both plain and browser mode, doubling the pause from 10 minutes up to 6 hours. A site's own `Retry-After` header is honoured in full, up to 7 days. It never tries to get past a CAPTCHA, Cloudflare check, or login.
- Output is safe on Windows when piped (no encoding crash).

robots.txt is not the whole story: some sites' terms of use forbid automated access even where robots.txt allows it. Read the terms of a site before you watch it. You are responsible for what you watch.

If you own the site or have the owner's written permission, add `i_have_permission` to the watch. This applies to the watch's own host only; other hosts are checked and paced normally. It skips `robots.txt` and the 5-minute gap on that host, with a 30-second floor. Back-off still applies.

## What it is good for

- Something back in stock, on a site whose terms allow monitoring (many shops' terms do not): `alert_when_appears: 'in stock'`.
- A new item in a list, such as a job or a blog post: `new_links`; each alert carries the exact link.
- A page that announces a date or a status: plain text diff, or `alert_when_appears`.
- Your own site's status page, checked more often with `i_have_permission`.
- A changelog or news page: `new_links` for new entries.

## When to use something else

- [changedetection.io](https://changedetection.io/): self-hosted with a web UI and visual selector.
- [Distill](https://distill.io/) or [Visualping](https://visualping.io/): hosted cloud monitors with point-and-click selection for non-technical users.
- [urlwatch](https://github.com/thp/urlwatch): mature CLI with many filters and reporters (including built-in ntfy).

politewatch is for users and agents who want polite, guarded monitoring: the rules guard is on by default, `new_links` puts the exact link in each alert, and the agent skill in `skills/` sets up watches from plain descriptions.

## Install

```
pip install politewatch
```


Browser watches need the optional extra and a Chromium download:

```
pip install "politewatch[browser]"
python -m playwright install chromium
```

## Quick start

1. Install the [ntfy](https://ntfy.sh/) app and subscribe to a topic. Pick a long random topic: anyone who knows it can read your notifications.
2. Put `NTFY_TOPIC=...` in a `.env` file in the folder where you run politewatch. Run `politewatch test-notify`; your phone should get a test alert.
3. Check the page and the robots verdict: `politewatch check-url https://www.python.org/downloads/` (saves only pacing and a 10-minute page cache). Add `--selector ".download-for-current-os"` to test a selector. Repeated `check-url` calls on the same URL within 10 minutes reuse a cached copy, so you can test selectors without extra network requests. You can pass `--state PATH` to specify the state file.
4. Add a watch to `watches.yml`:

```yaml
watches:
  - name: python-downloads
    url: "https://www.python.org/downloads/"
    selector: ".download-for-current-os"
    every: 300
```

5. Try it: `politewatch run --dry-run` prints what it would send and saves host contact pacing. After `check-url`, the same site is paced, so `run --dry-run` may print `waiting (site pacing, try again in N s)`; wait that long. Then `politewatch run` saves a baseline. Later runs alert on a real change.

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

`new_links` cannot be combined with `alert_when_appears` or `alert_when_gone`; the error tells you to use two watches.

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

Or open Task Scheduler and add a task that runs `politewatch.cmd` at logon. `--log` creates the log file and its folder.

### Linux and macOS

cron, every 5 minutes:

```
*/5 * * * * cd /path/to/watches && /usr/local/bin/politewatch run --log state/politewatch.log
```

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

Set one or both. politewatch sends to every channel that is configured. If none is configured, it reports an error. Real environment variables win over `.env`. The `.env` file is read from the current working directory, for local runs.

## Commands and exit codes

| command | what it does | exit codes |
| --- | --- | --- |
| `politewatch --version` | print the version | 0 |
| `politewatch run` | check every watch once | 0 no watch failed, 1 a watch failed, 2 config error |
| `politewatch run --only NAME` | check one watch | same |
| `politewatch run --dry-run` | print alerts; send nothing, save pacing | same |
| `politewatch run --every SECONDS` | loop; at least 30 seconds | same, in a loop |
| `politewatch run --log PATH` | append output to a file | same |
| `politewatch run --watches PATH` | use another watches file (default `watches.yml`) | same |
| `politewatch run --state PATH` | use another state file (default `state/state.json`) | same |
| `politewatch check-url URL` | show the robots verdict and page text (saves only pacing and a 10-minute page cache) | 0 shown or robots-disallowed, 1 fetch or extract error |
| `politewatch check-url URL --selector CSS` | show only the matching part | same |
| `politewatch check-url URL --browser` | render with Playwright first | same |
| `politewatch check-url URL --state PATH` | use another state file (default `state/state.json`) | same |
| `politewatch test-notify` | send one test notification | 0 success, 1 failure |

With no command, politewatch prints help and exits 0.

## Limits to know

- It does not log in, fill forms, buy or book.
- Without `browser: true`, it reads the HTML the server sends. It does not run JavaScript. Challenge pages cause back-off in plain and browser mode.
- With `browser: true`, it renders in headless Chromium, skips images, media and fonts, and waits for the selector or for the page to settle. Every request (including the page itself, redirect hops, and sub-requests) is checked against `robots.txt` before it is made, and service workers are blocked. A 4xx or 5xx on the plain pre-check backs off before the browser starts.
- Challenge pages (titles containing "Just a moment", "Attention Required", or "captcha") are not solved; they cause back-off in both plain and browser mode. It does not get past CAPTCHAs, Cloudflare checks or logins.
- It compares text, not pixels. `script`, `style`, `noscript`, `template` and `svg` are removed, and whitespace is collapsed.
- The first run saves a baseline and sends no alert.
- Three failed checks in a row send a "Watch broken" alert. A later success sends "Watch OK again".
- One watch crashing does not stop the others; unhandled errors are logged and remaining watches are checked.
- A corrupt state file is renamed `*.corrupt-<timestamp>` and a fresh state started.
- A robots.txt refusal sends one alert and is remembered. It does not fetch the page while the rule stands.
- robots.txt rules match the path as sent, including `;params`.
- If robots.txt is unavailable (429, 5xx or a network error), politewatch stays away, retries after 10 minutes, and counts the check as a failure.
- A robots.txt response of 401 or 403 means the site refuses automated access; politewatch stays away and retries after 10 minutes, doubling up to 24 hours.
- Rules past the first 500 KiB of a robots.txt file are ignored.
- Pacing is per host: every request, including each redirect hop and the browser pre-check, counts toward that host's 5-minute pacing. Two watches on the same site alternate.
- `i_have_permission` covers requests to the watch's own host only; other hosts are checked and paced normally.
- When waiting, `run` prints `waiting (site pacing, try again in N s)` or `waiting (back-off, try again in N s)`.
- Output is safe on Windows when piped (no encoding crash).
- State stores up to 50,000 characters of text per watch.
- ntfy and Telegram are the only channels.
- No proxy or authentication settings.
- Browser watches need Playwright and Chromium.

## Licence

MIT. See [LICENSE](https://github.com/Zune2004/politewatch/blob/main/LICENSE).

## Development

`python checks.py` runs the checks and tests.

