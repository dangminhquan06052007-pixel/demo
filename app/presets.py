"""Testing presets live here (data), never hardcoded in the UI."""

BROWSERS = [
    {"id": "chromium", "label": "Chromium", "engine": "Blink",
     "covers": "Chrome / Edge / Opera share this engine (not independent renderers)"},
    {"id": "firefox", "label": "Firefox", "engine": "Gecko",
     "covers": "Mozilla Firefox engine"},
    {"id": "webkit", "label": "WebKit", "engine": "WebKit",
     "covers": "Safari-compatible engine (not real Safari)"},
]


def _mk(category, w, h, dpr=1, mobile=False, touch=False):
    return {"id": f"{category}-{w}x{h}", "label": f"{w} × {h}", "category": category,
            "width": w, "height": h, "dpr": dpr, "mobile": mobile, "touch": touch}


PRESETS = (
    [_mk("Desktop", w, h) for w, h in [(1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)]]
    + [_mk("Laptop", w, h) for w, h in [(1280, 800), (1366, 768), (1440, 900), (1920, 1080)]]
    + [_mk("Tablet", w, h, 2, True, True) for w, h in [(768, 1024), (800, 1280), (1024, 1366)]]
    + [_mk("Mobile", w, h, 2 if w < 350 else 3, True, True)
       for w, h in [(320, 568), (375, 812), (390, 844), (430, 932)]]
)   