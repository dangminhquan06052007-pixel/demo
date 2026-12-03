"""DOM/CSS/layout analysis. The JS runs inside the inspected page and returns plain data."""

INIT_JS = r"""
window.__ds = {lcp: 0, cls: 0, lcpOk: false, clsOk: false};
try { new PerformanceObserver(l => { for (const e of l.getEntries()) window.__ds.lcp = e.startTime; })
      .observe({type: 'largest-contentful-paint', buffered: true}); window.__ds.lcpOk = true; } catch (e) {}
try { new PerformanceObserver(l => { for (const e of l.getEntries()) if (!e.hadRecentInput) window.__ds.cls += e.value; })
      .observe({type: 'layout-shift', buffered: true}); window.__ds.clsOk = true; } catch (e) {}
"""

AUTOSCROLL_JS = r"""
async () => {
  const h = document.documentElement.scrollHeight;
  for (let y = 0; y < Math.min(h, 15000); y += window.innerHeight) {
    window.scrollTo(0, y);
    await new Promise(r => setTimeout(r, 120));
  }
  window.scrollTo(0, 0);
}
"""

ANALYZE_JS = r"""
(opts) => {
  const light = !!(opts && opts.light);
  const de = document.documentElement;
  const vw = de.clientWidth;
  const out = {
    hasHScroll: de.scrollWidth > vw + 1, scrollWidth: de.scrollWidth, clientWidth: vw,
    overflow: [], overlaps: [], clipped: [], images: [], typography: [], fonts: [],
    a11y: [], contrast: [], perf: null, errors: [],
    meta: {title: document.title, lang: de.lang || '', url: location.href, dpr: window.devicePixelRatio,
           innerWidth: window.innerWidth, innerHeight: window.innerHeight, docHeight: de.scrollHeight,
           ua: navigator.userAgent}
  };
  const safe = (f) => { try { f(); } catch (e) { out.errors.push(String(e)); } };
  const SKIP = new Set(['SCRIPT','STYLE','NOSCRIPT','TEMPLATE','LINK','META','HEAD','BR','WBR']);
  const OVL = new Set(['A','BUTTON','INPUT','SELECT','TEXTAREA','IMG','SVG','VIDEO','CANVAS']);
  const sel = (el) => {
    let s = el.tagName.toLowerCase();
    if (el.id) return s + '#' + el.id;
    if (typeof el.className === 'string' && el.className.trim())
      s += '.' + el.className.trim().split(/\s+/).slice(0, 3).join('.');
    return s;
  };
  const scrollParent = (el) => {
    let p = el.parentElement;
    while (p && p !== document.body && p !== de) {
      if (/(auto|scroll|hidden|clip)/.test(getComputedStyle(p).overflowX)) return p;
      p = p.parentElement;
    }
    return null;
  };
  const ownText = (el) => { for (const n of el.childNodes) if (n.nodeType === 3 && n.textContent.trim()) return true; return false; };

  const all = Array.from(document.body.querySelectorAll('*')).slice(0, 4000);
  const textEls = [], cands = [], fontMap = {};

  for (const el of all) {
    if (SKIP.has(el.tagName)) continue;
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    if (!(r.width > 1 && r.height > 1) || cs.visibility === 'hidden' || cs.display === 'none' || parseFloat(cs.opacity) === 0) continue;

    // --- horizontal overflow
    if (out.overflow.length < 25 && cs.position !== 'fixed' && r.left < vw && r.right > 0 &&
        (r.right > vw + 1 || r.left < -1) && !scrollParent(el)) {
      out.overflow.push({el: sel(el), left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width),
                         cssWidth: cs.width, minWidth: cs.minWidth, position: cs.position, display: cs.display});
    }

    const own = ownText(el);
    if (own) {
      textEls.push(el);
      const fam = cs.fontFamily.split(',')[0].replace(/["']/g, '').trim();
      const key = [fam, cs.fontSize, cs.fontWeight, cs.lineHeight, cs.letterSpacing].join('|');
      fontMap[key] = (fontMap[key] || 0) + 1;
      // --- text clipping
      if (out.clipped.length < 25) {
        const clipX = /(hidden|clip)/.test(cs.overflowX), clipY = /(hidden|clip)/.test(cs.overflowY);
        const lc = cs.getPropertyValue('-webkit-line-clamp');
        const txt = el.textContent.trim().slice(0, 60);
        if (clipX && el.scrollWidth > el.clientWidth + 1)
          out.clipped.push({el: sel(el), kind: cs.textOverflow === 'ellipsis' ? 'ellipsis-truncated' : 'horizontal-clip', scroll: el.scrollWidth, client: el.clientWidth, text: txt});
        else if (clipY && el.clientHeight > 0 && el.scrollHeight > el.clientHeight + 2 && (!lc || lc === 'none'))
          out.clipped.push({el: sel(el), kind: 'vertical-clip', scroll: el.scrollHeight, client: el.clientHeight, text: txt});
        else if (cs.display !== 'inline' && el.clientWidth > 0 && cs.overflowX === 'visible' && el.scrollWidth > el.clientWidth + 1)
          out.clipped.push({el: sel(el), kind: 'text-exceeds-container', scroll: el.scrollWidth, client: el.clientWidth, text: txt});
      }
    }
    if ((own || OVL.has(el.tagName.toUpperCase())) && cands.length < 350) cands.push({el, r, cs});
  }

  // --- element overlap (geometry + elementFromPoint verification)
  safe(() => {
    for (let i = 0; i < cands.length && out.overlaps.length < 20; i++) {
      for (let j = i + 1; j < cands.length && out.overlaps.length < 20; j++) {
        const a = cands[i], b = cands[j];
        if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
        const x1 = Math.max(a.r.left, b.r.left), y1 = Math.max(a.r.top, b.r.top);
        const x2 = Math.min(a.r.right, b.r.right), y2 = Math.min(a.r.bottom, b.r.bottom);
        const w = x2 - x1, h = y2 - y1;
        if (w <= 2 || h <= 2) continue;
        const inter = w * h, minArea = Math.min(a.r.width * a.r.height, b.r.width * b.r.height);
        if (inter < 100 || inter / minArea < 0.2) continue;
        const pos = (c) => ['absolute', 'fixed', 'sticky'].includes(c.cs.position);
        const intentional = pos(a) || pos(b);
        let covered = null;
        const cx = (x1 + x2) / 2, cy = (y1 + y2) / 2;
        if (cx >= 0 && cy >= 0 && cx < window.innerWidth && cy < window.innerHeight) {
          const top = document.elementFromPoint(cx, cy);
          if (top) {
            if (a.el.contains(top)) covered = sel(b.el);
            else if (b.el.contains(top)) covered = sel(a.el);
            else covered = sel(top);
          }
        }
        out.overlaps.push({a: sel(a.el), b: sel(b.el), area: Math.round(inter), ratio: Math.round(inter / minArea * 100),
                           confidence: intentional ? 'low' : 'high', covered});
      }
    }
  });

  // --- images
  for (const img of document.images) {
    if (out.images.length >= 30) break;
    const r = img.getBoundingClientRect();
    const src = (img.currentSrc || img.src || '').slice(0, 160);
    const isSvg = /\.svg(\?|$)/i.test(src) || src.startsWith('data:image/svg');
    if (img.complete && img.naturalWidth === 0 && src && !isSvg) { out.images.push({kind: 'broken', el: sel(img), src}); continue; }
    const p = img.parentElement;
    if (r.width > 1 && p && p.clientWidth > 0 && r.width > p.clientWidth + 1 && !scrollParent(img)) {
      out.images.push({kind: 'overflow', el: sel(img), src, width: Math.round(r.width), container: p.clientWidth});
    } else if (img.naturalWidth > 0 && r.width > 1 && r.height > 1) {
      const nat = img.naturalWidth / img.naturalHeight, rend = r.width / r.height;
      if (Math.abs(nat - rend) / nat > 0.1 && getComputedStyle(img).objectFit === 'fill')
        out.images.push({kind: 'distorted', el: sel(img), src, natural: nat.toFixed(2), rendered: rend.toFixed(2)});
    }
  }

  if (!light) {
    // --- typography + font loading
    out.typography = Object.entries(fontMap).sort((a, b) => b[1] - a[1]).slice(0, 15).map(([k, n]) => {
      const [family, size, weight, lineHeight, letterSpacing] = k.split('|');
      return {family, size, weight, lineHeight, letterSpacing, count: n};
    });
    out.distinctFamilies = new Set(Object.keys(fontMap).map(k => k.split('|')[0])).size;
    safe(() => { out.fonts = Array.from(document.fonts).slice(0, 60).map(f => ({family: f.family.replace(/["']/g, ''), weight: f.weight, status: f.status})); });

    // --- accessibility
    safe(() => {
      const A = out.a11y;
      const noAlt = Array.from(document.querySelectorAll('img:not([alt])')).filter(i => i.getAttribute('role') !== 'presentation');
      if (noAlt.length) A.push({kind: 'a11y-alt', count: noAlt.length, els: noAlt.slice(0, 5).map(sel)});
      const inputs = Array.from(document.querySelectorAll('input,select,textarea')).filter(i => !['hidden', 'submit', 'button', 'image', 'reset'].includes((i.type || '').toLowerCase()));
      const noLabel = inputs.filter(i => !(i.getAttribute('aria-label') || i.getAttribute('aria-labelledby') || i.title ||
        (i.id && document.querySelector('label[for="' + CSS.escape(i.id) + '"]')) || i.closest('label')));
      if (noLabel.length) A.push({kind: 'a11y-label', count: noLabel.length, els: noLabel.slice(0, 5).map(sel)});
      const named = (e) => (e.textContent || '').trim() || e.getAttribute('aria-label') || e.getAttribute('aria-labelledby') || e.title || e.querySelector('img[alt]:not([alt=""])') || e.querySelector('svg title');
      const noName = Array.from(document.querySelectorAll('a[href],button')).filter(e => !named(e));
      if (noName.length) A.push({kind: 'a11y-name', count: noName.length, els: noName.slice(0, 5).map(sel)});
      if (!de.lang) A.push({kind: 'a11y-lang', count: 1, els: ['html']});
      const h1 = document.querySelectorAll('h1').length;
      if (h1 !== 1) A.push({kind: 'a11y-h1', count: h1, els: []});
      if (!document.querySelector('main,[role=main]')) A.push({kind: 'a11y-main', count: 1, els: []});
      const tab = Array.from(document.querySelectorAll('[tabindex]')).filter(e => parseInt(e.getAttribute('tabindex')) > 0);
      if (tab.length) A.push({kind: 'a11y-tabindex', count: tab.length, els: tab.slice(0, 5).map(sel)});
    });

    // --- color contrast (WCAG)
    safe(() => {
      const parse = (c) => {
        const m = c.match(/rgba?\(([^)]+)\)/); if (!m) return null;
        const p = m[1].split(/[ ,\/]+/).filter(Boolean).map(parseFloat);
        return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
      };
      const bgOf = (el) => {
        const layers = []; let p = el;
        while (p) {
          const cs = getComputedStyle(p);
          if (cs.backgroundImage && cs.backgroundImage !== 'none') return null; // not measurable
          const c = parse(cs.backgroundColor);
          if (c && c.a > 0) { layers.push(c); if (c.a >= 0.99) break; }
          p = p.parentElement;
        }
        let base = {r: 255, g: 255, b: 255};
        for (let i = layers.length - 1; i >= 0; i--) {
          const l = layers[i];
          base = {r: l.r * l.a + base.r * (1 - l.a), g: l.g * l.a + base.g * (1 - l.a), b: l.b * l.a + base.b * (1 - l.a)};
        }
        return base;
      };
      const lum = (c) => { const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }; return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); };
      const seen = new Set();
      for (const el of textEls.slice(0, 300)) {
        if (out.contrast.length >= 15) break;
        const cs = getComputedStyle(el);
        const fg = parse(cs.color), bg = bgOf(el);
        if (!fg || !bg) continue;
        const f = {r: fg.r * fg.a + bg.r * (1 - fg.a), g: fg.g * fg.a + bg.g * (1 - fg.a), b: fg.b * fg.a + bg.b * (1 - fg.a)};
        const l1 = lum(f), l2 = lum(bg);
        const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
        const size = parseFloat(cs.fontSize), bold = parseInt(cs.fontWeight) >= 700;
        const need = (size >= 24 || (size >= 18.66 && bold)) ? 3 : 4.5;
        const key = cs.color + '|' + Math.round(bg.r) + Math.round(bg.g) + Math.round(bg.b) + '|' + cs.fontSize;
        if (ratio < need && !seen.has(key)) { seen.add(key); out.contrast.push({el: sel(el), ratio: Math.round(ratio * 100) / 100, need, color: cs.color, size: cs.fontSize}); }
      }
    });

    // --- performance (measured browser APIs; unsupported -> null)
    safe(() => {
      const nav = performance.getEntriesByType('navigation')[0];
      const ds = window.__ds || {};
      out.perf = {
        ttfb: nav ? Math.round(nav.responseStart) : null,
        domContentLoaded: nav ? Math.round(nav.domContentLoadedEventEnd) : null,
        load: nav ? Math.round(nav.loadEventEnd) : null,
        lcp: ds.lcpOk && ds.lcp ? Math.round(ds.lcp) : null,
        cls: ds.clsOk ? Math.round(ds.cls * 1000) / 1000 : null,
        resourceCount: performance.getEntriesByType('resource').length
      };
    });
  }
  return out;
}
"""

