# politewatch skill

Phone alerts when a web page changes, respecting each site's robots.txt.

## Install

For AI coding agents, install the skill in one command:

```bash
pip install politewatch
politewatch install-skill
```

Or for project-level installation:

```bash
politewatch install-skill --project
```

Claude Code users can also install it as a plugin:

```
/plugin marketplace add Zune2004/politewatch
/plugin install politewatch@politewatch
```

Or copy the `skills/politewatch` folder into one of these places:

- Personal Claude Code skills: `~/.claude/skills/politewatch`
- Other agents (Codex, Gemini, Copilot, Cursor, etc.): `~/.agents/skills/politewatch`
- Project-local: `.claude/skills/politewatch` or `.agents/skills/politewatch`

## What it does

When a user asks an agent to alert them when a page changes, comes back in stock, or gets a new post, the skill sets up a politewatch watch the right way: it checks robots.txt first, never suggests workarounds, and keeps to each site's rules.

## Example conversation

> User: Tell me when this page changes.
>
> Agent: Which page?
>
> User: https://your-site.example/product
>
> Agent: Running `politewatch check-url https://your-site.example/product`. robots.txt allows it and shows the page text. Before I set up the watch: some shops' terms forbid automated access even when robots.txt allows it. Have you checked the site's terms?
>
> User: Yes, that's fine.
>
> Agent: I'll watch the whole page text every 5 minutes. Writing this to `watches.yml`, then running `politewatch run --only "sample-product" --dry-run` to test it. After that I'll run `politewatch test-notify` so alerts can reach your phone.
