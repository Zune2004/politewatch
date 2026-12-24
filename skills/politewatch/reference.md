# politewatch reference

This file is the canonical key and command list that `SKILL.md` points to. Keep `SKILL.md` under 150 lines; put the detail here.

## watches.yml keys

Every watch is a mapping. The allowed keys are the `ALLOWED_KEYS` set from `politewatch/config.py`:

| key | type | default | limits |
|-----|------|---------|--------|
| `name` | string | required | non-empty, unique across the file |
| `url` | string | required | must start with `http://` or `https://` |
| `selector` | string | `None` | CSS selector for the part of the page to watch |
| `browser` | bool | `false` | render the page with Playwright before watching |
| `alert_when_appears` | string (regex) | `None` | alert when this regex appears in the watched text |
| `alert_when_gone` | string (regex) | `None` | alert when this regex disappears from the watched text |
| `ignore` | list of strings | `[]` | regexes whose matched text is stripped before comparing |
| `new_links` | string (regex) | `None` | alert on each new link whose text or URL matches; each alert carries the link; text changes are then ignored |
| `every` | int | `300` | minimum `300`; `30` only with `i_have_permission` |
| `priority` | int | `4` | whole number from `1` to `5` |
| `i_have_permission` | string | `None` | who allowed it and when; enables the 30-second minimum and skips robots.txt; applies to the watch's own host only |

Regex keys (`alert_when_appears`, `alert_when_gone`, `new_links`, and the items in `ignore`) must be valid Python regexes. A watch cannot combine `new_links` with `alert_when_appears` or `alert_when_gone`; use two watches instead. Syntax errors in `selector` or regex keys are reported as configuration errors naming the watch and the problematic key.

## commands

All commands below are subcommands of `politewatch` (`politewatch.cli.build_parser()`).

| command | purpose | exit codes |
|---------|---------|------------|
| `politewatch --version` | print the version and exit | `0` on success |
| `politewatch run` | check every watch once (loop with `--every`) | `0` if no watch failed, `1` if a watch failed, `2` on config error |
| `politewatch run --only "<name>"` | check only one named watch | same as `run` |
| `politewatch run --dry-run` | print alerts; send nothing, save pacing | same as `run` |
| `politewatch run --every <seconds>` | keep running every N seconds; must be at least 30 | runs until Ctrl+C (`130`); `2` if the watches file is wrong at the start, a later mistake is printed and the loop goes on |
| `politewatch run --log <path>` | append output to a log file (its folder is created) | same |
| `politewatch run --watches <path>` | use a different watches file (default `watches.yml`) | same |
| `politewatch run --state <path>` | use a different state file (default `state/state.json`) | same |
| `politewatch check-url <url>` | show the robots verdict and page text (saves only pacing and a 10-minute page cache) | `0` if shown, waiting, or disallowed by robots.txt; `1` if the site or its robots.txt could not be read or the selector matched nothing; `2` on a bad URL or selector |
| `politewatch check-url <url> --selector "<css>"` | show only the part matched by the CSS selector | same |
| `politewatch check-url <url> --browser` | render the page with Playwright before showing it | same |
| `politewatch check-url <url> --state <path>` | use a different state file (default `state/state.json`) | same |
| `politewatch test-notify` | send one test notification | `0` on success, `1` if the notification failed |
| `politewatch install-skill` | install skill files for AI coding agents (`--project`, `--dry-run`, `--force`) | `0` on success, `1` on error |

`run --every` sets how often a round starts. Each watch still keeps its own `every`.

In a regex, a space also matches a line break, and case is ignored. Changing the `url`, `selector`, `new_links` or `browser` of a watch saves a new baseline without an alert.

Repeated calls to `politewatch check-url` for the same URL within 10 minutes reuse a locally cached copy from `state/check-url-cache/` without making new network requests (plain and `--browser` copies are separate). If not cached, the site's pacing is enforced. A 401 or 403 on `robots.txt` means the site refuses automated access.

## what the skill steps map to

- Step a → `politewatch --version`
- Step b → `politewatch check-url <url>` (and `--selector`, `--browser` when needed)
- Step d watch types → `alert_when_appears`, `alert_when_gone`, `new_links`, `selector`, `browser`
- Step e → write to `watches.yml` with the keys above
- Step f → `politewatch run --only "<name>" --dry-run`
- Step g → `politewatch test-notify`
- Step h → `politewatch run --every 300 --log state/politewatch.log`