INVESTIGATE = {
    "h-overflow": ["Check fixed width / min-width values", "Inspect flex children (min-width:0, flex-wrap)",
                   "Review grid column definitions", "Review container padding/margins and any 100vw usage",
                   "Look for wide images, tables, <pre> blocks"],
    "el-overflow": ["Inspect the element's width and its ancestors' constraints", "Check position/transform offsets"],
    "overlap": ["Check position/z-index/margins of both elements", "Look for negative margins or fixed headers covering content"],
    "clip": ["Check overflow:hidden with fixed height/width", "Check white-space:nowrap and long unbroken words",
             "Check line-clamp / text-overflow settings"],
    "broken-image": ["Open the image URL directly", "Check the Network failures list", "Verify srcset/src paths and CORS/hotlink rules"],
    "img-overflow": ["Add max-width:100%; height:auto", "Check fixed width/height attributes"],
    "img-distort": ["Check width/height both being forced", "Consider object-fit: cover/contain"],
    "console": ["Open the page in this browser and read the full stack trace"],
    "pageerror": ["Find the failing script and the line from the stack", "Check browser-specific API usage"],
    "failed-request": ["Check the URL, DNS, CORS, mixed content, ad-blocking"],
    "http-error": ["Check the resource path and server status"],
    "font-fail": ["Check @font-face src URLs, CORS headers and format support"],
    "many-fonts": ["Consolidate typography into a small type scale"],
    "contrast": ["Compare against WCAG AA: 4.5:1 (normal) / 3:1 (large text)"],
    "large-asset": ["Compress/resize, serve modern formats, enable caching/CDN"],
    "nav-timeout": ["Page did not reach the load event in time; check slow third-party scripts"],
}

