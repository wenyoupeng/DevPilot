"""Dedicated serial browser worker, entirely separate from AI conversation history."""

import asyncio
import contextlib
import datetime as dt
import hashlib
import json
import os
import time
import types
from pathlib import Path

from devpilot.agents.runtime import RuntimeProfile
from devpilot.config import data_path

from .boss import Boss, Cancelled, EndpointPolicy, LoginExpired, SitePolicy, Verification
from .browser import prepare_browser
from .judge import SCHEMA, build_prompt, check, merge
from .report import build
from .store import Tasks

RUNTIME_PROFILE = RuntimeProfile.SERIAL_BROWSER_WORKER

fcntl: types.ModuleType | None
try:
    import fcntl as _fcntl

    fcntl = _fcntl
except ImportError:
    fcntl = None

ZONE = dt.timezone(dt.timedelta(hours=8))
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
ARGS = ["--disable-blink-features=AutomationControlled", "--window-size=1400,850"]
PROBE_AFTER = 1800
CHECK_AFTER = 30


def profile_for(root, company, owner):
    profile = Path(root) / hashlib.sha256((company + "\0" + owner).encode()).hexdigest()
    if profile.is_symlink():
        raise ValueError("Invalid browser profile")
    profile.mkdir(parents=True, mode=0o700, exist_ok=True)
    return profile


async def launch(pw, profile):
    # Full bundled Chromium in new-headless mode presents a normal UA; headless-shell always
    # announces "HeadlessChrome" and is refused by the site before any page can load.
    options = dict(
        headless=True,
        chromium_sandbox=True,
        viewport={"width": 1400, "height": 850},
        accept_downloads=False,
        service_workers="block",
        user_agent=USER_AGENT,
        args=ARGS,
    )
    try:
        context = await pw.chromium.launch_persistent_context(
            str(profile), channel="chromium", **options
        )
    except Exception:
        context = await pw.chromium.launch_persistent_context(str(profile), **options)
    await apply_session(context, profile)
    return context


async def apply_session(context, profile):
    """用户在自己浏览器登录后上传的登录态，应用一次就归档；有效性仍由站点接口确认。"""
    pending = (
        Path(data_path("EMPLOYEE_QUEUE", "/var/lib/devpilot/employees", "/var/lib/kb-employees"))
        / "session-import"
        / (profile.name + ".json")
    )
    try:
        if pending.is_symlink() or not pending.is_file():
            return
        data = json.loads(pending.read_text(encoding="utf-8"))
        cookies = data.get("cookies") if isinstance(data, dict) else data
        if not isinstance(cookies, list) or not cookies:
            return
        await context.add_cookies(cookies)
    except Exception:
        return
    with contextlib.suppress(OSError):
        pending.rename(pending.with_suffix(".applied"))


async def run(tasks, row):
    ident = row["id"]
    params = json.loads(row["parameters"])
    rows = []
    company, owner, employee = row["company"], row["owner"], params.get("employee", "boss_jobs")
    try:
        rules = EndpointPolicy()
        from playwright.async_api import async_playwright

        profile = profile_for(
            data_path("EMPLOYEE_RUN", "/var/lib/devpilot/employee-run", "/var/lib/kb-employee-run"),
            company,
            owner,
        )
        async with async_playwright() as pw:
            context = await launch(pw, profile)
            try:
                boss = Boss(context, tasks, row, rules)
                await prepare_browser(context, boss)
                complete = await boss.collect(rows)
            finally:
                await context.close()
        if not rows:
            raise RuntimeError("未获取符合条件的有效职位详情；未生成成功报告")
        result = queue_judgements(
            tasks, row, build(rows, params, tasks.previous(row), complete=complete)
        )
        tasks.update(
            ident,
            "completed" if complete else "partial",
            f"已取得 {len(rows)} 条去重详情" + ("" if complete else "；详情缺失或达到扫描上限"),
            progress=len(rows),
            result=result,
        )
        tasks.set_state(company, owner, employee, login_state="valid", login_checked=time.time())
    except Cancelled:
        pass
    except SitePolicy as exc:
        tasks.update(ident, "policy_blocked", str(exc))
    except Verification as exc:
        tasks.update(
            ident,
            "needs_verification",
            str(exc),
            result=build(rows, params, tasks.previous(row), False) if rows else None,
        )
        tasks.set_state(
            company, owner, employee, login_state="verification", login_checked=time.time()
        )
    except LoginExpired as exc:
        tasks.update(ident, "failed", str(exc))
        tasks.set_state(company, owner, employee, login_state="expired", login_checked=time.time())
    except Exception:
        # Raw Playwright errors can include session URLs; never store them in the web queue.
        tasks.update(
            ident,
            "partial" if rows else "failed",
            "采集未完成：网络、页面或接口结构异常；保留已取得的数据，可重试。",
            result=build(rows, params, tasks.previous(row), False) if rows else None,
        )


