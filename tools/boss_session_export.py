"""在自己电脑上登录 BOSS 并导出登录态，供员工进程导入。

用法：.venv/Scripts/python tools/boss_session_export.py
浏览器打开后随便用什么方式登录（扫码/手机号/密码都行），脚本检测到登录成功
就把 cookies 写到 boss-session.json。然后到员工页面点“导入登录态文件”上传即可。
"""

import asyncio
import json
import sys
import tempfile

sys.path.insert(0, "src")

USER = "https://www.zhipin.com/wapi/zpuser/wap/getUserInfo.json"
LOGIN = "https://www.zhipin.com/web/user/?ka=header-login"


async def main():
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            tempfile.mkdtemp(prefix="boss-session-"),
            headless=False,
            viewport={"width": 1400, "height": 850},
        )
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(LOGIN, wait_until="commit", timeout=45000)
            print("浏览器已打开，请登录 BOSS（扫码/手机号/密码均可）…")
            name = None
            for _ in range(200):  # 最多等 10 分钟
                try:
                    resp = await context.request.get(USER, timeout=15000)
                    data = json.loads(await resp.body())
                    info = data.get("zpData") or {}
                    name = info.get("showName") or info.get("name")
                    if data.get("code") == 0 and name:
                        break
                except Exception:
                    pass
                await asyncio.sleep(3)
            if not name:
                print("10 分钟内未检测到登录成功，未导出。")
                return
            state = await context.storage_state()
            cookies = [
                c
                for c in state["cookies"]
                if c["domain"].endswith("zhipin.com") or c["domain"].endswith("bosszhipin.com")
            ]
            with open("boss-session.json", "w", encoding="utf-8") as f:
                json.dump({"cookies": cookies}, f, ensure_ascii=False)
            print(f"已登录为 {name}，导出 {len(cookies)} 条凭证到 boss-session.json")
            print("到员工页面点“导入登录态文件”，选中这个文件即可。")
        finally:
            await context.close()


if __name__ == "__main__":
    asyncio.run(main())
