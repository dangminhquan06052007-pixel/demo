import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db
from .config import DIFF_DIR, MAX_LIVE, MAX_TARGETS, SHOT_DIR, STATIC_DIR
from .diff import compare
from .live import LiveSession
from .presets import BROWSERS, PRESETS
from .runner import emulation_info, run_session, scan_breakpoints
from .security import UnsafeURL, validate_url

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("devscope")

app = FastAPI(title="DevScope")
pool = ThreadPoolExecutor(max_workers=2)
LIVE: dict = {}
db.init()

app.mount("/shots", StaticFiles(directory=SHOT_DIR), name="shots")
app.mount("/diffs", StaticFiles(directory=DIFF_DIR), name="diffs")


# ---------- models ----------
class Target(BaseModel):
    browser: Literal["chromium", "firefox", "webkit"]
    device: str = Field("Custom", max_length=60)
    width: int = Field(ge=200, le=7680)
    height: int = Field(ge=200, le=4320)
    dpr: float = Field(1, ge=1, le=4)
    mobile: bool = False
    touch: bool = False
    landscape: bool = False


class SessionReq(BaseModel):
    url: str
    targets: list[Target] = Field(min_length=1, max_length=MAX_TARGETS)
    full_page: bool = True


class BreakpointReq(BaseModel):
    url: str
    browser: Literal["chromium", "firefox", "webkit"] = "chromium"
    min_width: int = Field(320, ge=200, le=3000)
    max_width: int = Field(1440, ge=250, le=3840)
    step: int = Field(40, ge=10, le=400)
    height: int = Field(900, ge=300, le=2160)


class DiffReq(BaseModel):
    a: str
    b: str
    threshold: int = Field(16, ge=0, le=255)
    ignore_noise: bool = True


class LiveReq(BaseModel):
    url: str
    browser: Literal["chromium", "firefox", "webkit"] = "chromium"
    width: int = Field(1280, ge=200, le=3840)
    height: int = Field(720, ge=200, le=2160)
    dpr: float = Field(1, ge=1, le=3)
    mobile: bool = False
    touch: bool = False


class ActReq(BaseModel):
    op: Literal["click", "scroll", "type", "key", "goto", "back", "frame"]
    x: Optional[float] = None
    y: Optional[float] = None
    dy: Optional[float] = None
    text: Optional[str] = Field(None, max_length=500)
    key: Optional[str] = Field(None, max_length=30)
    url: Optional[str] = Field(None, max_length=2000)


def _safe_url(u):
    try:
        return validate_url(u)
    except UnsafeURL as e:
        raise HTTPException(400, str(e))


# ---------- API ----------
@app.get("/api/presets")
def presets():
    return {"browsers": BROWSERS, "presets": PRESETS}


@app.post("/api/sessions")
def create_session(req: SessionReq):
    url = _safe_url(req.url)
    sid = db.create_session(url, len(req.targets))
    pool.submit(run_session, sid, url, [t.model_dump() for t in req.targets], req.full_page)
    return {"id": sid}


@app.get("/api/sessions")
def sessions():
    return db.list_sessions()


@app.get("/api/sessions/{sid}")
def session(sid: str):
    s = db.get_session(sid)
    if not s:
        raise HTTPException(404, "Session not found")
    return s


@app.delete("/api/sessions/{sid}")
def delete_session(sid: str):
    db.delete_session(sid)
    return {"ok": True}


def to_markdown(s):
    L = [f"# DevScope report — {s['url']}", f"Session `{s['id']}`", "",
         "> Environments are browser-engine + viewport emulation on the server's OS. "
         "They are not genuine operating systems or physical devices.", ""]
    for r in s["results"]:
        L.append(f"## {r['browser']} · {r['device']} ({r['width']}×{r['height']} @{r['dpr']}x)")
        if r["error"]:
            L += [f"**Error:** {r['error']}", ""]
            continue
        if not r["issues"]:
            L.append("No issues detected.")
        for i in r["issues"]:
            el = f" (`{i['element']}`)" if i["element"] else ""
            L.append(f"- **[{i['severity']}] {i['name']}**{el} — {i['description']}")
            if i["suggested_investigation"]:
                L.append("  - Investigate: " + "; ".join(i["suggested_investigation"]))
            if i["suggestion"]:
                L.append(f"  - Suggestion (not applied automatically): {i['suggestion']}")
        L.append("")
    return "\n".join(L)


@app.get("/api/sessions/{sid}/export")
def export(sid: str, format: Literal["json", "md"] = "json"):
    s = db.get_session(sid)
    if not s:
        raise HTTPException(404, "Session not found")
    if format == "md":
        return PlainTextResponse(to_markdown(s), headers={"Content-Disposition": f'attachment; filename="devscope-{sid}.md"'})
    return JSONResponse(s, headers={"Content-Disposition": f'attachment; filename="devscope-{sid}.json"'})


@app.post("/api/breakpoints")
def breakpoints(req: BreakpointReq):
    url = _safe_url(req.url)
    if req.max_width <= req.min_width:
        raise HTTPException(400, "max_width must be greater than min_width")
    if (req.max_width - req.min_width) // req.step + 1 > 60:
        raise HTTPException(400, "Too many steps (max 60). Increase the step.")
    try:
        return scan_breakpoints(url, req.browser, req.min_width, req.max_width, req.step, req.height)
    except Exception as e:
        log.exception("breakpoint scan failed")
        raise HTTPException(502, str(e).split("\n")[0][:300])


@app.get("/api/results")
def results():
    return db.list_results()


@app.post("/api/diff")
def diff(req: DiffReq):
    ra, rb = db.get_result(req.a), db.get_result(req.b)
    if not ra or not rb or not ra["screenshot"] or not rb["screenshot"]:
        raise HTTPException(404, "Screenshot not found")
    name = f"{uuid.uuid4().hex[:10]}.png"
    out = compare(SHOT_DIR / ra["screenshot"], SHOT_DIR / rb["screenshot"], DIFF_DIR / name,
                  req.threshold, req.ignore_noise)
    out.update({"diff_url": f"/diffs/{name}", "a_url": f"/shots/{ra['screenshot']}", "b_url": f"/shots/{rb['screenshot']}"})
    return out


# ---------- live interactive preview ----------
def _purge():
    for k in [k for k, v in LIVE.items() if not v.is_alive()]:
        LIVE.pop(k, None)


@app.post("/api/live")
def live_start(req: LiveReq):
    _purge()
    if len(LIVE) >= MAX_LIVE:
        raise HTTPException(429, "Too many live sessions open. Close one first.")
    url = _safe_url(req.url)
    s = LiveSession(url, req.browser, req.width, req.height, req.dpr, req.mobile, req.touch)
    s.start()
    s.ready.wait(60)
    if s.error:
        raise HTTPException(502, s.error)
    lid = uuid.uuid4().hex[:10]
    LIVE[lid] = s
    out = s.call({"op": "frame"})
    out.update({"id": lid, "width": req.width, "height": req.height, "emulation": emulation_info(req.browser)})
    return out


@app.post("/api/live/{lid}/act")
def live_act(lid: str, req: ActReq):
    s = LIVE.get(lid)
    if not s or not s.is_alive():
        raise HTTPException(404, "Live session closed")
    try:
        return s.call(req.model_dump())
    except Exception as e:
        raise HTTPException(502, str(e).split("\n")[0][:300])


@app.delete("/api/live/{lid}")
def live_close(lid: str):
    s = LIVE.pop(lid, None)
    if s and s.is_alive():
        s.q.put(({"op": "close"}, __import__("concurrent.futures").futures.Future()))
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")