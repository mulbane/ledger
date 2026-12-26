"""Screenshots of the demo board for docs/screenshots: light theme, 1280 wide, made-up data only.

Run by scripts/screenshots.sh, in a container sharing the network of a demo server that has just
run `ledger seed-demo`: python screenshots.py OUT_DIR TIMEZONE (the demo server's time zone)."""

import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

BASE = "http://localhost:8000"  # as a reader opens it, so Connect has nothing to warn about
OUT, TZ = sys.argv[1], sys.argv[2]
ACME = "client=Acme%20Robotics"


def working_days_back(today: date, n: int) -> date:
    """As the demo counts them: weekdays before today."""
    d = today
    while n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


today = datetime.now(ZoneInfo(TZ)).date()
yday, day3 = working_days_back(today, 1), working_days_back(today, 3)

# The tracker's settings, without the focus ring the browser puts on the dialog's first button.
OPEN_TRACKER = "document.getElementById('dlg-tracker').showModal(); document.activeElement.blur()"

# file, path, how: "page" (the first 800 px), "full" (the whole page), or a CSS selector to
# capture just that element; then something to do on the page first, if anything: a script, or
# "click:" and what to click.
SHOTS = [
    ("today.jpg", f"/?{ACME}", "page", None),
    ("project.jpg", "/projects/billing-api", "full", None),
    ("time.jpg", f"/time/{yday}?{ACME}", "full", None),
    ("tracker.jpg", f"/time/{yday}?{ACME}", "page", OPEN_TRACKER),
    ("copied.jpg", f"/time/{day3}?{ACME}", "page", None),
    ("week.jpg", f"/week?{ACME}", "full", None),
    ("clients.jpg", "/week?client=Initech", "page", "click:details.picker:visible summary"),
    ("standups.jpg", f"/standups?{ACME}", "page", None),
    ("session-update.jpg", f"/?{ACME}&day={yday}", "#updates", None),
    ("people.jpg", f"/people?{ACME}", "page", None),
    ("tokens.jpg", f"/tokens?{ACME}", "page", None),
    ("connect.jpg", "/settings", "page", None),
    ("sign-in.jpg", "/settings", "#sso", None),
]

with sync_playwright() as p:
    browser = p.chromium.launch()
    pg = browser.new_page(viewport={"width": 1280, "height": 800}, color_scheme="light")
    pg.goto(BASE + "/login")
    pg.fill('input[name="username"]', "demo")
    pg.fill('input[name="password"]', "demo")
    pg.click('button[type="submit"]')
    pg.wait_for_load_state("networkidle")
    for name, path, how, first in SHOTS:
        pg.set_viewport_size({"width": 1280, "height": 800})
        pg.goto(BASE + path)
        pg.wait_for_load_state("networkidle")
        if first and first.startswith("click:"):
            pg.click(first.removeprefix("click:"))
        elif first:
            pg.evaluate(first)
        if how == "full":  # one window the page's height, so the sidebar runs the full height
            height = pg.evaluate("document.body.scrollHeight")
            pg.set_viewport_size({"width": 1280, "height": height})
        pg.wait_for_timeout(200)
        target = pg.locator(how) if how.startswith("#") else pg
        target.screenshot(path=f"{OUT}/{name}", type="jpeg", quality=84)
        print(name, "ok")
    browser.close()
