// Reads every question on the page from the DOM and accessibility attributes.
// Runs in the page; returns plain data. Elements are tagged with data-ia so Playwright can find them again.
() => {
  const SKIP_TYPES = new Set(["hidden", "submit", "button", "image", "reset"]);
  const CAPTCHA = /captcha|cf-turnstile/i;
  window.__iaSeq = window.__iaSeq || 0;

  const all = (root, sel, out = []) => {
    root.querySelectorAll(sel).forEach((e) => out.push(e));
    root.querySelectorAll("*").forEach((e) => e.shadowRoot && all(e.shadowRoot, sel, out));
    return out;
  };
  const up = (e) => e.parentElement || (e.getRootNode() instanceof ShadowRoot ? e.getRootNode().host : null);
  const tag = (e) => e.dataset.ia || (e.dataset.ia = "ia" + ++window.__iaSeq);
  const text = (e) => (e ? (e.innerText ?? e.textContent ?? "") : "").replace(/\s+/g, " ").trim();
  const visible = (e) => {
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    if (r.width < 1 || r.height < 1 || s.visibility === "hidden" || s.display === "none") return false;
    return r.right + scrollX > 0 && r.bottom + scrollY > 0; // off-canvas fields are honeypots: never fill them
  };
  const byId = (e, id) => {
    const root = e.getRootNode();
    return (root.getElementById && root.getElementById(id)) || document.getElementById(id);
  };
  const refs = (e, attr) => (e.getAttribute(attr) || "").split(/\s+/).filter(Boolean).map((id) => text(byId(e, id))).filter(Boolean).join(" ");

  const ownLabel = (e) => {
    const labelled = refs(e, "aria-labelledby");
    if (labelled) return labelled;
    if (e.labels && e.labels.length) {
      const l = e.labels[0].querySelector(".application-label") || e.labels[0], copy = l.cloneNode(true); // Lever nests status text
      copy.querySelectorAll("select,textarea,button,script,style,option,ul,[role=listbox]").forEach((x) => x.remove());
      const t = (copy.textContent || "").replace(/\s+/g, " ").trim();
      if (t) return t;
    }
    return e.getAttribute("aria-label") || "";
  };

  // Text of the nearest container that describes `nodes`, excluding the option labels themselves.
  const groupLabel = (nodes) => {
    const inside = (n, c) => { for (let x = n; x; x = up(x)) if (x === c) return true; return false; };
    let c = up(nodes[0]);
    while (c && !nodes.every((n) => inside(n, c))) c = up(c);
    for (let depth = 0; c && depth < 6 && c.tagName !== "FORM" && c.tagName !== "BODY"; depth++, c = up(c)) {
      const direct = refs(c, "aria-labelledby") || c.getAttribute("aria-label");
      if (direct && /^(radiogroup|group)$/.test(c.getAttribute("role") || "") || (direct && c.tagName === "FIELDSET")) return direct;
      const scope = c.shadowRoot || c;
      for (const h of scope.querySelectorAll("legend,label,h1,h2,h3,h4,h5,h6,p,span,div,strong")) {
        if (nodes.some((n) => h.contains(n) || (n.labels && [...n.labels].some((l) => l.contains(h) || h.contains(l))))) continue;
        if (nodes.some((n) => h === n || n.contains(h))) continue;
        if (!(h.compareDocumentPosition(nodes[0]) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
        const t = text(h);
        if (t && t.length < 1200 && /[a-z]/i.test(t)) return t;
      }
    }
    return "";
  };

  const section = (e) => {
    for (let c = up(e); c; c = up(c)) {
      const id = c.getAttribute("data-automation-id") || c.getAttribute("data-section") || "";
      const role = c.getAttribute("role");
      if (c.tagName === "FIELDSET" || c.tagName === "SECTION" || role === "group" || /section|experience|education/i.test(id)) {
        const h = refs(c, "aria-labelledby") || text(c.querySelector("h1,h2,h3,h4,h5,legend"));
        if (h && h.length < 80) {
          const m = h.match(/^(.*?)\s*(\d+)$/);
          if (m || /experience|education|employment/i.test(h)) return [m ? m[1] : h, m ? Number(m[2]) - 1 : 0];
        }
      }
    }
    return ["", 0];
  };

  const required = (e, label) => e.required || e.getAttribute("aria-required") === "true" || /[*✱]|\(required\)/i.test(label);
  const help = (e) => refs(e, "aria-describedby").slice(0, 400);
  const fields = [], done = new Set();
  const push = (e, f) => {
    const [s, i] = section(e);
    fields.push({ key: tag(e), name: e.name || e.id || "", autocomplete: e.autocomplete || "", help: help(e), options: [], option_keys: [],
      max_length: e.maxLength > 0 ? e.maxLength : null, section: s, section_index: i, value: null, ...f, label: (f.label || "").slice(0, 1500) });
  };

  const controls = all(document, "input,select,textarea,[role=combobox],button[aria-haspopup=listbox]");
  const choice = (e) => e.tagName === "INPUT" && (e.type === "radio" || e.type === "checkbox");
  const shown = (e) => visible(e) || (e.labels && [...e.labels].some(visible));

  for (const e of controls) {
    if (done.has(e) || e.disabled || SKIP_TYPES.has(e.type) && e.tagName === "INPUT" || CAPTCHA.test(e.name + e.id + e.className)) continue;
    if (e.closest("[aria-hidden=true]") && e.type !== "file") continue;
    if (/iti__search/.test(e.className)) continue;

    if (choice(e)) {
      const root = e.getRootNode();
      const mates = e.name ? controls.filter((x) => choice(x) && x.type === e.type && x.name === e.name && x.getRootNode() === root) : [e];
      mates.forEach((m) => done.add(m));
      const live = mates.filter((m) => shown(m) && !m.disabled);
      if (!live.length) {
        // Hidden input driven by visible buttons (Ashby's Yes/No).
        const box = up(e), buttons = box ? [...box.querySelectorAll("button")].filter(visible) : [];
        if (buttons.length >= 2) {
          const label = groupLabel(buttons);
          const on = buttons.find((b) => b.getAttribute("aria-pressed") === "true" || /active|selected/i.test(b.className));
          buttons.forEach((b) => done.add(b));
          push(e, { label, kind: "button_group", options: buttons.map(text), option_keys: buttons.map(tag), value: on ? text(on) : null,
            required: required(e, label) || /required/i.test(up(box)?.innerHTML.match(/<label[^>]*class="([^"]*)"/)?.[1] || "") });
        }
        continue;
      }
      const labels = live.map((m) => ownLabel(m) || m.value), group = groupLabel(live);
      if (e.type === "checkbox" && live.length === 1) {
        const own = labels[0];
        const label = group && group !== own && !/experience|education/i.test(section(e)[0]) ? `${group}: ${own}` : own;
        push(e, { label, kind: "checkbox", value: e.checked, required: required(e, label) });
      } else {
        const label = group || e.name;
        const checked = live.map((m, i) => (m.checked ? labels[i] : null)).filter(Boolean);
        push(e, { label, kind: e.type === "radio" ? "radio" : "checkbox_group", options: labels, option_keys: live.map(tag),
          value: e.type === "radio" ? checked[0] || null : checked, required: live.some((m) => required(m, label)) });
      }
      continue;
    }

    done.add(e);
    if (e.type === "file") {
      const label = ownLabel(e), group = groupLabel([e]);
      const generic = !label || /^(attach|upload|browse|choose|select|drop|drag)\b/i.test(label);
      const named = /resume|résumé|\bcv\b|cover.?letter|transcript/i.exec(`${e.id} ${e.name}`);
      const full = (generic ? "" : label) || (named ? named[0].replace(/_/g, " ") : "") || group || label;
      push(e, { label: full, kind: "file", value: e.files.length ? e.files[0].name : null, required: required(e, `${label} ${group}`) });
      continue;
    }
    const hiddenSelect = e.tagName === "SELECT" && /hidden|select2/.test(e.className);
    if (!visible(e) && !hiddenSelect) continue;
    if (e.tagName === "INPUT" && e.tabIndex < 0 && !ownLabel(e)) continue; // validation shims
    if (e.getAttribute("role") === "combobox" && e.tagName === "SPAN") continue; // select2 face of a native select

    const label = ownLabel(e) || groupLabel([e]) || e.placeholder || e.name || "";
    if (e.tagName === "SELECT") {
      const opts = [...e.options].filter((o) => o.value !== "" && !o.disabled);
      push(e, { label, kind: "select", options: opts.map((o) => text(o) || o.label), option_keys: opts.map((o) => o.value),
        value: e.value && e.selectedIndex >= 0 ? text(e.options[e.selectedIndex]) : null, required: required(e, label) });
    } else if (e.tagName === "BUTTON" || e.getAttribute("role") === "combobox" || e.getAttribute("aria-autocomplete") === "list") {
      const holder = up(e)?.closest("[class*=control]") || up(e);
      const chosen = e.tagName === "BUTTON" ? text(e) : e.value || text(holder?.querySelector("[class*=single-value],[class*=singleValue],[class*=multi-value]"));
      const empty = /^(select|choose|please select|search)\b|^$/i.test(chosen || "");
      const clean = e.tagName === "BUTTON" && !e.getAttribute("aria-labelledby") ? (groupLabel([e]) || label) : label;
      push(e, { label: clean, kind: "combobox", value: empty ? null : chosen, required: required(e, clean) });
    } else {
      const spin = e.getAttribute("role") === "spinbutton";
      const type = e.tagName === "TEXTAREA" ? "textarea" : spin ? "number" : e.type === "search" ? "text" : e.type || "text";
      const outer = spin && /^(month|day|year)$/i.test(label) ? groupLabel([up(e) || e]) : "";
      push(e, { label: outer ? `${outer} ${label}` : label, kind: type, value: e.value || null, help: help(e) || e.placeholder || "", required: required(e, label) });
    }
  }
  return fields;
}
