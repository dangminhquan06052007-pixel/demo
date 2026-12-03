"""Interactive preview: a real Playwright page driven by click/scroll/type commands,
streamed back as JPEG frames. One dedicated thread per session (sync Playwright is thread-bound)."""
import base64
import queue
import threading
import time
from concurrent.futures import Future

from playwright.sync_api import sync_playwright

from .config import LIVE_IDLE_S, NAV_TIMEOUT_MS
from .security import RequestGuard, install_guard, validate_url


class LiveSession(threading.Thread):
    def __init__(self, url, bname, w, h, dpr, mobile, touch):
        super().__init__(daemon=True)
        self.url, self.bname, self.w, self.h, self.dpr = url, bname, w, h, dpr
        self.mobile, self.touch = mobile, touch
        self.q = queue.Queue()
        self.ready = threading.Event()
        self.error = None
        self.last = time.time()

    def call(self, cmd, timeout=60):
        fut = Future()
        self.last = time.time()
        self.q.put((cmd, fut))
        return fut.result(timeout=timeout)

    def run(self):
        try:
            with sync_playwright() as pw:
                browser = getattr(pw, self.bname).launch()
                args = dict(viewport={"width": self.w, "height": self.h}, device_scale_factor=self.dpr,
                            has_touch=self.touch, service_workers="block", accept_downloads=False)
                if self.mobile and self.bname != "firefox":
                    args["is_mobile"] = True
                ctx = browser.new_context(**args)
                install_guard(ctx, RequestGuard(), [])
                page = ctx.new_page()
                try:
                    page.goto(self.url, wait_until="load", timeout=NAV_TIMEOUT_MS)
                except Exception:
                    pass
                self.ready.set()
                while True:
                    try:
                        cmd, fut = self.q.get(timeout=1)
                    except queue.Empty:
                        if time.time() - self.last > LIVE_IDLE_S:
                            break
                        continue
                    if cmd.get("op") == "close":
                        fut.set_result({})
                        break
                    try:
                        fut.set_result(self._do(page, cmd))
                    except Exception as e:
                        fut.set_exception(e)
                ctx.close()
                browser.close()
        except Exception as e:
            self.error = str(e)[:300]
            self.ready.set()

    def _do(self, page, c):
        op, err = c["op"], None
        try:
            if op == "click":
                page.mouse.click(c["x"], c["y"])
            elif op == "scroll":
                page.mouse.wheel(0, c.get("dy", 300))
            elif op == "type":
                page.keyboard.type((c.get("text") or "")[:500])
            elif op == "key":
                page.keyboard.press(c["key"])
            elif op == "goto":
                page.goto(validate_url(c["url"]), wait_until="load", timeout=NAV_TIMEOUT_MS)
            elif op == "back":
                page.go_back(timeout=15000)
        except Exception as e:
            err = str(e).split("\n")[0][:200]
        page.wait_for_timeout(300)
        jpg = page.screenshot(type="jpeg", quality=70)
        try:
            title = page.title()
        except Exception:
            title = ""
        return {"frame": base64.b64encode(jpg).decode(), "url": page.url, "title": title, "error": err}