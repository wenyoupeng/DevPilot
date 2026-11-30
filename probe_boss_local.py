"""Local E2E check of the production BOSS employee path: login page -> QR -> optional collect.
Usage: .venv/Scripts/python probe_boss_local.py [--headless] [--collect N]
"""

import asyncio
import os
import sys
import tempfile

sys.path.insert(0, "src")
os.environ.setdefault("KB_EMPLOYEE_QUEUE", tempfile.mkdtemp(prefix="kbq-"))
os.environ.setdefault("KB_EMPLOYEE_RUN", tempfile.mkdtemp(prefix="kbr-"))


async def main():
    from playwright.async_api import async_playwright

    from devpilot.employees.boss import LOGIN, Boss, EndpointPolicy
    from devpilot.employees.browser import prepare_browser
    from devpilot.employees.store import Tasks
    from devpilot.employees.worker import ARGS, USER_AGENT, profile_for

    headless = "--headless" in sys.argv
    collect_n = 0
    if "--collect" in sys.argv:
        collect_n = int(sys.argv[sys.argv.index("--collect") + 1])

    tasks = Tasks()
    tasks.submit(
        "personal",
        "probe",
        {"keyword": "AI Agent", "request_id": "probe-local-1", "limit": max(collect_n, 3)},
    )
    row = tasks.take()
    async with async_playwright() as pw:
        profile = profile_for(os.environ["KB_EMPLOYEE_RUN"], "personal", "probe")
        options = dict(
            headless=headless,
            chromium_sandbox=True,
            viewport={"width": 1400, "height": 850},
            accept_downloads=False,
            service_workers="block",
            user_agent=USER_AGENT,
            args=ARGS,
        )
        context = await pw.chromium.launch_persistent_context(
            str(profile), channel="chromium", **options
        )
        try:
            boss = Boss(context, tasks, row, EndpointPolicy())
            await prepare_browser(context, boss)
            ok = await boss.logged_in()
            print("logged_in:", ok, flush=True)
            if not ok:
                boss.page = await context.new_page()
                try:
                    await boss.page.goto(LOGIN, wait_until="domcontentloaded", timeout=30000)
                except Exception as exc:
                    print("goto error:", type(exc).__name__, flush=True)
                print("url after load:", boss.page.url, flush=True)
                image = await boss.qr_image(boss.page)
                if image:
                    with open("boss-qr.png", "wb") as f:
                        f.write(image)
                    print("QR saved -> boss-qr.png (scan with BOSS app)", flush=True)
                else:
                    print("NO QR; body_len:", len(await boss.page.content()), flush=True)
                for _ in range(72):
                    await asyncio.sleep(5)
                    if await boss.logged_in():
                        print("LOGGED IN OK", flush=True)
                        ok = True
                        break
            if ok and collect_n:
                rows = []
                done = await boss.collect(rows)
                print("collect complete:", done, "rows:", len(rows), flush=True)
                for r in rows:
                    print("-", r["jobName"], "|", r["brandName"], "|", r["salaryDesc"], flush=True)
        finally:
            await context.close()


asyncio.run(main())
