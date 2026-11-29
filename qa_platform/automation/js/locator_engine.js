// SkyGuard Universal Element Identification Engine (23.16.0), window.__sgLocator.
//
// One engine for every part of SkyGuard that records or finds elements: Guided Browser Automation (recorder and
// playback), self-healing, AI-Driven / Hybrid automation, the Workflow Operator and the offline Edge / Chrome
// extension. It never changes the page and never clicks anything: it only reads the DOM and the accessibility
// semantics the browser exposes, through the Playwright / extension content-script that injected it.
//
//   actionable(eventOrPath) -> the control a person meant (the button around the SVG icon they clicked, the row
//                              action around a <span>, the custom dropdown around its arrow ...)
//   describe(el)            -> the element's fingerprint: role, accessible name, text, stable attributes, label,
//                              container, table row key and column, nearby text, shadow-DOM hosts, and a ranked list
//                              of independent locators (each with how many elements it matches now)
//   find(fp, opts)          -> the elements of the current page that best match a recorded fingerprint, scored,
//                              each with a unique locator (used by playback when the recorded locators fail)
//
// Locators are strings Playwright understands (page.locator(...)): css (pierces open shadow DOM), role=, text=,
// xpath= (never used across a shadow boundary), and "A >> B" chains for "B inside A" (a button in a row, a field in a
// form section). Fixed X/Y positions are never produced.
(() => {
  if (window.__sgLocator) return;
  const VERSION = 2;
  const clean = (s, n = 80) => (s || "").replace(/\s+/g, " ").trim().slice(0, n);
  const q = (v) => JSON.stringify(v);
  // ids / classes / names written by frameworks or generated per build or per visit
  const GENERATED = [/\d{4,}/, /^[0-9]/, /[a-f0-9]{8,}/i, /^(ember|ext-|gwt-|j_id|yui_|react-select-\d|mui-\d|rc_|headlessui-|radix-|:r[0-9a-z]+:|__)/i,
    // a hash-like tail mixes letters and digits ("x-ivdi2ws", "_a1B2c"); "login-button" or "user_email" are words
    /[-_](?=[a-z]*\d)(?=\d*[a-z])[a-z0-9]{5,}$/i, /(^|[-_])(css|sc|jsx|emotion|styled)-[a-z0-9]+/i, /^ng-(tns|star|c\d)/i,
    /_(?=[a-zA-Z]*\d)[a-zA-Z0-9]{5}$/];
  const looksGenerated = (v) => !v || v.length > 60 || GENERATED.some((rx) => rx.test(v));
  const STABLE_ATTRS = ["data-testid", "data-test", "data-qa", "data-cy", "data-test-id", "data-automation-id", "data-e2e"];
  const INTERACTIVE_ROLES = new Set(["button", "link", "checkbox", "radio", "switch", "tab", "menuitem", "menuitemcheckbox",
    "menuitemradio", "option", "combobox", "textbox", "searchbox", "spinbutton", "slider", "treeitem", "gridcell", "row", "listbox"]);
  const CONTAINER_ROLES = new Set(["dialog", "alertdialog", "form", "region", "navigation", "toolbar", "menu", "menubar", "listbox",
    "grid", "table", "tabpanel", "tablist", "banner", "contentinfo", "complementary", "search", "group", "radiogroup", "tree"]);

  // ---- tree walking across open shadow roots --------------------------------------------------------------------
  const parentOf = (n) => n.parentElement || (n.getRootNode && n.getRootNode().host) || null;
  function hostChain(el) {
    const hosts = [];
    for (let r = el.getRootNode && el.getRootNode(); r && r.host; r = r.host.getRootNode && r.host.getRootNode()) hosts.unshift(r.host);
    return hosts;
  }
  function* walkAll(root, depth = 0) {
    for (const el of root.querySelectorAll("*")) {
      yield el;
      if (el.shadowRoot && depth < 6) yield* walkAll(el.shadowRoot, depth + 1);
    }
  }
  // css that pierces open shadow roots, like Playwright's css engine
  function qsaDeep(sel, root = document, depth = 0) {
    let out = [];
    try { out = [...root.querySelectorAll(sel)]; } catch (e) { return []; }
    for (const el of root.querySelectorAll("*")) if (el.shadowRoot) out = out.concat(qsaDeep(sel, el.shadowRoot, depth + 1));
    if (!out.length && depth === 0) out = pierce(sel, root);
    return [...new Set(out)];
  }
  // the descendant combinator crosses open shadow roots, as in Playwright's css engine ("#actions button.go" finds
  // the button inside the #actions host's shadow root)
  function splitDescendant(sel) {
    const parts = [];
    let cur = "", depthB = 0, quote = null;
    for (let i = 0; i < sel.length; i += 1) {
      const ch = sel[i];
      if (quote) { cur += ch; if (ch === quote && sel[i - 1] !== "\\") quote = null; continue; }
      if (ch === '"' || ch === "'") { quote = ch; cur += ch; continue; }
      if (ch === "[" || ch === "(") depthB += 1;
      if (ch === "]" || ch === ")") depthB -= 1;
      if (ch === " " && depthB === 0) {
        const before = cur.trimEnd().slice(-1), after = sel.slice(i + 1).trimStart()[0];
        if (cur.trim() && ![">", "+", "~"].includes(before) && ![">", "+", "~"].includes(after)) { parts.push(cur.trim()); cur = ""; continue; }
      }
      cur += ch;
    }
    if (cur.trim()) parts.push(cur.trim());
    return parts;
  }
  function pierce(sel, root = document, hops = 0) {
    const parts = splitDescendant(sel);
    if (parts.length < 2 || hops > 4) return [];
    const out = [];
    for (let k = 1; k < parts.length; k += 1) {
      const left = parts.slice(0, k).join(" "), right = parts.slice(k).join(" ");
      let hosts = [];
      try { hosts = [...root.querySelectorAll(left)].filter((h) => h.shadowRoot); } catch (e) { continue; }
      for (const h of hosts) {
        try { out.push(...h.shadowRoot.querySelectorAll(right)); } catch (e) { /* not css */ }
        out.push(...pierce(right, h.shadowRoot, hops + 1));
      }
    }
    return [...new Set(out)];
  }

  // ---- semantics -----------------------------------------------------------------------------------------------
  function role(el) {
    const r = el.getAttribute && el.getAttribute("role");
    if (r) return r.split(" ")[0];
    const t = el.tagName.toLowerCase();
    if (t === "button" || (t === "input" && ["button", "submit", "reset", "image"].includes(el.type)) || t === "summary") return "button";
    if (t === "a" && el.hasAttribute("href")) return "link";
    if (t === "input" && el.type === "checkbox") return "checkbox";
    if (t === "input" && el.type === "radio") return "radio";
    if (t === "input" && el.type === "range") return "slider";
    if (t === "input" && el.type === "number") return "spinbutton";
    if (t === "input" && el.type === "search") return "searchbox";
    if (t === "select") return el.multiple || el.size > 1 ? "listbox" : "combobox";
    if (t === "option") return "option";
    if (t === "textarea" || (t === "input" && !["hidden", "file", "color", "submit", "reset", "button", "image"].includes(el.type))) return "textbox";
    if (t === "img" && el.getAttribute("alt")) return "img";
    if (/^h[1-6]$/.test(t)) return "heading";
    if (t === "tr") return "row";
    if (t === "td") return "cell";
    if (t === "th") return "columnheader";
    if (t === "li") return "listitem";
    if (t === "dialog") return "dialog";
    if (t === "form") return "form";
    if (t === "nav") return "navigation";
    if (t === "table") return "table";
    return null;
  }
  function byIds(ids, root) {
    return (ids || "").split(/\s+/).filter(Boolean).map((id) => (root.getElementById ? root.getElementById(id) : document.getElementById(id)))
      .filter(Boolean).map((n) => clean(n.textContent)).join(" ").trim();
  }
  function labelOf(el) {
    const root = el.getRootNode ? el.getRootNode() : document;
    if (el.labels && el.labels.length) return clean([...el.labels].map((l) => l.textContent).join(" "));
    const by = el.getAttribute && el.getAttribute("aria-labelledby");
    if (by) { const t = byIds(by, root); if (t) return clean(t); }
    const wrap = el.closest && el.closest("label");
    if (wrap) return clean(wrap.textContent);
    if (!["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName) && !["combobox", "textbox", "listbox"].includes(role(el) || "")) return null;
    // a form group whose label has no "for": the nearest ancestor holding one label and this one field
    let node = parentOf(el);
    for (let i = 0; node && i < 5; i += 1, node = parentOf(node)) {
      if (!node.querySelectorAll) break;
      const labels = [...node.querySelectorAll("label,[class*=label i]:not(input):not(button)")].filter((l) => !l.contains(el) && clean(l.textContent) && clean(l.textContent).length < 60);
      const fields = [...node.querySelectorAll("input:not([type=hidden]),textarea,select,[role=combobox],[contenteditable=true]")];
      if (labels.length === 1 && fields.length === 1) return clean(labels[0].textContent);
      if (labels.length > 1 || fields.length > 1) break;
    }
    return null;
  }
  function svgTitle(el) {
    const t = el.querySelector && el.querySelector("svg title, svg desc");
    return t ? clean(t.textContent) : "";
  }
  function text(el) {
    if (el.tagName === "INPUT") return ["button", "submit", "reset"].includes(el.type) ? clean(el.value) : "";
    if (["TEXTAREA", "SELECT"].includes(el.tagName)) return "";
    return clean(el.innerText !== undefined && el.innerText !== null ? el.innerText : el.textContent, 120);
  }
  function name(el) {
    const aria = el.getAttribute && el.getAttribute("aria-label");
    if (aria) return clean(aria);
    const by = el.getAttribute && el.getAttribute("aria-labelledby");
    if (by) { const t = byIds(by, el.getRootNode ? el.getRootNode() : document); if (t) return clean(t); }
    const lab = labelOf(el);
    if (lab) return lab;
    if (el.tagName === "IMG") return clean(el.getAttribute("alt"));
    const r = role(el);
    if (["textbox", "searchbox", "combobox", "spinbutton"].includes(r || "")) return clean(el.getAttribute("placeholder") || el.getAttribute("title"));
    const t = text(el);
    if (t) return clean(t, 80);
    const img = el.querySelector && el.querySelector("img[alt]");
    return clean(svgTitle(el) || el.getAttribute("title") || (img && img.getAttribute("alt")) || "");
  }
  function visible(el) {
    if (!el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const st = getComputedStyle(el);
    return st.visibility !== "hidden" && st.display !== "none" && Number(st.opacity) > 0.02;
  }
  const enabled = (el) => !(el.disabled || (el.getAttribute && el.getAttribute("aria-disabled") === "true"));

  // ---- 1. the element a person actually meant ------------------------------------------------------------------
  function strong(el) {
    if (!el || el.nodeType !== 1) return false;
    if (el.matches("a[href],button,input:not([type=hidden]),select,textarea,summary,option,[contenteditable=''],[contenteditable=true]")) return true;
    const r = el.getAttribute("role");
    if (r && INTERACTIVE_ROLES.has(r)) return true;
    if (el.hasAttribute("onclick") || el.hasAttribute("ng-click") || el.hasAttribute("@click") || el.hasAttribute("v-on:click")) return true;
    const ti = el.getAttribute("tabindex");
    return ti !== null && Number(ti) >= 0 && !["BODY", "HTML"].includes(el.tagName);
  }
  const pointer = (el) => { try { return getComputedStyle(el).cursor === "pointer"; } catch (e) { return false; } };
  const area = (el) => { const r = el.getBoundingClientRect(); return r.width * r.height; };
  const DECOR = new Set(["svg", "path", "use", "g", "circle", "rect", "polygon", "line", "polyline", "ellipse", "i", "img", "span", "b", "strong", "em", "small", "font", "picture", "label"]);
  function actionable(input) {
    const path = Array.isArray(input) ? input : input && input.composedPath ? input.composedPath() : [input];
    const els = path.filter((n) => n && n.nodeType === 1);
    if (!els.length) return null;
    // a native or ARIA control anywhere close above the pressed node wins (the button around the svg <path>)
    for (let i = 0; i < Math.min(els.length, 10); i += 1) {
      const n = els[i];
      if (["BODY", "HTML"].includes(n.tagName)) break;
      if (strong(n)) {
        // a <label> for a control: the control is what is used
        if (n.tagName === "LABEL" && n.control) return n.control;
        return n;
      }
    }
    // a framework control without semantics (a <div> with a JavaScript click handler): the outermost element of the
    // chain of "hand" cursors that is still about the size of what was pressed (not the whole card or page)
    const first = els[0];
    let best = null;
    const base = Math.max(area(first), 1);
    for (let i = 0; i < Math.min(els.length, 8); i += 1) {
      const n = els[i];
      if (["BODY", "HTML"].includes(n.tagName)) break;
      if (!pointer(n)) { if (best) break; continue; }
      const r = n.getBoundingClientRect();
      if (r.width > 700 || r.height > 320 || area(n) > base * 40) break;
      best = n;
    }
    if (best) return best;
    // decoration (svg, icon font, span) inside something small: its parent element
    let n = first;
    while (n && DECOR.has(n.tagName.toLowerCase()) && parentOf(n) && !["BODY", "HTML"].includes(parentOf(n).tagName)) n = parentOf(n);
    return n || first;
  }

  // ---- 2. where the element is: container, table row, section ------------------------------------------------
  function headingNear(container) {
    const h = container.querySelector && container.querySelector("h1,h2,h3,h4,h5,h6,[role=heading],legend,caption,.card-title,.panel-title,.modal-title");
    return h ? clean(h.textContent, 60) : "";
  }
  function containerOf(el) {
    for (let n = parentOf(el), i = 0; n && i < 12; n = parentOf(n), i += 1) {
      if (["BODY", "HTML"].includes(n.tagName)) break;
      const r = role(n);
      const id = n.id && !looksGenerated(n.id) ? n.id : "";
      const tid = STABLE_ATTRS.map((a) => n.getAttribute(a)).find(Boolean) || "";
      const aria = n.getAttribute("aria-label") || (n.getAttribute("aria-labelledby") ? byIds(n.getAttribute("aria-labelledby"), n.getRootNode()) : "");
      const named = (r && CONTAINER_ROLES.has(r)) || ["FORM", "FIELDSET", "SECTION", "DIALOG", "NAV", "ASIDE", "HEADER", "FOOTER", "TABLE"].includes(n.tagName);
      if (tid || id || (named && (aria || headingNear(n)))) {
        return { tag: n.tagName.toLowerCase(), role: r, id: id || null, test_id: tid || null, name: clean(aria, 60) || headingNear(n) || null, el: n };
      }
    }
    return null;
  }
  // a repeated item: table row, grid row, list item, card in a list of similar cards
  function rowOf(el) {
    for (let n = parentOf(el), i = 0; n && i < 10; n = parentOf(n), i += 1) {
      if (["BODY", "HTML", "TABLE", "TBODY"].includes(n.tagName)) break;
      const r = role(n);
      const p = n.parentElement;
      const repeated = p && [...p.children].filter((c) => c.tagName === n.tagName && (c.className || "") === (n.className || "")).length >= 2;
      if (n.tagName === "TR" || r === "row" || ((n.tagName === "LI" || r === "listitem" || r === "article") && repeated) || (repeated && p.children.length >= 3 && area(n) < 400000 && clean(n.innerText).length > 2)) {
        return n;
      }
    }
    return null;
  }
  // the words of a row that tell it apart from its sibling rows (a trip number, a name): its business key
  function rowKey(row, el) {
    const p = row.parentElement;
    const siblings = p ? [...p.children].filter((c) => c !== row && c.tagName === row.tagName) : [];
    const cells = row.tagName === "TR" ? [...row.cells] : [...row.querySelectorAll("[role=cell],[role=gridcell],td,span,div,a,b,strong,p,h1,h2,h3,h4,h5,h6")].filter((c) => !c.children.length || c.children.length === 1);
    for (const c of cells) {
      if (c.contains(el)) continue;
      const t = clean(c.innerText || c.textContent, 60);
      if (!t || t.length < 2 || /^(edit|delete|view|open|select|remove|details|book|more|actions?)$/i.test(t)) continue;
      if (!siblings.some((s) => clean(s.innerText || s.textContent, 2000).includes(t))) return t;
    }
    return null;
  }
  function columnOf(el) {
    const cell = el.closest && el.closest("td,th,[role=cell],[role=gridcell]");
    if (!cell) return null;
    const table = cell.closest("table,[role=grid],[role=table]");
    if (!table) return null;
    const idx = cell.cellIndex !== undefined ? cell.cellIndex : [...cell.parentElement.children].indexOf(cell);
    const head = table.querySelector("thead tr, tr:first-child, [role=row]:first-child");
    if (!head) return null;
    const h = head.children[idx];
    return h && h !== cell ? clean(h.textContent, 40) : null;
  }
  function nearbyText(el) {
    for (let n = el, i = 0; n && i < 4; n = parentOf(n), i += 1) {
      for (let s = n.previousElementSibling; s; s = s.previousElementSibling) {
        if (["INPUT", "TEXTAREA", "SELECT", "SCRIPT", "STYLE"].includes(s.tagName)) continue;
        const t = clean(s.innerText || s.textContent, 60);
        if (t) return t;
      }
    }
    return null;
  }

  // ---- 3. locators ------------------------------------------------------------------------------------------------
  const count = (sel) => {
    try {
      if (sel.startsWith("xpath=")) return document.evaluate(`count(${sel.slice(6)})`, document, null, XPathResult.NUMBER_TYPE, null).numberValue;
      if (sel.startsWith("role=") || sel.startsWith("text=") || sel.includes(" >> ")) return resolveSelector(sel).length;
      return qsaDeep(sel.startsWith("css=") ? sel.slice(4) : sel).length;
    } catch (e) { return 0; }
  };
  // a small evaluator for the selector forms produced here (the extension has no Playwright to run them)
  function resolveSelector(sel, scope = null) {
    const parts = sel.split(" >> ");
    let roots = scope ? [scope] : [document];
    for (const part of parts) {
      const next = [];
      for (const root of roots) next.push(...matchPart(part, root));
      roots = [...new Set(next)];
      if (!roots.length) break;
    }
    return roots;
  }
  function within(root) {
    const all = [];
    const start = root.nodeType === 9 ? root : root;
    if (start.nodeType === 1) { for (const el of walkAll(start)) all.push(el); }
    else for (const el of walkAll(document)) all.push(el);
    return all;
  }
  function matchPart(part, root) {
    let m = part.match(/^role=([a-z]+)(?:\[name=("(?:[^"\\]|\\.)*")\])?$/);
    if (m) {
      const want = m[2] ? JSON.parse(m[2]).toLowerCase() : null;
      return within(root).filter((el) => role(el) === m[1] && (!want || name(el).toLowerCase() === want) && visible(el));
    }
    m = part.match(/^text=("(?:[^"\\]|\\.)*")$/);
    if (m) {
      const want = JSON.parse(m[1]);
      const hits = within(root).filter((el) => clean(el.innerText || el.textContent, 200) === want && visible(el));
      return hits.filter((el) => !hits.some((o) => o !== el && el.contains(o))); // the innermost element with the text
    }
    m = part.match(/^text=(.+)$/);
    if (m) {  // Playwright's unquoted text=: case-insensitive, part of the text, the innermost element that has it
      const want = clean(m[1], 200).toLowerCase();
      const hits = within(root).filter((el) => clean(el.innerText || el.textContent, 400).toLowerCase().includes(want) && visible(el));
      return hits.filter((el) => !hits.some((o) => o !== el && el.contains(o)));
    }
    if (part.startsWith("xpath=")) {
      const out = [];
      try {
        const r = document.evaluate(part.slice(6), root.nodeType === 1 ? root : document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
        for (let i = 0; i < r.snapshotLength; i += 1) out.push(r.snapshotItem(i));
      } catch (e) { /* invalid */ }
      return out;
    }
    const css = part.startsWith("css=") ? part.slice(4) : part;
    const has = css.match(/^(.*?):has-text\(("(?:[^"\\]|\\.)*")\)(.*)$/);
    if (has) {
      const want = JSON.parse(has[2]);
      return qsaDeep(has[1] + has[3], root.nodeType === 1 ? root : document).filter((el) => clean(el.innerText || el.textContent, 4000).includes(want));
    }
    return qsaDeep(css, root.nodeType === 1 ? root : document);
  }
  function cssStep(n) {
    let part = n.tagName.toLowerCase();
    const p = n.parentElement || (n.parentNode && n.parentNode.nodeType === 11 ? n.parentNode : null); // a shadow root
    if (p) {
      const same = [...p.children].filter((c) => c.tagName === n.tagName);
      if (same.length > 1) part += `:nth-of-type(${same.indexOf(n) + 1})`;
    }
    return part;
  }
  function stableSelf(n) {
    for (const a of STABLE_ATTRS) { const v = n.getAttribute(a); if (v) return `[${a}=${q(v)}]`; }
    if (n.id && !looksGenerated(n.id)) return `#${CSS.escape(n.id)}`;
    return null;
  }
  // css from the nearest ancestor with a stable identity (never longer than 4 steps), inside the same shadow root
  function anchoredCss(el) {
    const parts = [];
    let n = el;
    for (let i = 0; n && n.nodeType === 1 && i < 5; i += 1) {
      const own = stableSelf(n);
      if (own) { parts.unshift(own); return parts.join(" > "); }
      parts.unshift(cssStep(n));
      if (!n.parentElement) break; // the top of a shadow root
      n = n.parentElement;
    }
    return null;
  }
  function fullCss(el) {
    const parts = [];
    let n = el;
    while (n && n.nodeType === 1 && parts.length < 8) {
      const own = stableSelf(n);
      if (own) { parts.unshift(own); break; }
      parts.unshift(cssStep(n));
      n = n.parentElement;
    }
    return parts.join(" > ");
  }
  function hostSelector(host) {
    return stableSelf(host) || host.tagName.toLowerCase();
  }
  // Playwright's css engine pierces open shadow roots: "host-tag inner-css" finds an element inside the host's root
  const inShadow = (el) => hostChain(el).length > 0;

  function locators(el, fp) {
    const out = [];
    const add = (kind, selector, weight) => {
      if (!selector || out.some((x) => x.selector === selector)) return;
      const c = count(selector);
      if (c >= 1) out.push({ kind, selector, count: c, weight });
    };
    const t = el.tagName.toLowerCase();
    for (const a of STABLE_ATTRS) { const v = el.getAttribute(a); if (v) add("test_id", `[${a}=${q(v)}]`, 1.0); }
    if (el.id && !looksGenerated(el.id)) add("id", `#${CSS.escape(el.id)}`, 0.96);
    const r = fp.role, nm = fp.name;
    const nameStable = nm && nm.length <= 60 && !/\d{3,}/.test(nm.replace(/\b(19|20)\d\d\b/g, ""));
    if (r && nm && nameStable && INTERACTIVE_ROLES.has(r)) add("role", `role=${r}[name=${q(nm)}]`, 0.88);
    if (fp.label && ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName)) {
      if (!inShadow(el) && !fp.label.includes('"')) add("label", `xpath=//label[normalize-space()=${q(fp.label)}]/following::${t}[1]`, 0.7);
    }
    const attr = (a, kind, w) => { const v = el.getAttribute(a); if (v && !looksGenerated(v) && v.length <= 80) add(kind, `${t}[${a}=${q(v)}]`, w); };
    attr("name", "name", 0.9);
    attr("placeholder", "placeholder", 0.8);
    attr("aria-label", "aria_label", 0.85);
    attr("title", "title", 0.75);
    attr("alt", "alt", 0.75);
    if (t === "a") { const h = el.getAttribute("href"); if (h && !/^javascript:|^#$/.test(h) && h.length < 120 && !looksGenerated(h.split("?")[0].split("/").pop() || "")) add("href", `a[href=${q(h)}]`, 0.7); }
    if (t === "input" && el.type && !["text"].includes(el.type)) {
      const v = el.getAttribute("value");
      if (["submit", "button", "reset"].includes(el.type) && v) add("value", `input[type=${q(el.type)}][value=${q(v)}]`, 0.8);
    }
    for (const a of el.getAttributeNames ? el.getAttributeNames() : []) {
      if (a.startsWith("data-") && !STABLE_ATTRS.includes(a) && !/(id|key|index|uid|uuid|row|reactid|v-|ng)/i.test(a)) {
        const v = el.getAttribute(a);
        if (v && v.length <= 40 && !looksGenerated(v)) add("data_attr", `${t}[${a}=${q(v)}]`, 0.72);
      }
    }
    const txt = fp.text && fp.text.length <= 50 && !/\n/.test(fp.text) ? fp.text : null;
    if (txt) add("text", `text=${q(txt)}`, 0.68);
    // relationships: the element inside its row (business key), its named container, its section
    const inner = (r && nm && nameStable && INTERACTIVE_ROLES.has(r)) ? `role=${r}[name=${q(nm)}]` : txt ? `text=${q(txt)}` : null;
    if (fp.row_key && inner) {
      const rowTag = fp._row ? fp._row.tagName.toLowerCase() : "tr";
      add("row", `css=${rowTag}:has-text(${q(fp.row_key)}) >> ${inner}`, 0.9);
    }
    if (fp.container && inner) {
      const c = fp.container;
      const cs = c.test_id ? `[${STABLE_ATTRS.find((a) => fp._container.getAttribute(a) === c.test_id) || "data-testid"}=${q(c.test_id)}]`
        : c.id ? `#${CSS.escape(c.id)}` : c.role && c.name && CONTAINER_ROLES.has(c.role) && fp._container.getAttribute("aria-label") ? `role=${c.role}[name=${q(c.name)}]`
          : c.name ? `css=${c.tag}:has-text(${q(c.name)})` : null;
      if (cs) add("container", `${cs} >> ${inner}`, 0.86);
    }
    const anchored = anchoredCss(el);
    if (anchored) add("css_anchored", inShadow(el) ? `${hostChain(el).map(hostSelector).join(" ")} ${anchored}` : anchored, 0.55);
    const full = fullCss(el);
    add("css_path", inShadow(el) ? `${hostChain(el).map(hostSelector).join(" ")} ${full}` : full, 0.3);
    // rank: unique first, then by how stable the kind of locator is
    out.sort((a, b) => (a.count === 1) === (b.count === 1) ? b.weight - a.weight : a.count === 1 ? -1 : 1);
    return out;
  }

  // ---- 4. the fingerprint ---------------------------------------------------------------------------------------
  function describe(el) {
    const fp = {
      fp_version: VERSION,
      tag: el.tagName.toLowerCase(),
      role: role(el),
      name: name(el) || null,
      text: text(el) || null,
      element_id: el.id || null,
      test_id: STABLE_ATTRS.map((a) => el.getAttribute(a)).find(Boolean) || null,
      label: labelOf(el),
      placeholder: el.getAttribute("placeholder"),
      input_type: el.tagName === "INPUT" ? el.type : null,
      classes: [...(el.classList || [])].filter((c) => !looksGenerated(c)).slice(0, 6),
      href: el.getAttribute("href"),
      title: el.getAttribute("title"),
      nearby_text: nearbyText(el),
      shadow_path: hostChain(el).map(hostSelector),
      shadow_host: null,
      column: columnOf(el),
      row_key: null,
      container: null,
      interactive: strong(el) || pointer(el),
      editable: el.isContentEditable || ["INPUT", "TEXTAREA"].includes(el.tagName),
    };
    fp.shadow_host = fp.shadow_path.length ? fp.shadow_path[fp.shadow_path.length - 1] : null;
    const row = rowOf(el);
    if (row) { fp.row_key = rowKey(row, el); fp._row = row; }
    const c = containerOf(el);
    if (c) { fp._container = c.el; fp.container = { tag: c.tag, role: c.role, id: c.id, test_id: c.test_id, name: c.name }; }
    const parent = parentOf(el);
    fp.parent = parent ? shortDesc(parent) : null;
    fp.ancestors = [];
    for (let n = parent ? parentOf(parent) : null; n && fp.ancestors.length < 4; n = parentOf(n)) {
      if (["BODY", "HTML"].includes(n.tagName)) break;
      fp.ancestors.push(shortDesc(n));
    }
    const sib = (n) => !n ? null : ["INPUT", "TEXTAREA", "SELECT"].includes(n.tagName) ? shortDesc(n) : clean(n.innerText || n.textContent, 40) || shortDesc(n);
    fp.siblings = [sib(el.previousElementSibling), sib(el.nextElementSibling)].filter(Boolean);
    const form = el.closest && el.closest("form");
    fp.form = form ? (form.getAttribute("name") || (form.id && !looksGenerated(form.id) ? form.id : "") || form.getAttribute("aria-label") || "form") : null;
    fp.locators = locators(el, fp);
    delete fp._row; delete fp._container;
    const unique = fp.locators.filter((l) => l.count === 1);
    fp.selector = (unique[0] || fp.locators[0] || { selector: fullCss(el) }).selector;
    fp.alternates = fp.locators.map((l) => l.selector).filter((s) => s !== fp.selector).slice(0, 6);
    return fp;
  }
  function shortDesc(n) {
    if (!n || n.nodeType !== 1) return null;
    const t = n.tagName.toLowerCase();
    const id = n.id && !looksGenerated(n.id) ? `#${n.id}` : "";
    const cls = [...(n.classList || [])].filter((c) => !looksGenerated(c)).slice(0, 2).map((c) => `.${c}`).join("");
    return `${t}${id}${cls}`;
  }

  // ---- 5. finding a recorded element on the current page ---------------------------------------------------------
  function sim(a, b) {
    if (!a || !b) return 0;
    a = String(a).toLowerCase().replace(/\s+/g, " ").trim(); b = String(b).toLowerCase().replace(/\s+/g, " ").trim();
    if (a === b) return 1;
    if (a.length > 3 && b.length > 3 && (a.includes(b) || b.includes(a))) return 0.85 * Math.min(a.length, b.length) / Math.max(a.length, b.length) + 0.1;
    // bigram overlap (fast, order-tolerant)
    const grams = (s) => { const g = new Map(); for (let i = 0; i < s.length - 1; i += 1) { const k = s.slice(i, i + 2); g.set(k, (g.get(k) || 0) + 1); } return g; };
    const ga = grams(a), gb = grams(b);
    let inter = 0; for (const [k, v] of ga) inter += Math.min(v, gb.get(k) || 0);
    const tot = Math.max(1, a.length - 1 + b.length - 1);
    return (2 * inter) / tot;
  }
  const W = { test_id: 0.3, element_id: 0.12, role: 0.12, name: 0.22, text: 0.16, label: 0.14, placeholder: 0.1, tag: 0.06,
    input_type: 0.05, href: 0.06, title: 0.06, row_key: 0.2, column: 0.06, container: 0.12, nearby_text: 0.07, shadow_host: 0.05, classes: 0.03 };
  function score(fp, c) {
    let tot = 0, got = 0;
    const parts = {};
    const use = (k, v) => { parts[k] = Math.round(v * 1000) / 1000; tot += W[k]; got += W[k] * v; };
    if (fp.test_id) use("test_id", fp.test_id === c.test_id ? 1 : 0);
    if (fp.element_id && !looksGenerated(fp.element_id)) use("element_id", fp.element_id === c.element_id ? 1 : 0);
    if (fp.role) use("role", fp.role === c.role ? 1 : 0);
    if (fp.name) use("name", sim(fp.name, c.name));
    if (fp.text) use("text", sim(fp.text, c.text));
    if (fp.label) use("label", sim(fp.label, c.label));
    if (fp.placeholder) use("placeholder", sim(fp.placeholder, c.placeholder));
    if (fp.tag) use("tag", fp.tag === c.tag ? 1 : 0);
    if (fp.input_type) use("input_type", fp.input_type === c.input_type ? 1 : 0);
    if (fp.href) use("href", sim(fp.href, c.href));
    if (fp.title) use("title", sim(fp.title, c.title));
    if (fp.row_key) use("row_key", c.row_text && c.row_text.toLowerCase().includes(String(fp.row_key).toLowerCase()) ? 1 : 0);
    if (fp.column) use("column", sim(fp.column, c.column));
    if (fp.container && fp.container.name) use("container", sim(fp.container.name, c.container_name));
    if (fp.nearby_text) use("nearby_text", sim(fp.nearby_text, c.nearby_text));
    if (fp.shadow_host) use("shadow_host", fp.shadow_host === c.shadow_host ? 1 : 0);
    if (fp.classes && fp.classes.length) { const have = new Set(c.classes || []); use("classes", fp.classes.filter((x) => have.has(x)).length / fp.classes.length); }
    let s = tot ? got / tot : 0;
    // a different kind of element is a strong sign it is the wrong one
    if (fp.tag && c.tag && fp.tag !== c.tag) {
      const both = new Set([fp.tag, c.tag]);
      const ok = [...both].every((t) => ["button", "a", "input", "div", "span", "li"].includes(t));
      s *= ok ? 0.88 : 0.6;
    }
    // a recorded row key that is not in this row: never the same record
    if (fp.row_key && parts.row_key === 0) s *= 0.55;
    return { score: Math.round(s * 1000) / 1000, parts };
  }
  function candidateElements(scopeEl) {
    const out = [];
    const root = scopeEl || document;
    for (const el of (root === document ? walkAll(document) : [root, ...walkAll(root)])) {
      if (el.closest && el.closest("#__qa_overlay_host, #__qa_rec_host, #__sg_banner")) continue;
      if (!(strong(el) || pointer(el) || el.matches("label,td,th,li,h1,h2,h3,h4,h5,h6,p,span,div"))) continue;
      if (!visible(el)) continue;
      out.push(el);
      if (out.length > 4000) break;
    }
    return out;
  }
  function brief(el) {
    const row = rowOf(el);
    const c = containerOf(el);
    const hosts = hostChain(el);
    return { tag: el.tagName.toLowerCase(), role: role(el), name: name(el), text: text(el), element_id: el.id || null,
      test_id: STABLE_ATTRS.map((a) => el.getAttribute(a)).find(Boolean) || null, label: labelOf(el), placeholder: el.getAttribute("placeholder"),
      input_type: el.tagName === "INPUT" ? el.type : null, href: el.getAttribute("href"), title: el.getAttribute("title"),
      classes: [...(el.classList || [])].filter((x) => !looksGenerated(x)).slice(0, 6), row_text: row ? clean(row.innerText || row.textContent, 400) : null,
      column: columnOf(el), container_name: c ? c.name : null, nearby_text: nearbyText(el),
      shadow_host: hosts.length ? hostSelector(hosts[hosts.length - 1]) : null };
  }
  function find(fp, opts = {}) {
    const limit = opts.limit || 5;
    let pool;
    if (opts.selector) { pool = resolveSelector(opts.selector).filter(visible); }
    else pool = candidateElements(null);
    // fast pre-filter: same role or tag or a shared word of the name / text
    const words = new Set(`${fp.name || ""} ${fp.text || ""} ${fp.label || ""}`.toLowerCase().split(/\W+/).filter((w) => w.length > 2));
    const scored = [];
    for (const el of pool) {
      if (!opts.selector) {
        const r = role(el), t = el.tagName.toLowerCase();
        if (!(r && r === fp.role) && t !== fp.tag && !(words.size && [...words].some((w) => (el.textContent || "").toLowerCase().includes(w) || (el.getAttribute("aria-label") || "").toLowerCase().includes(w)))) continue;
        if (fp.interactive && !(strong(el) || pointer(el))) continue;
      }
      const b = brief(el);
      const s = score(fp, b);
      scored.push({ el, s, b });
    }
    scored.sort((a, b) => b.s.score - a.s.score);
    // the innermost of nested elements that score the same (the button, not its wrapper)
    const top = [];
    for (const x of scored) {
      if (top.length >= limit) break;
      if (top.some((y) => (y.el.contains(x.el) || x.el.contains(y.el)) && Math.abs(y.s.score - x.s.score) < 0.03)) continue;
      top.push(x);
    }
    // the best two side by side in the same parent: the text before them cannot tell them apart on its own
    const siblings = top.length > 1 && top[0].el.parentNode === top[1].el.parentNode;
    return top.map((x, i) => {
      const d = describe(x.el);
      return { selector: d.selector, same_parent_as_next: i === 0 && siblings, unique: (d.locators.find((l) => l.selector === d.selector) || {}).count === 1, confidence: x.s.score,
        signals: x.s.parts, enabled: enabled(x.el), fingerprint: { ...x.b, selector: d.selector, alternates: d.alternates } };
    });
  }

  window.__sgLocator = { VERSION, actionable, describe, find, resolveSelector, count, visible, enabled, name, role, labelOf, looksGenerated, qsaDeep, score, brief };
})();
