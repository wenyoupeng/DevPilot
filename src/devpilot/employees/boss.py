"""Read-only BOSS adapter. No credential replay, captcha solving or account actions."""

import asyncio
import base64
import contextlib
import json
import random
import time
from urllib.parse import urlencode, urlsplit

from .report import clean_row, identity, matches

_system_random = random.SystemRandom()

ORIGIN = "https://www.zhipin.com"
LOGIN = ORIGIN + "/web/user/?ka=header-login"
JOBS = ORIGIN + "/web/geek/jobs"
USER = ORIGIN + "/wapi/zpuser/wap/getUserInfo.json"
LIST = ORIGIN + "/wapi/zpgeek/search/joblist.json"
DETAIL = ORIGIN + "/wapi/zpgeek/job/detail.json"
SCAN = ORIGIN + "/wapi/zppassport/qrcode/scan"
SCANLOGIN = ORIGIN + "/wapi/zppassport/qrcode/scanLogin"
DISPATCH = ORIGIN + "/wapi/zppassport/qrcode/dispatcher"


class SitePolicy(Exception):
    pass


class Verification(Exception):
    pass


class Cancelled(Exception):
    pass


class LoginExpired(Exception):
    pass


class EndpointPolicy:
    """Only the fixed read-only endpoints; robots.txt is not an execution gate."""

    def require(self, url, method="GET"):
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc != "www.zhipin.com" or parsed.fragment:
            raise SitePolicy("员工仅能访问固定 BOSS 站点")
        allowed = {
            "GET": {
                urlsplit(USER).path,
                urlsplit(DETAIL).path,
                urlsplit(LOGIN).path,
                urlsplit(SCAN).path,
                urlsplit(SCANLOGIN).path,
                urlsplit(DISPATCH).path,
            },
            "POST": {urlsplit(LIST).path},
        }
        if parsed.path not in allowed.get(method, set()):
            raise SitePolicy("员工只允许登录状态、职位搜索和详情读取")


