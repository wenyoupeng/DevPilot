"""Scoped login-page compatibility and a separate browser-side read-only boundary."""

import gzip
import json
import re
from urllib.parse import urlsplit

try:
    import brotli as _brotli_lib
except ImportError:
    _brotli_lib = None


def _brotli(body):
    if _brotli_lib is None:
        raise OSError("brotli unavailable")
    return _brotli_lib.decompress(body)


def maybe_decode(body, encoding):
    """route.fetch() bodies often arrive already decoded while still carrying the
    original Content-Encoding header. Decompress only when the bytes actually look
    compressed (gzip magic or undecodable br) so we never destroy a plain body."""
    if not body:
        return body
    if encoding == "gzip" and body[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(body)
        except OSError:
            return b""
    if encoding == "br":
        try:
            body.decode("utf-8")
            return body
        except UnicodeDecodeError:
            pass
        try:
            return _brotli(body)
        except OSError:
            return b""
    return body


from .boss import DETAIL, LIST, LOGIN, USER

INIT_SCRIPT = r"""(() => {
  if (!/(^|\.)zhipin\.com$/.test(location.hostname)) return;
  try { Object.defineProperty(navigator, 'webdriver', {get: () => undefined}); } catch (_) {}
  try {
    Object.defineProperty(window, 'outerWidth', {get: () => 1400});
    Object.defineProperty(window, 'outerHeight', {get: () => 850});
  } catch (_) {}
  window.close = () => {};
  const nativeOpen = window.open;
  window.open = (u,t,f) => t === '_self' ? window : nativeOpen.call(window,u,t,f);
  history.back = history.go = history.forward = () => {};
  // The login page reloads itself every few seconds; each reload requests a fresh
  // QR ticket from /wapi/zppassport/captcha/randkey, so the displayed code rotates
  // before anyone can scan it. The route layer pins that one response so every
  // reload renders the same ticket; no navigation blocking (BOSS wipes the DOM
  // when it detects a blocked navigation).
  try { sessionStorage.removeItem('__zfreeze'); sessionStorage.removeItem('__zthaw'); } catch (_) {}
  if (location.pathname === '/web/user/') {
    const pick = () => {
      const leaf = [...document.querySelectorAll('li,div,span,a')].find(e =>
        e.childElementCount === 0 && /扫码登录/.test(e.textContent || '') &&
        (e.textContent || '').trim().length < 10);
      if (leaf) { leaf.click(); return true; }
      return false;
    };
    const iv = setInterval(() => { if (pick()) clearInterval(iv); }, 400);
    setTimeout(() => clearInterval(iv), 30000);
  }
})();"""

# Match the known minified login fallback by syntax, independent of bundle hashes.
_FALLBACK = re.compile(
    r"(?P<c>[$A-Za-z_][\w$]*)\s*&&\s*(?P=c)\.open\s*\?\s*window\.open\(\s*(?P<a>[$A-Za-z_][\w$]*)\s*\)\s*:\s*(?P=a)\s*\?\s*window\.location\.replace\(\s*(?P=a)\s*\)\s*:\s*window\.location\.reload\(\s*\)"
)
_DISPATCH = re.compile(
    r'(?P<n>[$A-Za-z_][\w$]*)\s*&&\s*(?P=n)\.nestCallback\s*&&\s*["\']function["\']\s*==\s*typeof\s+(?P=n)\.nestCallback\s*\?\s*(?P=n)\.nestCallback\(\s*\)\s*:\s*'
    + _FALLBACK.pattern
)
_TAIL = re.compile(
    r"(?P<a>[$A-Za-z_][\w$]*)\s*\?\s*window\.location\.replace\(\s*(?P=a)\s*\)\s*:\s*window\.location\.reload\(\s*\)"
)
# Server-driven bounce: toUrl keeps pointing back at this same login URL, which reloads
# the page every few seconds and makes the QR unscannable. Navigate only when the target
# actually resolves to a different URL; a same-URL bounce becomes a no-op.
_REDIRECT = re.compile(
    r'window\.location\.href\s*=\s*(?P<a>[$A-Za-z_][\w$]*)\.toUrl\s*\|\|\s*["\']/["\']'
)
# Limit-dialog onHide reloads the page; with the reload the same dialog reappears and
# the page loops every few seconds. The dialog may still hide via its callback — keep
# that branch, void only the reload fallback.
_ONHIDE_RELOAD = re.compile(
    r'(?P<f>[$A-Za-z_][\w$]*)\s*&&\s*["\']function["\']\s*==\s*typeof\s+(?P=f)\s*\?\s*(?P=f)\(\s*\)\s*:\s*window\.location\.reload\(\s*\)'
)
# Note: the QR iframe's router pushes state to the top window (u().location.replace) and
# drives the periodic reload; voiding it was tested and causes a faster reload storm, so
# reloads are neutralized by replaying the cached login document instead.


def login_script(source):
    def safe(match):
        a = match.group("a")
        return (
            "(function(){var u=new URL("
            f'{a}.toUrl||"/",location.href).href;'
            "return u!==location.href?window.location.href=u:void 0})()"
        )

    def onhide(match):
        f = match.group("f")
        return f'{f}&&"function"==typeof {f}?{f}():void 0'

    patched = _ONHIDE_RELOAD.sub(onhide, source)
    return _REDIRECT.sub(
        safe, _TAIL.sub("void 0", _FALLBACK.sub("void 0", _DISPATCH.sub("void 0", patched)))
    )


# Authentication bootstrap, not a whole passport prefix. Extend only from observed official login calls.
AUTH_ENDPOINTS = {
    ("POST", "/wapi/zppassport/set/zpToken"),
    ("POST", "/wapi/zpCommon/toggle/all"),
    ("GET", "/wapi/zpApm/httpMetrics/getConfig"),
    ("GET", "/wapi/zppassport/smsSwitch"),
}
# Login/session machinery and telemetry live under these www prefixes; account actions do not.
SESSION_PREFIXES = ("/wapi/zppassport/", "/wapi/zpCommon/", "/wapi/zpApm/", "/wapi/zpuser/")


def browser_allowed(url, method):
    p = urlsplit(url)
    host = p.hostname or ""
    try:
        valid = p.scheme == "https" and p.port in (None, 443) and not p.username and not p.password
    except ValueError:
        return False
    if not valid or not any(
        host == d or host.endswith("." + d) for d in ("zhipin.com", "bosszhipin.com", "zhipin.cn")
    ):
        return False
    if method not in ("GET", "POST", "HEAD", "OPTIONS"):
        return False
    if host != "www.zhipin.com":
        return True  # static assets, telemetry and anti-bot checks on subdomains
    if "/wapi/" in p.path:
        return (
            (method, p.path) in AUTH_ENDPOINTS
            or p.path.startswith(SESSION_PREFIXES)
            or (method == "GET" and p.path in (urlsplit(USER).path, urlsplit(DETAIL).path))
            or (method == "POST" and p.path == urlsplit(LIST).path)
        )
    return True


async def prepare_browser(context, boss):
    await context.add_init_script(INIT_SCRIPT)
    login_documents = {}
    ticket_cache = []
    boss.reset_login_ticket = lambda: ticket_cache.clear()

    async def route(r):
        request = r.request
        # blob:/data: are local object URLs resolved inside the page, never network egress.
        if request.url.startswith(("blob:", "data:")):
            return await r.continue_()
        if not browser_allowed(request.url, request.method):
            return await r.abort()
        p = urlsplit(request.url)
        # Pin the QR ticket: the page re-requests a fresh qrId on every reload, which
        # rotates the code before it can be scanned. Replaying the first response keeps
        # one valid ticket for the whole login window; reset_login_ticket clears it.
        if request.method == "POST" and p.path == "/wapi/zppassport/captcha/randkey":
            if ticket_cache:
                status, headers, body = ticket_cache[0]
                return await r.fulfill(status=status, headers=headers, body=body)
            try:
                response = await r.fetch(
                    timeout=15000,
                    max_redirects=0,
                    headers={**request.headers, "accept-encoding": "gzip"},
                )
                body = await response.body()
                body = maybe_decode(body, (response.headers.get("content-encoding") or "").lower())
                if response.status == 200 and b'"qrId"' in body:
                    headers = {
                        k: v
                        for k, v in response.headers.items()
                        if k.lower() not in ("content-length", "content-encoding")
                    }
                    ticket_cache.append((response.status, headers, body))
                    try:
                        boss.login_qr_id = json.loads(body)["zpData"]["qrId"]
                    except Exception:
                        pass
                    return await r.fulfill(status=response.status, headers=headers, body=body)
                return await r.fulfill(response=response)
            except Exception:
                try:
                    return await r.abort()
                except Exception:
                    return
        if (
            request.is_navigation_request()
            and p.hostname == "www.zhipin.com"
            and p.path == urlsplit(LOGIN).path
            and request.frame == request.frame.page.main_frame
        ):
            page = request.frame.page
            entry = login_documents.get(page)
            if entry is not None:
                # The site re-navigates this URL every few seconds; replaying the cached
                # document keeps the page rendering instead of blanking on a dead nav.
                status, headers, body = entry
                return await r.fulfill(status=status, headers=headers, body=body)
            try:
                response = await r.fetch(
                    timeout=20000,
                    max_redirects=0,
                    headers={**request.headers, "accept-encoding": "gzip"},
                )
                body = await response.body()
                body = maybe_decode(body, (response.headers.get("content-encoding") or "").lower())
                if response.status == 200 and 0 < len(body) < 2 * 1024 * 1024:
                    headers = {
                        k: v
                        for k, v in response.headers.items()
                        if k.lower() not in ("content-length", "content-encoding")
                    }
                    login_documents[page] = (response.status, headers, body)
                    return await r.fulfill(status=response.status, headers=headers, body=body)
                return await r.fulfill(response=response)
            except Exception:
                try:
                    return await r.abort()
                except Exception:
                    return
        # The page's own requests are not paced here: the sign app gives up after ~2s and would
        # never finish rendering. Pacing applies to the adapter's own request() calls only.
        if request.resource_type == "script" and (
            p.hostname == "zhipin.com" or (p.hostname or "").endswith(".zhipin.com")
        ):
            try:
                response = await r.fetch(
                    timeout=15000,
                    max_redirects=0,
                    headers={**request.headers, "accept-encoding": "gzip"},
                )
                length = response.headers.get("content-length", "0")
                if response.status == 200 and length.isdigit() and int(length) <= 3 * 1024 * 1024:
                    body = await response.body()
                    body = maybe_decode(
                        body, (response.headers.get("content-encoding") or "").lower()
                    )
                    if 0 < len(body) <= 3 * 1024 * 1024:
                        try:
                            text = body.decode("utf-8")
                            patched = login_script(text)
                        except UnicodeDecodeError:
                            patched = None
                        if patched and patched != text:
                            headers = {
                                k: v
                                for k, v in response.headers.items()
                                if k.lower() not in ("content-length", "content-encoding", "etag")
                            }
                            return await r.fulfill(
                                status=response.status, headers=headers, body=patched
                            )
                return await r.fulfill(response=response)
            except Exception:
                try:
                    return await r.abort()
                except Exception:
                    return
        return await r.continue_()

    await context.route("**/*", route)
