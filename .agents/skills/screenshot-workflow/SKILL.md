---
name: screenshot-workflow
description: "Visual verification with shot-scraper and screenshot_auth"
license: MIT
metadata:
  source: "docs/skills/screenshot-workflow.md"
  section: "Available Skills"
  generated-by: "smallstack-skills-index"
---

> Generated from `docs/skills/screenshot-workflow.md` by `make skills-index` — edit the source, not this file.

# Screenshot Workflow with shot-scraper

Use `shot-scraper` to capture screenshots of running pages during development. This enables visual verification of UI changes, comparing before/after states, and documenting features.

## Prerequisites

`shot-scraper` is installed system-wide via `uv tool install shot-scraper`. It is available as a bare command from any directory — do NOT add it to project dependencies.

```bash
# Already installed. Verify with:
shot-scraper --version
```

If not installed:
```bash
uv tool install shot-scraper
shot-scraper install  # downloads Chromium browser
```

## Basic Usage

```bash
# Screenshot a URL (auto-names the file)
shot-scraper http://localhost:8005/

# Specify output file
shot-scraper http://localhost:8005/ -o screenshots/home.png

# Set viewport dimensions
shot-scraper http://localhost:8005/ -o home.png --width 1280 --height 900

# Full-page screenshot (captures entire scrollable content)
shot-scraper http://localhost:8005/activity/ -o activity-full.png --width 1280

# Screenshot a specific CSS selector
shot-scraper http://localhost:8005/ -s ".main-content" -o content-only.png

# Screenshot just a card
shot-scraper http://localhost:8005/activity/ -s ".card:first-child" -o first-card.png
```

## Development Workflow

### 1. Before/After Comparisons

When making UI changes, capture the current state first:

```bash
# Before changes
shot-scraper http://localhost:8005/activity/users/ -o before.png --width 1280 --height 900

# ... make your changes ...

# After changes
shot-scraper http://localhost:8005/activity/users/ -o after.png --width 1280 --height 900
```

### 2. Dark and Light Mode

The default theme is dark. To capture light mode, use JavaScript to toggle:

```bash
# Dark mode (default)
shot-scraper http://localhost:8005/ -o dark.png --width 1280 --height 900

# Light mode — switch the theme, then wait out the fade before the shot
shot-scraper http://localhost:8005/ -o light.png --width 1280 --height 900 \
  --javascript "document.documentElement.setAttribute('data-theme', 'light'); new Promise(r => setTimeout(r, 400))"
```

**Why the wait.** Surfaces and controls transition `background` / `color` (0.12–0.15s), so a shot
taken the instant `data-theme` flips catches them mid-fade: half-dark cards and washed-out sidebar
text in "light mode", which look exactly like a palette bug. `--wait` doesn't help (it runs
*before* the JavaScript); returning a Promise does, because shot-scraper waits for it.

**Most reliable: render it light.** Set the signed-in user's preference and the server renders
the page light from the first paint, with no switch and no fade (the same way the palette is set
for a palette check). The preference belongs to the account, so it changes every session of it:
on a shared server, or a dev server you also browse as `admin`, give the shots an account of
their own and mint its session with `screenshot_auth --user` (section 4):

```bash
uv run python manage.py shell -c "
from django.contrib.auth import get_user_model
User = get_user_model()
u = User.objects.filter(username='shots').first() or User.objects.create_user('shots', is_staff=True)
u.profile.theme_preference = 'light'; u.profile.save()"
uv run python manage.py screenshot_auth --user shots > /tmp/shots-auth.json
shot-scraper http://localhost:8005/smallstack/ --auth /tmp/shots-auth.json -o light.png --width 1280 --height 900 \
  --javascript "new Promise(r => { const t = setInterval(() => { if (!document.querySelector('.dash-cell-loading')) { clearInterval(t); r(); } }, 100); setTimeout(r, 15000); })"
```

The account has **no password** (`create_user` without one sets an unusable password): nobody can
sign in as it, and `screenshot_auth` mints its session without one. Give it the **lowest role the
page needs**: staff (`is_staff=True`, no permissions) opens `/smallstack/` and the staff pages; a plain
user (`create_user('shots')`) is enough for public pages, the profile and help; only a superuser
page (Backups) needs `is_superuser=True`. Delete it when you're done
(`User.objects.filter(username='shots').delete()`).