class Boss:
    def __init__(self, context, tasks, row, rules):
        self.context = context
        self.tasks = tasks
        self.row = row
        self.rules = rules
        self.ident = row["id"] if row else None
        self.params = json.loads(row["parameters"]) if row else {}
        self.last_request = time.monotonic()
        self.page = None
        self.budget = asyncio.Lock()
        self.request_times = []
        self.bootstrap_used = 0

    def progress(self, message, progress=None):
        if self.ident:
            self.tasks.update(self.ident, "running", message, progress=progress)

    async def wait(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.tasks.beat()
            if self.ident and self.tasks.row(self.ident)["status"] == "cancelled":
                raise Cancelled()
            await asyncio.sleep(min(1, max(0, end - time.monotonic())))

    async def pace(self, bootstrap=False):
        async with self.budget:
            now = time.monotonic()
            self.request_times = [stamp for stamp in self.request_times if stamp > now - 60]
            immediate = bootstrap and self.bootstrap_used < 3
            delay = (
                0 if immediate else max(0, _system_random.uniform(7, 9) - (now - self.last_request))
            )
            if len(self.request_times) >= 8:
                delay = max(delay, self.request_times[0] + 60 - now)
            await self.wait(delay)
            if immediate:
                self.bootstrap_used += 1
            self.last_request = time.monotonic()
            self.request_times = [
                stamp for stamp in self.request_times if stamp > self.last_request - 60
            ] + [self.last_request]

    async def request(self, method, url, allow_unauth=False, **kwargs):
        self.rules.require(url, method)
        await self.pace()
        response = await self.context.request.fetch(
            url, method=method, timeout=20000, max_redirects=0, **kwargs
        )
        if response.status == 401 and allow_unauth:
            return {"code": 401, "zpData": {}}
        if response.status in (401, 403, 429):
            raise Verification("站点要求登录、安全验证或限流，已暂停；不会连续刷新尝试绕过")
        if response.status != 200:
            raise RuntimeError("站点请求失败：HTTP " + str(response.status))
        if len(await response.body()) > 2 * 1024 * 1024:
            raise RuntimeError("站点响应过大，已停止")
        data = await response.json()
        if not isinstance(data, dict):
            raise RuntimeError("站点响应格式变化")
        if data.get("code") in (31, 36, 37):
            fault = Verification(
                "BOSS 返回环境异常或安全验证（code " + str(data["code"]) + "）；已暂停，需人工处理"
            )
            fault.code = data["code"]
            raise fault
        return data

    async def logged_in(self):
        # call() 和 request() 的区别：call() 遇到 code 37（请求凭证过期）会让站点
        # 自己重新签发后重试；request() 直接抛“人工验证”。登录态检查不该因为
        # 一个可自动恢复的过期就判死，所以走 call()。
        data = await self.call("GET", USER, [0], allow_unauth=True)
        info = data.get("zpData", {})
        if not isinstance(info, dict):
            return False
        user = info.get("userInfo", info)
        return (
            data.get("code") == 0
            and isinstance(user, dict)
            and bool(user.get("name") or user.get("userName") or user.get("nickName"))
        )

    async def refresh_session(self):
        """Navigate once so the site's own code issues a fresh __zp_stoken__ cookie; no manual token forging.
        用独立的临时页面：刷新凭证时不能动当前页面（比如正在展示的登录二维码）。
        整体限时：new_page/goto/close 都可能卡死，任何一步超时都不能拖死整个任务。"""
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self._refresh_session(), 90)

    async def _refresh_session(self):
        page = None
        try:
            page = await self.context.new_page()
            await page.goto(
                JOBS
                + "?"
                + urlencode(
                    {
                        "query": self.params.get("keyword", "AI"),
                        "city": self.params.get("city", "101010100"),
                    }
                ),
                wait_until="commit",
                timeout=45000,
            )
            await self.wait(6)
        finally:
            if page:
                with contextlib.suppress(Exception):
                    await page.close()

    async def call(self, method, url, refreshes, **kwargs):
        # code 37 is only an expired request token: one site navigation re-issues it.
        # codes 31/36 are human verification and always pause the task.
        for _ in range(4):
            try:
                return await self.request(method, url, **kwargs)
            except Verification as fault:
                if getattr(fault, "code", None) != 37 or refreshes[0] >= 3:
                    raise
                refreshes[0] += 1
                self.progress("站点请求凭证已过期，正在刷新会话")
                await self.refresh_session()

    async def qr_image(self, page):
        # The login page defaults to the SMS tab; the official QR only renders after
        # choosing scan-login, and the page reloads itself every few seconds — evaluate()
        # regularly dies mid-navigation, so keep polling over a longer window instead
        # of sampling once.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            with contextlib.suppress(Exception):
                await page.evaluate("""()=>{const els=[...document.querySelectorAll('*')]
                    .filter(e=>e.childElementCount===0&&/扫码登录/.test(e.textContent||''));
                    if(els.length)els[0].click();}""")
            image = await self._qr_bytes(page)
            if image:
                return image
            await self.wait(1)
        return None

    async def _qr_bytes(self, page):
        # .qr-img-box holds the login ticket QR; .app-load-box is the app-download QR.
        # The QR can render inside a same-origin iframe or as a canvas; when fetching the
        # blob fails, rasterize the already-loaded image through a canvas instead.
        try:
            encoded = await page.evaluate("""() => {
                const docs=[document];
                for(const f of document.querySelectorAll('iframe')){
                    try{if(f.contentDocument)docs.push(f.contentDocument);}catch(e){}}
                const pick=(sel)=>docs.flatMap(d=>[...d.querySelectorAll(sel)]);
                const raster=(img)=>{try{const c=document.createElement('canvas');
                    c.width=img.naturalWidth;c.height=img.naturalHeight;
                    c.getContext('2d').drawImage(img,0,0);
                    return Promise.resolve(c.toDataURL('image/png').split(',')[1]);}catch(e){return Promise.resolve(null);}};
                const out=[];
                let imgs=pick('.qr-img-box img, [class*="qrcode"] img, [class*="qr-img"] img')
                    .filter(i=>i.src.startsWith('blob:')||i.src.startsWith('data:image'));
                if(!imgs.length)imgs=pick('img').filter(i=>{
                    const r=i.getBoundingClientRect();
                    return r.width>60&&(i.src.startsWith('blob:')||i.src.startsWith('data:image'));});
                for(const img of imgs){
                    const src=img.src;
                    if(src.startsWith('data:'))out.push(Promise.resolve(src.slice(src.indexOf(',')+1)));
                    else out.push(fetch(src).then(r=>r.arrayBuffer()).then(b=>{
                            const u=new Uint8Array(b);let s='';
                            for(let i=0;i<u.length;i++)s+=String.fromCharCode(u[i]);
                            return btoa(s);}).catch(()=>raster(img)));}
                for(const cv of pick('canvas')){
                    try{const r=cv.getBoundingClientRect();if(r.width>60)out.push(Promise.resolve(cv.toDataURL('image/png').split(',')[1]));}catch(e){}}
                return Promise.all(out);}""")
            best = None
            for item in encoded or []:
                if not item:
                    continue
                try:
                    raw = base64.b64decode(item)
                except Exception:
                    raw = b""
                if raw.startswith(b"\x89PNG\r\n\x1a\n") and (best is None or len(raw) > len(best)):
                    best = raw
            if best and len(best) > 800:
                return best
        except Exception:
            return None
        return None

    async def _check_scan_login(self, qr_id):
        with contextlib.suppress(Exception):  # 网络错误不中断扫码轮询
            state = await self.request(
                "GET", SCANLOGIN + "?" + urlencode({"qrId": qr_id}), allow_unauth=True
            )
            if isinstance(state, dict) and state.get("login"):
                pk = ""
                with contextlib.suppress(Exception):
                    pk = await self.page.evaluate(
                        '(document.querySelector("#page_key_name")||{}).value||""'
                    )
                await self.request(
                    "GET",
                    DISPATCH + "?" + urlencode({"qrId": qr_id, "pk": pk}),
                    allow_unauth=True,
                )
            if await self.logged_in():
                self.tasks.update(self.ident, "running", "登录会话已验证，开始采集")
                return True
        return False

    async def _acquire_qr_image(self):
        image = None
        for _ in range(3):
            if self.page and not self.page.is_closed():
                with contextlib.suppress(Exception):
                    await self.page.close()
            self.page = await self.context.new_page()
            with contextlib.suppress(Exception):
                await self.page.goto(LOGIN, wait_until="domcontentloaded", timeout=30000)
            image = await self.qr_image(self.page)
            if image:
                break
            await self.wait(4)
        return image

    async def _refresh_qr_image(self, image):
        fresh = await self.qr_image(self.page)
        if not fresh or fresh == image:
            # Ticket likely expired: issue a new one and reload the page once.
            reset = getattr(self, "reset_login_ticket", None)
            if reset:
                reset()
            with contextlib.suppress(Exception):
                await self.page.reload(wait_until="domcontentloaded", timeout=30000)
            await self.wait(6)
            fresh = await self.qr_image(self.page)
        if fresh and fresh != image:
            return fresh
        return None

    async def login(self):
        if await self.logged_in():
            return
        self.rules.require(LOGIN)
        # Only the QR image is exposed; never the whole page, cookies, username or storage.
        image = await self._acquire_qr_image()
        if not image:
            raise Verification("未找到可用的官方登录二维码；页面可能需要人工验证，已暂停")
        self.tasks.update(
            self.ident,
            "needs_login",
            "请使用 BOSS 官方 APP 扫码；扫码后点击“验证登录”，系统会重新检查会话",
            qr=image,
        )
        check = self.tasks.row(self.ident)["check_login"]
        refresh_at = time.monotonic()
        last_scan = 0.0
        for _ in range(600):
            await self.wait(1)
            # Complete the official QR flow ourselves: scanLogin reports the app-side
            # confirm, dispatcher issues the session cookies (pk is the page's public key).
            qr_id = getattr(self, "login_qr_id", None)
            if qr_id and time.monotonic() - last_scan >= 4:
                last_scan = time.monotonic()
                if await self._check_scan_login(qr_id):
                    return
            current = self.tasks.row(self.ident)
            if current["check_login"] != check:
                check = current["check_login"]
                if await self.logged_in():
                    self.tasks.update(self.ident, "running", "登录会话已验证，开始采集")
                    return
                fresh = await self.qr_image(self.page)
                if fresh:
                    image = fresh
                self.tasks.update(
                    self.ident,
                    "needs_login",
                    "扫码尚未形成有效网页会话；请确认官方 APP 登录状态或取消后重试",
                    qr=image,
                )
            elif time.monotonic() - refresh_at > 45:
                refresh_at = time.monotonic()
                refreshed = await self._refresh_qr_image(image)
                if refreshed:
                    image = refreshed
                    self.tasks.update(
                        self.ident,
                        "needs_login",
                        "二维码已刷新，请用 BOSS 官方 APP 重新扫码",
                        qr=image,
                    )
        raise LoginExpired("登录等待超过10分钟；未采集职位，请重新提交")

    async def _fetch_detail(self, url, refreshes):
        detail = ""
        for attempt in range(3):
            result = await self.call("GET", url, refreshes)
            detail = ((result.get("zpData") or {}).get("jobInfo") or {}).get("postDescription", "")
            if result.get("code") == 0 and isinstance(detail, str) and detail.strip():
                break
            detail = ""
            if attempt < 2:
                await self.wait(8)
        return detail

    async def collect(self, rows):
        seen = set()
        candidates = 0
        failures = 0
        refreshes = [0]
        params = self.params
        await self.login()
        for page in range(1, 11):
            data = await self.call(
                "POST",
                LIST,
                refreshes,
                form={
                    "page": str(page),
                    "pageSize": "30",
                    "city": params["city"],
                    "query": params["keyword"],
                    "expectInfo": "",
                    "multiSubway": "",
                    "multiBusinessDistrict": "",
                    "position": "",
                    "jobType": "",
                    "salary": "",
                    "experience": "",
                    "degree": "",
                    "industry": "",
                    "scale": "",
                    "stage": "",
                    "scene": "1",
                    "encryptExpectId": "",
                },
            )
            if data.get("code") != 0:
                raise RuntimeError("职位列表请求未成功，code=" + str(data.get("code", "未提供")))
            payload = data.get("zpData", {})
            items = payload.get("jobList")
            if not isinstance(items, list):
                raise RuntimeError("职位列表结构变化，已停止以免生成错误报告")
            for item in items:
                if not isinstance(item, dict):
                    continue
                ident = identity(item)
                if ident in seen:
                    continue
                seen.add(ident)
                candidates += 1
                if not matches(item, params):
                    continue
                if not item.get("securityId") or not item.get("lid"):
                    continue
                url = DETAIL + "?" + urlencode({k: str(item[k]) for k in ("securityId", "lid")})
                detail = await self._fetch_detail(url, refreshes)
                if detail:
                    rows.append(clean_row(item, detail, len(rows) + 1))
                    self.progress(
                        f"已读取 {len(rows)}/{params['limit']} 条详情；检查 {candidates} 个职位",
                        progress=len(rows),
                    )
                else:
                    failures += 1
                if len(rows) >= params["limit"]:
                    return failures == 0
            if not payload.get("hasMore") or not items:
                return failures == 0
        self.progress("已达到10页扫描上限，保留已获得的详情")
        return False