SUGGEST = {
    "h-overflow": "Try `img, video, table { max-width: 100%; }` and `.container { min-width: 0; }`; replace fixed px widths with `max-width` + `width: 100%`.",
    "el-overflow": "Replace fixed `width` with `max-width: 100%`, or add `overflow-wrap: anywhere` / `flex-wrap: wrap` on the parent.",
    "overlap": "Add spacing (margin/padding) or reflow with flex/grid; for sticky headers add `scroll-padding-top`.",
    "clip": "Use `min-height` instead of `height`, allow wrapping (`white-space: normal`), or add `overflow-wrap: anywhere`.",
    "broken-image": "Fix the image URL or add a fallback via `onerror`/`<picture>`.",
    "img-overflow": "`img { max-width: 100%; height: auto; }`",
    "img-distort": "`img { object-fit: cover; }` with an explicit aspect-ratio.",
    "contrast": "Darken the text color or lighten/darken the background until the ratio meets WCAG AA.",
    "a11y-alt": "Add meaningful `alt` text (or `alt=\"\"` for decorative images).",
    "a11y-label": "Associate a `<label for>` or add `aria-label` to each form control.",
    "a11y-name": "Give links/buttons visible text or `aria-label`.",
    "large-asset": "Compress or lazy-load; prefer WebP/AVIF and responsive `srcset`.",
}