def open_inbox():
    try:
        from devpilot.ai.inbox import Inbox

        return Inbox() if os.environ.get("KB_INFERENCE_INBOX") else None
    except (OSError, ValueError):
        return None


def queue_judgements(tasks, row, result, inbox=None):
    """每条职位生成一个推理请求放进收件箱。没填画像就不判断（没有判断依据）。"""
    employee = json.loads(row["parameters"]).get("employee", "boss_jobs")
    profile = tasks.config(row["company"], row["owner"], employee).get("profile", "")
    inbox = inbox or open_inbox()
    if not profile or not inbox:
        return result
    submitted = 0
    for job in result["jobs"]:
        try:
            inbox.submit(
                employee,
                f"{row['id']}:{job['case_id']}",
                row["company"],
                build_prompt(job, profile),
                SCHEMA,
            )
            submitted += 1
        except ValueError:
            break  # 队列满或今日预算用完：剩下的职位保持“未判断”，不影响采集结果
    return {**result, "judge_pending": submitted} if submitted else result


def attach_judgements(tasks, inbox):
    """把收件箱里已完成的判断校验后合并回任务结果。"""
    for ident, result in tasks.judging():
        states = inbox.results(result["parameters"].get("employee", "boss_jobs"), ident + ":")
        verdicts = {}
        pending = 0
        for job in result["jobs"]:
            state = states.get(f"{ident}:{job['case_id']}")
            if not state:
                continue
            if state["status"] in ("queued", "running"):
                pending += 1
            elif state["status"] == "done" and state["result"]:
                verdicts[job["case_id"]] = check(state["result"], job)
        merged = {**merge(result, verdicts), "judge_pending": pending}
        if merged != result:
            tasks.set_result(ident, merged)


def schedule(tasks, now):
    today = now.strftime("%Y-%m-%d")
    moment = now.strftime("%H:%M")
    for company, owner, employee, cfg in tasks.due_configs(moment, today):
        queued = 0
        for word in cfg["keywords"]:
            digest = hashlib.sha256((employee + ":" + word).encode()).hexdigest()[:8]
            body = {
                "keyword": word,
                "employee": employee,
                "request_id": f"sched-{today}-{digest}",
                "city": cfg["city"],
                "degree": cfg["degree"],
                "experience": cfg["experience"],
                "limit": cfg["limit"],
                "salary_min": cfg["salary_min"],
                "salary_max": cfg["salary_max"],
            }
            try:
                tasks.submit(company, owner, body)
                queued += 1
            except ValueError:
                pass
        if queued == len(cfg["keywords"]):
            tasks.set_state(company, owner, employee, last_run=today)


async def probe(tasks, now):
    from playwright.async_api import async_playwright

    rules = EndpointPolicy()
    stamp = now.timestamp()
    with tasks.db() as db:
        rows = db.execute("SELECT company,owner,employee,payload FROM configs").fetchall()
    for record in rows:
        try:
            cfg = json.loads(record["payload"])
        except ValueError:
            continue
        if stamp - cfg.get("login_checked", 0) < PROBE_AFTER:
            continue
        try:
            profile = profile_for(
                data_path(
                    "EMPLOYEE_RUN", "/var/lib/devpilot/employee-run", "/var/lib/kb-employee-run"
                ),
                record["company"],
                record["owner"],
            )
            async with async_playwright() as pw:
                context = await launch(pw, profile)
                try:
                    boss = Boss(context, tasks, None, rules)
                    await prepare_browser(context, boss)
                    state = "valid" if await boss.logged_in() else "expired"
                finally:
                    await context.close()
        except Verification:
            state = "verification"
        except Exception:
            state = "unknown"
        tasks.set_state(
            record["company"],
            record["owner"],
            record["employee"],
            login_state=state,
            login_checked=time.time(),
        )


async def main():
    os.umask(0o007)
    tasks = Tasks()
    if fcntl:
        lock = (tasks.root / "worker.lock").open("a+b")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    tasks.recover()
    checked = 0
    probed = 0
    attached = 0
    inbox = open_inbox()
    while True:
        tasks.beat()
        row = tasks.take()
        if row:
            await run(tasks, row)
            continue
        now = dt.datetime.now(ZONE)
        if inbox and now.timestamp() - attached >= 10:
            attached = now.timestamp()
            with contextlib.suppress(Exception):  # 合并失败不能拖垮采集主循环
                attach_judgements(tasks, inbox)
        if now.timestamp() - checked >= CHECK_AFTER:
            checked = now.timestamp()
            schedule(tasks, now)
        if now.timestamp() - probed >= 120:
            probed = now.timestamp()
            with contextlib.suppress(Exception):
                await probe(tasks, now)
        await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(main())
