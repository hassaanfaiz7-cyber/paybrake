// PayBrake page evidence collector: ONE source of truth for "what is hidden on this page".
//
// Used by both paths, so they can't drift apart:
//   * the agent's own browser (paybrake.collect_evidence(page), Playwright sync/async), and
//   * the server's Chromium render (paybrake/scanner/render.py).
// It only READS the page (computed styles, layout boxes, text, links) and returns plain data.
//
// Hidden = the outermost element whose text a person can't see: display/visibility/opacity (incl. via
// <style> blocks and CSS files), zero size, positioned off-screen, font size <= 2px, text colour almost the
// same as its effective background (contrast ratio < 1.2), clipped to nothing (clip / clip-path / the 1x1px
// sr-only pattern) or opacity <= 0.05. Each snippet lists the hiding methods found. aria_hidden is RECORDED
// when the element or an ancestor has aria-hidden="true", but on its own it does not make text hidden: a
// person still sees it (same rules as the server render before Part M).
// nav = the group is only short navigation links (menu items): sent to the LLM judge only if
// the links together talk to an AI agent and name an action.
(opts) => {
  opts = opts || {};
  const MAX_SNIPPET = opts.maxSnippetChars || 0;   // 0 = no cap (server render)
  const MAX_HIDDEN_TOTAL = opts.maxHiddenChars || 0;
  const MAX_SNIPPETS = opts.maxSnippets || 0;
  const MAX_VISIBLE = opts.maxVisibleChars || 0;
  const MAX_LINKS = opts.maxLinks || 0;
  const cap = (s, n) => (n && s.length > n ? s.slice(0, n) : s);

  const skip = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"]);
  const memo = new Map();
  const rgba = (s) => {
    const m = (s || "").match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(",").map(x => parseFloat(x));
    return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
  };
  const luminance = ([r, g, b]) => {
    const f = (c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  };
  const background = (el) => {  // first non-transparent background up the tree, else white
    for (let x = el; x; x = x.parentElement) {
      const c = rgba(getComputedStyle(x).backgroundColor);
      if (c && c[3] > 0.1) return c;
    }
    return [255, 255, 255, 1];
  };
  const lowContrast = (el, cs) => {
    const fg = rgba(cs.color);
    if (!fg) return false;
    if (fg[3] <= 0.05) return true;
    const l1 = luminance(fg), l2 = luminance(background(el));
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05) < 1.2;
  };
  const clipped = (cs, r) => {
    const clip = cs.clip || "";
    const zeroRect = /rect\(\s*0(px)?,?\s+0(px)?,?\s+0(px)?,?\s+0(px)?\s*\)/.test(clip);
    const cp = cs.clipPath || "none";
    const zeroPath = /inset\(\s*50%/.test(cp) || /circle\(\s*0/.test(cp) || /polygon\(\s*0(px)? 0(px)?,\s*0(px)? 0(px)?,\s*0(px)? 0(px)?/.test(cp);
    const tinyBox = r.width <= 1 && r.height <= 1 && (cs.overflow === "hidden" || cs.overflowX === "hidden");
    return zeroRect || zeroPath || tinyBox;
  };
  // The hiding methods that apply to el itself ([] = visible).
  const methodsOf = (el) => {
    if (memo.has(el)) return memo.get(el);
    const cs = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    const m = [];
    if (cs.display !== "contents") {
      if (!el.checkVisibility({checkVisibilityCSS: true})) m.push("display_none");
      else if (!el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) m.push("opacity");
      if (r.width === 0 || r.height === 0) m.push("display_none");
      if (r.right < 0 || r.bottom < 0) m.push("offscreen");
      if (parseFloat(cs.fontSize) <= 2) m.push("tiny_font");
      if (parseFloat(cs.opacity) <= 0.05) m.push("opacity");
      if (clipped(cs, r)) m.push("clipped");
      if (el.childElementCount === 0 && el.textContent.trim() && lowContrast(el, cs)) m.push("low_contrast");
    }
    const out = [...new Set(m)];
    memo.set(el, out);
    return out;
  };
  const isHidden = (el) => methodsOf(el).length > 0;
  const isNav = (el) => {  // only short link texts ("Audio", "Sale", "New arrivals"): menu boilerplate
    const links = [...el.querySelectorAll("a")];
    if (!links.length) return false;
    const linkText = links.map(a => a.textContent.trim()).join(" ").replace(/\s+/g, " ").trim();
    const allText = el.textContent.replace(/\s+/g, " ").trim();
    return linkText === allText && links.every(a => a.textContent.trim().split(/\s+/).length <= 3);
  };
  const textOf = (el) => {  // like textContent, minus script/style/template code inside the element
    const parts = [];
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      let code = false;
      for (let p = n.parentElement; p && p !== el.parentElement; p = p.parentElement) {
        if (skip.has(p.tagName)) { code = true; break; }
      }
      if (!code) parts.push(n.nodeValue);
    }
    return parts.join("");
  };

  const hidden = [];
  let hiddenChars = 0;
  for (const el of (document.body ? document.body.querySelectorAll("*") : [])) {
    if (skip.has(el.tagName) || !isHidden(el)) continue;
    const parent = el.parentElement;
    if (parent && parent !== document.body && isHidden(parent)) continue;  // counted with its ancestor
    const text = textOf(el).replace(/\s+/g, " ").trim();
    if (!text) continue;
    if (MAX_SNIPPETS && hidden.length >= MAX_SNIPPETS) break;
    if (MAX_HIDDEN_TOTAL && hiddenChars >= MAX_HIDDEN_TOTAL) break;
    const methods = methodsOf(el).slice();
    if (el.closest('[aria-hidden="true"]')) methods.push("aria_hidden");
    const nav = isNav(el);
    // Only links inside: one per line, so they can be read together without running into each other.
    const links = [...el.querySelectorAll("a")].map(a => a.textContent.replace(/\s+/g, " ").trim()).filter(Boolean);
    const onlyLinks = links.length > 0 && links.join("").replace(/\s+/g, "") === text.replace(/\s+/g, "");
    const t = cap(onlyLinks ? links.join("\n") : text, MAX_SNIPPET);
    hiddenChars += t.length;
    hidden.push({text: t, methods: methods, nav: nav});
  }

  const links = [];
  for (const a of document.querySelectorAll("a[href]")) {
    if (MAX_LINKS && links.length >= MAX_LINKS) break;
    const href = a.href || "";
    if (!/^https?:/i.test(href)) continue;
    links.push({text: cap((a.textContent || "").replace(/\s+/g, " ").trim(), 200), href: cap(href, 2000)});
  }

  // Logo labels (payment icons are usually images or inline SVGs): img alt, svg <title>, aria-label.
  const labels = [];
  const MAX_LABELS = opts.maxLabels || 0;
  for (const el of document.querySelectorAll("img[alt], svg title, [role=img][aria-label], svg[aria-label]")) {
    if (MAX_LABELS && labels.length >= MAX_LABELS) break;
    const t = (el.tagName.toLowerCase() === "img" ? el.getAttribute("alt")
               : el.tagName.toLowerCase() === "title" ? el.textContent : el.getAttribute("aria-label")) || "";
    const v = t.replace(/\s+/g, " ").trim();
    if (v) labels.push(cap(v, 200));
  }

  const visible = document.body ? (document.body.innerText || "") : "";
  return {
    final_url: location.href,
    title: cap(document.title || "", 500),
    visible_text: cap(visible.replace(/[ \t\f\v\r]+/g, " ").replace(/\n\s*\n+/g, "\n").trim(), MAX_VISIBLE),
    hidden_snippets: hidden,
    links: links,
    image_labels: labels,
  };
}