def build_issues(d, ctx, extra):
    """Turn raw analysis + network/console data into structured issues.
    Suggestions are rule-based hints and are never applied automatically."""
    out = []

    def add(kind, name, sev, element, desc):
        out.append({"kind": kind, "name": name, "severity": sev, "browser": ctx["browser"],
                    "viewport": ctx["viewport"], "element": element or "", "description": desc,
                    "suggested_investigation": INVESTIGATE.get(kind, []),
                    "suggestion": SUGGEST.get(kind, ""), "screenshot": ctx["shot"]})

    if extra.get("nav_error"):
        add("nav-timeout", "Navigation did not complete", "high", "", extra["nav_error"])
    if d.get("hasHScroll"):
        add("h-overflow", "Horizontal overflow", "high", (d["overflow"][0]["el"] if d["overflow"] else "html"),
            f"Document scrollWidth {d['scrollWidth']}px exceeds viewport width {d['clientWidth']}px.")
    for o in d.get("overflow", [])[:10]:
        add("el-overflow", "Element exceeds viewport", "medium", o["el"],
            f"Spans x={o['left']}..{o['right']} (width {o['width']}px, css width {o['cssWidth']}, min-width {o['minWidth']}, position {o['position']}).")
    for o in d.get("overlaps", [])[:10]:
        sev = "medium" if o["confidence"] == "high" else "info"
        cov = f" Top element at overlap center: covers `{o['covered']}`." if o.get("covered") else ""
        note = "" if o["confidence"] == "high" else " Likely intentional (absolute/fixed/sticky positioning)."
        add("overlap", "Elements overlap", sev, f"{o['a']}  ×  {o['b']}",
            f"{o['ratio']}% of the smaller element overlaps ({o['area']}px²).{cov}{note}")
    for c in d.get("clipped", [])[:10]:
        sev = "low" if c["kind"] in ("ellipsis-truncated", "text-exceeds-container") else "medium"
        add("clip", f"Text clipping ({c['kind']})", sev, c["el"],
            f"Content size {c['scroll']}px vs box {c['client']}px. Text: “{c['text']}”")
    for im in d.get("images", []):
        if im["kind"] == "broken":
            add("broken-image", "Broken image", "high", im["el"], f"Image failed to load: {im['src']}")
        elif im["kind"] == "overflow":
            add("img-overflow", "Image overflows container", "medium", im["el"],
                f"Rendered {im['width']}px in a {im['container']}px container.")
        else:
            add("img-distort", "Image aspect ratio distorted", "low", im["el"],
                f"Natural ratio {im['natural']} vs rendered {im['rendered']}.")
    for f in d.get("fonts", []):
        if f["status"] == "error":
            add("font-fail", "Font failed to load", "medium", f["family"], f"@font-face '{f['family']}' (weight {f['weight']}) failed.")
    if d.get("distinctFamilies", 0) > 6:
        add("many-fonts", "Inconsistent typography", "low", "", f"{d['distinctFamilies']} different font families are used for text.")
    for a in d.get("a11y", []):
        k = a["kind"]
        els = ", ".join(a["els"])
        table = {
            "a11y-alt": ("Missing alt attributes", "medium", f"{a['count']} <img> without alt."),
            "a11y-label": ("Form controls without labels", "medium", f"{a['count']} controls lack an accessible label."),
            "a11y-name": ("Links/buttons without accessible name", "medium", f"{a['count']} elements have no text/aria-label."),
            "a11y-lang": ("Missing <html lang>", "low", "Screen readers can't pick the right language."),
            "a11y-h1": ("Heading structure", "low", f"Found {a['count']} <h1> elements (expected 1)."),
            "a11y-main": ("No <main> landmark", "low", "Add a <main> element for semantic navigation."),
            "a11y-tabindex": ("Positive tabindex", "low", f"{a['count']} elements use tabindex > 0, which breaks natural keyboard order."),
        }
        if k in table:
            name, sev, desc = table[k]
            add(k, name, sev, els, desc)
    for c in d.get("contrast", []):
        add("contrast", "Insufficient color contrast", "medium" if c["ratio"] < 3 else "low", c["el"],
            f"Ratio {c['ratio']}:1 (needs {c['need']}:1), color {c['color']}, font-size {c['size']}.")
    seen = set()
    for m in extra.get("page_errors", []):
        if m not in seen:
            seen.add(m); add("pageerror", "JavaScript exception", "high", "", m)
    for m in extra.get("console", []):
        if m["text"] not in seen:
            seen.add(m["text"])
            add("console", f"Console {m['type']}", "medium" if m["type"] == "error" else "low", "", m["text"])
    for f in extra.get("failed", [])[:15]:
        add("failed-request", "Network request failed", "medium", f["url"], f"{f['failure']}")
    for b in extra.get("bad", [])[:15]:
        add("http-error", f"HTTP {b['status']} response", "medium" if b["type"] in ("script", "stylesheet", "image", "font") else "low",
            b["url"], f"{b['type']} request returned status {b['status']}.")
    for b in extra.get("blocked", [])[:5]:
        add("blocked", "Request blocked by SSRF guard", "info", b, "A request to a non-public address was blocked by DevScope.")
    for b in extra.get("big", []):
        if b["size"] > 1_000_000:
            add("large-asset", "Large asset", "low", b["url"], f"{b['type']} ≈ {b['size'] // 1024} KB (from Content-Length).")
    return out