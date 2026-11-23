# politewatch skill

Phone alerts when a web page changes, respecting each site's robots.txt.

## Install

Copy the `skill/politewatch` folder into one of these places:

- Your personal Claude skills: `~/.claude/skills/politewatch`
- Or inside a project: `<repo>/.claude/skills/politewatch`

After copying, restart Claude Code (or reload skills) so it picks up the new `SKILL.md`.

For example:

```bash
# Personal install
mkdir -p ~/.claude/skills
cp -r skill/politewatch ~/.claude/skills/politewatch

# Or project-local install
mkdir -p .claude/skills
cp -r skill/politewatch .claude/skills/politewatch
```

## What it does

When a user asks Claude to alert them when a page changes, comes back in stock, or gets a new post, the skill sets up a politewatch watch the right way: it checks robots.txt first, never suggests workarounds, and keeps to each site's rules.

## Example conversation

> User: Tell me when this page changes.
>
> Claude: Which page?
>
> User: https://your-site.example/product
>
> Claude: Running `politewatch check-url https://your-site.example/product`. robots.txt allows it and shows the page text. Before I set up the watch: some shops' terms forbid automated access even when robots.txt allows it. Have you checked the site's terms?
>
> User: Yes, that's fine.
>
> Claude: I'll watch the whole page text every 5 minutes. Writing this to `watches.yml`, then running `politewatch run --only "sample-product" --dry-run` to test it. After that I'll run `politewatch test-notify` so alerts can reach your phone.