**Dashboards load their cards after the page.** Each card fetches itself, so a shot taken at page
load shows every card at *Loading…*. The `--javascript` Promise above waits until no
`.dash-cell-loading` is left (at most 15 s), on the `/smallstack/` dashboard, any
`/smallstack/dashboards/d/<slug>/` and an embedded dashboard. Use it rather than `--wait-for`:
shot-scraper evaluates a `--wait-for` expression as a string, which the site's CSP (no
`'unsafe-eval'`) refuses, so the shot fails. To shoot light *and* switch the theme by script,
chain both: `--javascript "document.documentElement.setAttribute('data-theme', 'light'); new Promise(…)"`.

Setting `admin`'s own preference works the same; set it back afterwards (`'dark'`, the default).

### 3. Multiple Pages at Once

Create a YAML file for batch screenshots:

```yaml
# screenshots.yml
- url: http://localhost:8005/
  output: screenshots/home.png
  width: 1280
  height: 900
- url: http://localhost:8005/blog/
  output: screenshots/blog.png
  width: 1280
  height: 900
- url: http://localhost:8005/activity/
  output: screenshots/activity.png
  width: 1280
  height: 900
```

```bash
shot-scraper multi screenshots.yml
```

### 4. Authenticated Pages

Pages behind login (profile, activity dashboard, backups) require authentication. SmallStack includes a management command that generates a Playwright auth state file — no interactive browser login needed.

```bash
# Generate auth file (non-interactive, uses dev superuser)
uv run python manage.py screenshot_auth > /tmp/shot-auth.json

# Screenshot any authenticated page
shot-scraper http://localhost:8005/backups/ --auth /tmp/shot-auth.json -o backups.png --width 1280 --height 900

# Hide the debug toolbar for cleaner screenshots
shot-scraper http://localhost:8005/backups/ --auth /tmp/shot-auth.json -o backups.png --width 1280 --height 900 \
  --javascript "document.getElementById('djDebug')?.remove()"
```

The `screenshot_auth` command creates a Django session for the dev superuser and outputs it in Playwright's storage state format. The auth file works until the session expires. `--user <username>` signs in as another existing account instead (it is never created): a role's view of a page, or an account whose theme or palette you set for the shot without touching the superuser's.

**Do not commit auth files** — they are in `.gitignore` by default.

> **`SECRET_KEY` must be stable across processes** for the minted session to be
> valid — the session hash is keyed on it. Development settings handle this
> automatically (the auto-generated key is persisted to `.secret_key`), so
> authenticated screenshots work out of the box. If you set `SECRET_KEY`
> yourself, make sure the `screenshot_auth` process and the running server see
> the *same* value — otherwise `--auth` silently lands on the login page.

### 5. Responsive Testing

```bash
# Desktop
shot-scraper http://localhost:8005/ -o desktop.png --width 1280 --height 900

# Tablet
shot-scraper http://localhost:8005/ -o tablet.png --width 768 --height 1024

# Mobile
shot-scraper http://localhost:8005/ -o mobile.png --width 375 --height 812
```

## Using with Claude Code

Claude can take screenshots and read them to visually verify UI work. This is useful for:

- **Verifying changes render correctly** — after modifying templates or CSS, Claude takes a screenshot and confirms the result matches intent.
- **Spotting visual bugs** — contrast issues, layout breaks, missing elements, wrong colors in dark/light mode.
- **Iterating on design** — capture the current state, discuss what to change, implement, screenshot again.

**Typical Claude workflow:**

1. Start the dev server: `make run` (or `uv run python manage.py runserver 0.0.0.0:PORT`)
2. Take screenshot: `shot-scraper http://localhost:PORT/page/ -o screenshot.png --width 1280 --height 900`
3. Read the screenshot to see the rendered result
4. Make changes based on what's visible
5. Screenshot again to verify

**Important:** The dev server must be running for screenshots to work. If running in a sandbox project, use the appropriate port (e.g., 8008 for sandbox, 8005 for base).

## Port Reference

`make run` serves on **8005** by default — in this project and in any project cloned from it, so two
checkouts can't both use the default at once. Override per checkout with `PORT=N make run`, and point
`shot-scraper` at the same port.

## File Organization

Store screenshots in a `screenshots/` directory at the project root. Add it to `.gitignore` unless you intentionally want to commit them (e.g., for documentation).

```bash
echo "screenshots/" >> .gitignore
```
