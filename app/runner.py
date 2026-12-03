import logging
import time
from pathlib import Path

from playwright.sync_api import TimeoutError as PWTimeout, sync_playwright

from . import db
from .analysis import ANALYZE_JS, AUTOSCROLL_JS, INIT_JS, build_issues
from .config import NAV_TIMEOUT_MS, SESSION_DEADLINE_S, SHOT_DIR
from .security import RequestGuard, install_guard

log = logging.getLogger("devscope.runner")

ENGINE = {"chromium": "Blink (Playwright Chromium build)",
          "firefox": "Gecko (Playwright Firefox build)",
          "webkit": "WebKit (Playwright WebKit build)"}


def emulation_info(bname):
    return {
        "level": "Browser-engine test + viewport/DPR emulation",
        "engine": ENGINE[bname],
        "genuine_os": False,
        "real_device": False,
        "note": "Runs on the server's own OS. This is NOT a genuine Windows/macOS/iOS/Android environment, "
                "NOT a branded Chrome/Edge/Safari install and NOT a physical device.",
    }


def _context_args(bname, t):
    w, h = t["width"], t["height"]
    if t.get("landscape") and w < h:
        w, h = h, w
    args = dict(viewport={"width": w, "height": h}, device_scale_factor=t.get("dpr", 1),
                has_touch=bool(t.get("touch")), service_workers="block", accept_downloads=False)
    notes = []
    if t.get("mobile"):
        if bname == "firefox":
            notes.append("Firefox does not support mobile-mode emulation; only viewport, DPR and touch were applied.")
        else:
            args["is_mobile"] = True
    return args, w, h, notes


def _test_target(browser, bname, t, url, sid, idx, full_page):
    t0 = time.time()
    args, w, h, notes = _context_args(bname, t)
    ctx = browser.new_context(**args)
    try:
        ctx.add_init_script(INIT_JS)
        guard, blocked = RequestGuard(), []
        install_guard(ctx, guard, blocked)
        page = ctx.new_page()
        page.set_default_timeout(15000)

        console, page_errors, failed, net = [], [], [], []

        def on_console(m):
            if m.type in ("error", "warning"):
                console.append({"type": m.type, "text": m.text[:300]})

        def on_response(r):
            try:
                size = int(r.headers.get("content-length", 0) or 0)
            except Exception:
                size = 0
            net.append({"url": r.url[:200], "status": r.status, "size": size, "type": r.request.resource_type})

        page.on("console", on_console)
        page.on("pageerror", lambda e: page_errors.append(str(e)[:300]))
        page.on("requestfailed", lambda r: failed.append({"url": r.url[:200], "failure": str(r.failure)}))
        page.on("response", on_response)

        nav_error = None
        try:
            page.goto(url, wait_until="load", timeout=NAV_TIMEOUT_MS)
        except PWTimeout:
            nav_error = f"Navigation exceeded {NAV_TIMEOUT_MS // 1000}s; results may be partial."
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except PWTimeout:
            pass
        try:
            page.evaluate(AUTOSCROLL_JS)  # trigger lazy-loaded images
        except Exception:
            pass
        page.wait_for_timeout(400)

        shot_dir = SHOT_DIR / sid
        shot_dir.mkdir(parents=True, exist_ok=True)
        path = shot_dir / f"{idx}.png"
        try:
            page.screenshot(path=str(path), full_page=full_page, timeout=20000)
        except Exception:
            page.screenshot(path=str(path), full_page=False)
        shot_ref = f"{sid}/{idx}.png"

        d = page.evaluate(ANALYZE_JS, {"light": False})
        bad = [n for n in net if n["status"] >= 400]
        big = sorted([n for n in net if n["size"] > 0], key=lambda n: -n["size"])[:5]
        viewport = f"{w}×{h}@{t.get('dpr', 1)}x"
        ctxd = {"browser": bname, "viewport": viewport, "shot": shot_ref}
        issues = build_issues(d, ctxd, {"console": console, "page_errors": page_errors, "failed": failed,
                                        "bad": bad, "blocked": blocked, "nav_error": nav_error, "big": big})
        metrics = {
            "meta": d["meta"], "typography": d["typography"], "fonts": d["fonts"], "perf": d["perf"],
            "network": {"requests": len(net), "failed": len(failed), "http_errors": len(bad),
                        "declared_bytes": sum(n["size"] for n in net), "largest": big},
            "emulation": emulation_info(bname), "notes": notes + d.get("errors", []),
        }
        return shot_ref, issues, metrics, round(time.time() - t0, 2)
    finally:
        ctx.close()


def run_session(sid, url, targets, full_page):
    start = time.time()
    try:
        groups = {}
        for i, t in enumerate(targets):
            groups.setdefault(t["browser"], []).append((i, t))
        with sync_playwright() as pw:
            for bname, items in groups.items():
                try:
                    browser = getattr(pw, bname).launch()
                except Exception as e:
                    log.exception("launch failed")
                    for i, t in items:
                        db.add_result(sid, i, t, None, [], {}, f"Cannot launch {bname}: {str(e)[:200]} "
                                      f"(did you run `playwright install {bname}`?)", 0)
                        db.bump(sid)
                    continue
                try:
                    for i, t in items:
                        if time.time() - start > SESSION_DEADLINE_S:
                            db.add_result(sid, i, t, None, [], {}, "Session time limit reached", 0)
                        else:
                            try:
                                shot, issues, metrics, dur = _test_target(browser, bname, t, url, sid, i, full_page)
                                db.add_result(sid, i, t, shot, issues, metrics, None, dur)
                            except Exception as e:
                                log.exception("target failed")
                                db.add_result(sid, i, t, None, [], {}, str(e).split("\n")[0][:300], 0)
                        db.bump(sid)
                finally:
                    browser.close()
        db.finish_session(sid, "done")
    except Exception as e:
        log.exception("session failed")
        db.finish_session(sid, "failed", str(e)[:300])


def scan_breakpoints(url, bname, wmin, wmax, step, height):
    rows = []
    with sync_playwright() as pw:
        browser = getattr(pw, bname).launch()
        try:
            ctx = browser.new_context(viewport={"width": wmax, "height": height}, service_workers="block")
            install_guard(ctx, RequestGuard(), [])
            page = ctx.new_page()
            page.goto(url, wait_until="load", timeout=NAV_TIMEOUT_MS)
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except PWTimeout:
                pass
            for w in range(wmin, wmax + 1, step):
                page.set_viewport_size({"width": w, "height": height})
                page.wait_for_timeout(200)
                d = page.evaluate(ANALYZE_JS, {"light": True})
                rows.append({
                    "width": w, "hscroll": d["hasHScroll"], "scrollWidth": d["scrollWidth"],
                    "overflow": len(d["overflow"]),
                    "overlaps": len([o for o in d["overlaps"] if o["confidence"] == "high"]),
                    "clipped": len(d["clipped"]),
                    "broken_images": len([i for i in d["images"] if i["kind"] == "broken"]),
                })
        finally:
            browser.close()
    ranges, cur = [], None
    for r in rows:
        problem = r["hscroll"] or r["overflow"] or r["overlaps"] or r["clipped"]
        if problem and cur is None:
            cur = {"from": r["width"], "to": r["width"]}
        elif problem:
            cur["to"] = r["width"]
        elif cur:
            ranges.append(cur)
            cur = None
    if cur:
        ranges.append(cur)
    return {"rows": rows, "problem_ranges": ranges}