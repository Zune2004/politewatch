---
name: politewatch
description: >
  Set up politewatch watches and alerts, or check a page (saves only pacing and a 10-minute page cache).
  politewatch watches web pages and sends an alert (ntfy, Telegram, Discord, Slack or a webhook) when the page changes,
  and it keeps to each site's rules (robots.txt with wildcards, 5 min per site, honest User-Agent,
  back-off, never logs in or gets past a CAPTCHA). Use it when a user says "alert me / notify me / ping me /
  tell me when ... changes, is back in stock, goes on sale, a new ... is posted, a page updates". It never
  suggests workarounds around a site's robots.txt or terms. A watch can state `i_have_permission` only when
  the user says they own the site or have the owner's written permission.
---

# politewatch

politewatch is a command-line tool that watches pages and alerts the user's phone. This skill sets up a watch for the user without breaking any site's rules.

**Never delete, move or swap the state file, and never pass a fresh `--state`, to get past `waiting (site pacing)` or back-off; wait the printed time, or schedule the run.**

## a. Version check

Run:

```bash
politewatch --version
```

If the command is missing or fails, tell the user:

> politewatch is not installed. You can install it with `pip install politewatch`. Do you want me to run that install now?

Only install after the user says yes.

## b. Pick the page and check robots.txt

Find the exact page URL with the user. Then run:

```bash
politewatch check-url <url>
```

Read the output:

- If `robots.txt: disallowed`, stop. Tell the user the site asks automated tools not to read that page, quote the exact rule line from the output, and suggest the site's own options: its alert/notify button, newsletter, RSS feed, official API, or app notifications. Never suggest a workaround.
- If robots.txt answers HTTP 401 or 403, the site refuses automated access. Stop.
- If `robots.txt: unavailable`, the site could not be reached. Check the URL for a typo first; otherwise try again later. This is not a refusal.
- Only if the user says they own the site or have the owner's **written** permission, add `i_have_permission: "<who, when>"` to the watch. Note that permission applies to the watch's own host only. Otherwise do not proceed for that page.

## c. Remind the user once, briefly

Saying this once is enough:

> Some sites' terms forbid automated access even where robots.txt allows it. For well-known shops and ticket sites, their terms usually forbid it. Have you checked the site's terms of service?

If the user has not checked the terms, or the terms forbid automated access or monitoring, do **not** set up the watch; say so and suggest the site's own alerts (such as a newsletter, RSS feed, official API, or app notifications). Do not repeat this question on every watch.

## d. Pick the watch type

- `"in stock" / "sold out" / "available"` → `alert_when_appears` or `alert_when_gone`, with the words as a regex in single quotes.
- `"a new item in a list / a new post / a new product"` → `new_links`: a regex (single quotes) on the link text or URL, e.g. `new_links: 'python 3\.\d+'`. Each alert carries the new link.
- `"just this part of the page"` → a `selector`. Use `politewatch check-url <url> --selector "<css>"` to test it first; prefer stable ids/classes over long paths. Repeated `check-url` calls on the same URL within 10 minutes reuse a cached copy and make no new network request, so you can tune selectors quickly.
- Everything else → plain diff of the page text (no special key).

Use `browser: true` only when `check-url` shows the text is missing without a browser. If you need a browser for testing, run `politewatch check-url <url> --browser` first (it is a new request, so it may print `waiting`; wait that long), then add `browser: true` to the watch.

## e. Write the watch to `watches.yml`

Create or append to `watches.yml`. If the file does not exist yet, start it with:

```yaml
watches:
  - name: sample-product
    url: "https://your-site.example/product"
    # ... chosen keys ...
```

Every watch needs a unique `name` and a `url` starting with `http://` or `https://`. Write regexes in single quotes. Set `every` to 300 seconds or more (30 only with `i_have_permission`).

Some keys (`alert_when_appears`, `alert_when_gone`, `new_links`, `selector`, `browser`, `ignore`, `priority`) are described in detail in `reference.md`. Use that file when the user asks about a specific key.

Show the user the YAML before continuing.

## f. Dry-run the watch

Run:

```bash
politewatch run --only "<name>" --dry-run
```

Read the output. If the dry-run says waiting, tell the user the time and come back, do not retry sooner. If the output says the text is `already on the page` (or, for `alert_when_gone`, `not on the page`), the watch would not alert yet: check that the regex matches only what the user means. If the watch failed, fix the YAML and run the dry-run again. Do not skip this step.

## g. Notifications

If `politewatch test-notify` fails, walk the user through ntfy setup:

- Add `NTFY_TOPIC=<topic>` to the project `.env`.
- Use a long random topic. Anyone who knows the topic can read the notifications, so treat it like a shared inbox.
- Never print or repeat the topic or any token back to the user or into a shared channel.

Telegram (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) and Discord, Slack or any webhook (`WEBHOOK_URL`) are other options; follow the same "set it in `.env`, never repeat secrets" rule.

## h. Keeping it running

Offer the user ways to keep the watch running:

1. Windows Task Scheduler.
2. cron or systemd on a server/PC.
3. For a PC that stays on:

```bash
politewatch run --every 300 --log state/politewatch.log
```

Running on GitHub Actions is possible at the user's own risk, see the README.

## i. Explain what the user will get

Tell the user plainly:

- The first run saves a baseline. It does not send an alert.
- Changing the `url`, `selector`, `new_links` or `browser` of a watch saves a new baseline.
- Later runs send an alert when the watched part actually changes.
- After 3 failed checks in a row, politewatch sends a "Watch broken" alert.
- If a site's robots.txt starts disallowing the page, politewatch sends one refusal alert and does not fetch the page while it stays disallowed.
