// mentat Settings panel (webview side). Builds rows once from the host's state, then updates values
// in place, so a save or an outside settings.json edit never rebuilds or moves the layout.
(function () {
  "use strict";
  const vscode = acquireVsCodeApi();
  const sectionsEl = document.getElementById("sections");
  const statusEl = document.getElementById("status");
  const rows = new Map(); // key -> { spec, el, update(spec) }
  let models = [];
  let statusTimer = null;

  // 16px line icons (stroke = currentColor) for buttons and the section strip.
  const P = {
    agent: '<path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2"/><rect x="4" y="4" width="8" height="8" rx="2"/>',
    permissions: '<path d="M8 1.8 13 3.8v4c0 3-2.2 5.2-5 6.4-2.8-1.2-5-3.4-5-6.4v-4z"/>',
    project: '<path d="M2 4.5V12.5a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1H8L6.5 3H3a1 1 0 0 0-1 1.5z"/>',
    chat: '<path d="M2.5 3.5h11v7h-6l-3 2.5v-2.5h-2z"/>',
    appearance: '<circle cx="8" cy="8" r="5.5"/><path d="M8 2.5v11" /><path d="M8 2.5a5.5 5.5 0 0 0 0 11z" fill="currentColor" stroke="none"/>',
    tools: '<path d="M10.5 2.5a3 3 0 0 0-3.2 4L2.5 11.3l2.2 2.2 4.8-4.8a3 3 0 0 0 4-3.2l-1.8 1.8-1.7-.5-.5-1.7z"/>',
    list: '<path d="M5.5 4h8M5.5 8h8M5.5 12h8"/><path d="M2.5 4h.5M2.5 8h.5M2.5 12h.5"/>',
    folder: '<path d="M2 4.5V12.5a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1H8L6.5 3H3a1 1 0 0 0-1 1.5z"/><path d="M8 7.5v4M6 9.5h4"/>',
    key: '<circle cx="5.5" cy="10.5" r="3"/><path d="M7.7 8.3 13.5 2.5M11.5 4.5l1.5 1.5"/>',
    edit: '<path d="M10.5 2.5l3 3-8 8H2.5v-3z"/>',
    person: '<circle cx="8" cy="5.5" r="2.8"/><path d="M2.8 14c.6-2.8 2.7-4.3 5.2-4.3s4.6 1.5 5.2 4.3"/>',
    spark: '<path d="M8 1.8 9.4 6.6 14.2 8 9.4 9.4 8 14.2 6.6 9.4 1.8 8 6.6 6.6z"/>',
    eject: '<path d="M8 3 13 9H3z"/><path d="M3 12.5h10"/>',
    trash: '<path d="M2.5 4.5h11M6 4.5V3h4v1.5M4 4.5l.7 9h6.6l.7-9"/>',
    download: '<path d="M8 2.5v8M4.5 7 8 10.5 11.5 7M3 13.5h10"/>',
    branch: '<circle cx="4.5" cy="3.5" r="1.5"/><circle cx="4.5" cy="12.5" r="1.5"/><circle cx="11.5" cy="5.5" r="1.5"/><path d="M4.5 5v6M11.5 7c0 2.5-2 3-5 3.8"/>',
    home: '<path d="M2.5 7.5 8 2.5l5.5 5"/><path d="M4 6.5v7h8v-7"/>',
    play: '<path d="M5 3.2v9.6L12.5 8z"/>',
    stop: '<rect x="4" y="4" width="8" height="8" rx="1"/>',
    reset: '<path d="M3 8a5 5 0 1 0 1.5-3.6"/><path d="M3 2.5V5h2.5"/>',
    workspace: '<path d="M2 4.5V12.5a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1H8L6.5 3H3a1 1 0 0 0-1 1.5z"/>',
  };
  const icon = (n) => '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + (P[n] || "") + "</svg>";
  const X_ICON = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 4l8 8M12 4l-8 8"/></svg>';
  const h = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };
  const send = (msg) => vscode.postMessage(msg);
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

  function flashStatus(text) {
    statusEl.textContent = text;
    statusEl.classList.add("on");
    clearTimeout(statusTimer);
    statusTimer = setTimeout(() => statusEl.classList.remove("on"), 1600);
  }

  function setValue(spec, value) {
    spec.value = value;
    send({ type: "set", key: spec.key, value, reload: Boolean(spec.reload) });
  }

  // ---- meta line: where the value comes from, and how to undo it ----
  function buildMeta(row) {
    const meta = h("div", "meta");
    row.update.push((spec) => {
      meta.innerHTML = "";
      // One small icon says where the value comes from; clicking it undoes that (issue 322).
      if (spec.workspaceSet) {
        const b = h("button", "mini-ico ws");
        b.innerHTML = icon("workspace");
        b.dataset.tip = "Set for this workspace · clear";
        b.setAttribute("aria-label", "Set for this workspace. Clear the workspace value");
        b.onclick = () => send({ type: "reset", key: spec.key, scope: "workspace" });
        meta.appendChild(b);
      } else if (spec.userSet && !same(spec.value, spec.defaultValue)) {
        const b = h("button", "mini-ico");
        b.innerHTML = icon("reset");
        b.dataset.tip = "Changed · reset to default";
        b.setAttribute("aria-label", "Reset to default");
        b.onclick = () => send({ type: "reset", key: spec.key, scope: "user" });
        meta.appendChild(b);
      }
      if (spec.reload) {
        const note = h("span", "reload-note" + (row.needsReload ? " on" : ""));
        note.append(document.createTextNode("Applies after a reload"));
        const r = h("button", "mini", "Reload window");
        r.onclick = () => send({ type: "reload_window" });
        note.appendChild(r);
        meta.appendChild(note);
      }
    });
    return meta;
  }

  // ---- controls ----
  function toggle(row) {
    const b = h("button", "toggle");
    b.setAttribute("role", "switch");
    b.setAttribute("aria-label", row.spec.label);
    b.onclick = () => { const v = b.getAttribute("aria-checked") !== "true"; b.setAttribute("aria-checked", String(v)); setValue(row.spec, v); };
    row.update.push((spec) => b.setAttribute("aria-checked", String(Boolean(spec.value))));
    return b;
  }

  function text(row) {
    const i = h("input", "text" + (row.spec.mono ? " mono" : ""));
    i.type = "text";
    i.spellcheck = false;
    i.placeholder = row.spec.placeholder || "";
    i.setAttribute("aria-label", row.spec.label);
    let wrap = i;
    if (row.spec.suggest === "models") {
      // Own dropdown instead of a datalist: a datalist filters by the current text (so only the saved
      // model showed) and its native popup flickers in webviews.
      wrap = h("div", "combo");
      const btn = h("button", "combo-btn");
      btn.innerHTML = '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M3 4.5l3 3 3-3"/></svg>';
      btn.setAttribute("aria-label", "Choose " + row.spec.label);
      btn.tabIndex = -1;
      const list = h("div", "combo-list");
      list.setAttribute("role", "listbox");
      wrap.append(i, btn, list);
      const close = () => wrap.classList.remove("open");
      const open = () => {
        list.innerHTML = "";
        const opts = [...(row.spec.fixed || []), ...models.filter((m) => !(row.spec.fixed || []).includes(m))];
        for (const v of opts) {
          const o = h("button", "combo-opt" + (v === String(row.spec.value || "") ? " on" : ""), v || "default");
          o.setAttribute("role", "option");
          o.onclick = (e) => { e.stopPropagation(); i.value = v; close(); if (v !== String(row.spec.value || "")) setValue(row.spec, v); };
          list.appendChild(o);
        }
        if (!opts.length) list.appendChild(h("span", "combo-empty", "No models found"));
        wrap.classList.add("open");
      };
      btn.onclick = (e) => { e.stopPropagation(); wrap.classList.contains("open") ? close() : open(); };
      i.addEventListener("keydown", (e) => { if (e.key === "ArrowDown") { e.preventDefault(); open(); const f = list.querySelector(".combo-opt"); if (f) f.focus(); } if (e.key === "Escape") close(); });
      list.addEventListener("keydown", (e) => {
        const items = Array.from(list.querySelectorAll(".combo-opt"));
        const at = items.indexOf(document.activeElement);
        if (e.key === "ArrowDown" && at < items.length - 1) { e.preventDefault(); items[at + 1].focus(); }
        if (e.key === "ArrowUp") { e.preventDefault(); (at > 0 ? items[at - 1] : i).focus(); }
        if (e.key === "Escape") { close(); i.focus(); }
      });
      document.addEventListener("click", (e) => { if (!wrap.contains(e.target)) close(); });
      row.fillModels = () => { if (wrap.classList.contains("open")) open(); };
    }
    const commit = () => { const v = i.value.trim(); if (v !== String(row.spec.value || "")) setValue(row.spec, v); };
    i.addEventListener("change", commit);
    i.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); commit(); i.blur(); } });
    row.update.push((spec) => { if (document.activeElement !== i) i.value = spec.value == null ? "" : String(spec.value); });
    return wrap;
  }

  function segmented(row) {
    const wrap = h("div");
    const seg = h("div", "seg");
    seg.setAttribute("role", "group");
    seg.setAttribute("aria-label", row.spec.label);
    const about = h("div", "seg-about");
    const make = PREVIEWS[row.spec.preview];
    const preview = make ? h("div", "preview") : null;
    const show = (v) => { if (preview) preview.replaceChildren(make(v)); };
    const btns = (row.spec.options || []).map((o) => {
      const b = h("button", "", o.value);
      b.addEventListener("mouseenter", () => { show(o.value); about.textContent = o.about; });
      b.addEventListener("focus", () => { show(o.value); about.textContent = o.about; });
      b.addEventListener("mouseleave", () => paint(row.spec.value));
      b.onclick = () => {
        if (row.spec.value === o.value) return;
        if (row.spec.reload) row.needsReload = true;
        setValue(row.spec, o.value);
        paint(o.value);
      };
      seg.appendChild(b);
      return [o, b];
    });
    const paint = (v) => {
      for (const [o, b] of btns) b.setAttribute("aria-pressed", String(o.value === v));
      const cur = btns.find(([o]) => o.value === v);
      about.textContent = cur ? cur[0].about : "";
      show(v);
    };
    row.update.push((spec) => paint(spec.value));
    if (preview) {
      wrap.className = "seg-wrap";
      const left = h("div");
      left.append(seg, about);
      wrap.append(left, preview);
    } else wrap.append(seg, about);
    return wrap;
  }

  function chips(row) {
    const wrap = h("div");
    const add = h("div", "chips-add");
    const input = h("input");
    input.type = "text";
    input.spellcheck = false;
    input.autocomplete = "off";
    input.placeholder = row.spec.placeholder || "";
    input.setAttribute("aria-label", "Add to " + row.spec.label);
    const addBtn = h("button", "", "Add");
    add.append(input, addBtn);
    const box = h("div", "chips");
    box.setAttribute("aria-live", "polite");
    let items = [];
    const render = () => {
      box.innerHTML = "";
      box.hidden = !items.length;  // no empty dashed box (issue 323)
      if (!items.length) return;
      items.forEach((cmd, i) => {
        const c = h("span", "chip");
        c.dataset.tip = cmd;
        const rm = h("button");
        rm.innerHTML = X_ICON;
        rm.dataset.tip = "Remove " + cmd;
        rm.setAttribute("aria-label", "Remove " + cmd);
        rm.onclick = () => { items.splice(i, 1); render(); setValue(row.spec, items.slice()); };
        c.append(h("span", "", cmd), rm);
        box.appendChild(c);
      });
    };
    const doAdd = () => {
      const fresh = [];
      for (const raw of input.value.split(/[\n,]/)) {
        const c = raw.trim().replace(/\s+/g, " ");
        if (!c) continue;
        const at = items.indexOf(c);
        if (at >= 0) {
          const el = box.children[at];
          if (el) { el.classList.add("flash"); el.scrollIntoView({ block: "nearest" }); setTimeout(() => el.classList.remove("flash"), 700); }
        } else if (!fresh.includes(c)) fresh.push(c);
      }
      input.value = "";
      input.focus();
      if (!fresh.length) return;
      items.push(...fresh);
      render();
      box.scrollTop = box.scrollHeight;
      setValue(row.spec, items.slice());
    };
    addBtn.onclick = doAdd;
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); doAdd(); } });
    row.update.push((spec) => { const next = Array.isArray(spec.value) ? spec.value.slice() : []; if (!same(next, items)) { items = next; render(); } });
    render();
    wrap.append(add, box);
    return wrap;
  }

  // Previews for visual choices, built from the chat panel's own rail markup and CSS (media/rail.*).
  const CHEVRON = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 6 8 10.5 12.5 6"/></svg>';
  // Shows the real rail's scrolled-up state (a middle turn active, jump-to-latest shown), the only
  // state where both styles show all their parts. No "busy" pulse: the chat only pulses during a run.
  function railPreview(value) {
    const worm = value === "sandworm";
    const isDots = value === "dots";
    const pv = h("div", "pv " + (worm ? "rail-worm rail-head" : isDots ? "rail-dots" : "rail-line"));
    const bars = h("div", "pv-bars");
    for (const [w, right] of [[70, 0], [50, 1], [62, 0], [56, 1], [44, 0]]) {
      const bar = h("span");
      bar.style.width = w + "%";
      if (right) bar.style.marginLeft = "auto";
      bars.appendChild(bar);
    }
    const rail = h("div", "turn-rail on");
    const dots = h("div", "turn-dots");
    const nDots = isDots ? 12 : 7;  // enough dots for the dots style to show its faded dashes
    for (let i = 0; i < nDots; i++) dots.appendChild(h("button", "turn-dot" + (i === nDots - 3 ? " active" : "")));
    if (worm) shapeWorm(dots.children);
    else if (isDots) shapeDots(dots.children);
    const jump = h("button", "jump-latest on");
    jump.innerHTML = CHEVRON;
    rail.append(dots, jump);
    pv.append(rail, bars);
    return pv;
  }
  const PREVIEWS = { rail: railPreview };

  // One-shot actions (pickers, Ollama service): a button, no stored value.
  // Row buttons are neutral with an icon; the accent is kept for what is on or chosen (toggles, segments, Add).
  // A destructive one is in the danger tone and asks once in place before it acts (issue 323).
  function actBtn(label, ico, onGo, danger) {
    const b = h("button", "act" + (danger ? " danger" : ""));
    b.innerHTML = icon(ico) + "<span></span>";
    const txt = b.querySelector("span");
    txt.textContent = label;
    let armed = null;
    b.onclick = () => {
      if (danger && !armed) {
        // Keep the button's width while it asks, so the row doesn't shift ("Sure?" is shorter than most labels).
        b.style.minWidth = b.getBoundingClientRect().width + "px";
        txt.textContent = "Sure?";
        b.classList.add("armed");
        armed = setTimeout(() => { armed = null; txt.textContent = label; b.classList.remove("armed"); b.style.minWidth = ""; }, 3000);
        return;
      }
      if (armed) { clearTimeout(armed); armed = null; txt.textContent = label; b.classList.remove("armed"); b.style.minWidth = ""; }
      onGo();
    };
    return b;
  }
  function action(row) {
    const wrap = h("div", "acts");
    wrap.appendChild(actBtn(row.spec.button || "Open", row.spec.icon || "edit", () => send({ type: "action", action: row.spec.action }), row.spec.danger));
    return wrap;
  }
  // Ollama: one button for what can be done now (Start when it is down, Stop when it is up).
  function service(row) {
    const wrap = h("div", "acts");
    const desc = () => row.el && row.el.querySelector(".desc");
    const paint = (spec) => {
      const o = spec.ollama || {};
      wrap.innerHTML = "";
      const up = Boolean(o.running);
      wrap.appendChild(up ? actBtn("Stop", "stop", () => send({ type: "action", action: "stop" }), true)
        : actBtn("Start", "play", () => send({ type: "action", action: "start" })));
      const d = desc();
      if (d) d.textContent = !o.known ? "" : up ? "Running" + (o.loaded && o.loaded.length ? " · " + o.loaded.join(", ") + " loaded" : "") : "Not running";
    };
    row.update.push(paint);
    return wrap;
  }
  // Unload: names the model it frees, and is off when nothing is in memory.
  function unload(row) {
    const wrap = h("div", "acts");
    const b = actBtn("Unload", "eject", () => send({ type: "action", action: "unload" }));
    wrap.appendChild(b);
    row.update.push((spec) => {
      const o = spec.ollama || {};
      b.disabled = o.known && !(o.loaded && o.loaded.length);
      b.dataset.tip = b.disabled ? "Nothing loaded" : "Unload " + (spec.model || (o.loaded || [])[0] || "the model");
    });
    return wrap;
  }

  // Try a PR: Pick opens the list in place, under the row (no quick pick at the top of the window).
  // Back to main first, then open PRs with green CI; the one the dev profile runs is marked. Click installs.
  let prRow = null;
  function prs(row) {
    prRow = row;
    const wrap = h("div", "acts");
    const list = h("div", "pr-list");
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", "Pull requests");
    list.hidden = true;
    const btn = actBtn(row.spec.button || "Pick", row.spec.icon || "branch", () => (list.hidden ? open() : close()));
    btn.setAttribute("aria-expanded", "false");
    const close = () => { list.hidden = true; btn.setAttribute("aria-expanded", "false"); };
    const note = (t) => { list.replaceChildren(h("span", "pr-note", t)); };
    const open = () => {
      list.hidden = false;
      btn.setAttribute("aria-expanded", "true");
      note("Loading PRs…");
      send({ type: "pr_list" });
    };
    row.open = open;
    let busy = false;
    row.fill = (m) => {
      if (list.hidden) return;
      if (m.error) { note("Couldn't list PRs: " + m.error); return; }
      const cur = m.current || {};
      const items = [{ ref: "main", ico: "home", label: "Back to main", on: cur.label === "main" }];
      for (const p of m.prs || []) items.push({ ref: String(p.number), num: "#" + p.number, label: p.title, on: cur.pr === p.number });
      list.replaceChildren();
      for (const it of items) {
        const o = h("button", "pr-opt" + (it.on ? " on" : ""));
        o.setAttribute("role", "option");
        o.setAttribute("aria-selected", String(it.on));
        o.dataset.ref = it.ref;
        if (it.ico) { const i = h("span", "pr-ico"); i.innerHTML = icon(it.ico); o.appendChild(i); }
        else o.appendChild(h("span", "pr-num", it.num));
        o.appendChild(h("span", "pr-title", it.label));
        o.appendChild(h("span", "pr-tag", it.on ? "current" : ""));
        o.onclick = () => {
          if (busy) return;
          busy = true;
          list.classList.add("busy");
          o.querySelector(".pr-tag").textContent = "Installing…";
          send({ type: "pr_try", ref: it.ref });
        };
        list.appendChild(o);
      }
      if (!(m.prs || []).length) list.appendChild(h("span", "pr-note", "No open PRs with green CI."));
    };
    row.done = (m) => {
      busy = false;
      list.classList.remove("busy");
      if (m.error) { const o = list.querySelector('.pr-opt[data-ref="' + m.ref + '"] .pr-tag'); if (o) o.textContent = "Failed"; return; }
      row.fill({ prs: row.lastPrs, current: m.current });
    };
    row.afterBuild = (el) => el.appendChild(list);
    wrap.appendChild(btn);
    return wrap;
  }

  // Version (read-only): one mono chip; when the running agent lags the extension, both and an Update button.
  function version(row) {
    const wrap = h("div", "acts");
    const chip = h("span", "ver");
    const upd = actBtn("Update", "download", () => send({ type: "action", action: "update" }));
    const paint = (spec) => {
      const differs = spec.agentVersion && spec.agentVersion !== spec.value;
      chip.textContent = differs ? `ext ${spec.value} · agent ${spec.agentVersion}` : spec.value;
      chip.classList.toggle("off", Boolean(differs));
      upd.hidden = !differs;
      const d = row.el && row.el.querySelector(".desc");
      if (d) d.textContent = spec.description || "";
    };
    row.update.push(paint);
    paint(row.spec);
    wrap.append(chip, upd);
    return wrap;
  }

  // Model sources: separate pills, each on or off on its own, numbered by the order the on ones are tried.
  // The last one on stays on.
  function sources(row) {
    const wrap = h("div");
    const pills = h("div", "pills");
    pills.setAttribute("role", "group");
    pills.setAttribute("aria-label", row.spec.label);
    const about = h("div", "pill-about");
    about.setAttribute("role", "status");
    const btns = (row.spec.options || []).map((o) => {
      const b = h("button", "pill");
      const n = h("span", "pill-n");
      b.append(n, h("span", "", o.label));
      b.dataset.source = o.value;
      b.onclick = () => {
        const on = row.spec.value || [];
        if (row.spec.locked || (on.includes(o.value) && on.length === 1)) return;
        send({ type: "source", source: o.value, on: !on.includes(o.value) });
      };
      pills.appendChild(b);
      return [o, b, n];
    });
    const paint = (spec) => {
      const on = spec.value || [];
      for (const [o, b, n] of btns) {
        const i = on.indexOf(o.value);
        b.setAttribute("aria-pressed", String(i >= 0));
        n.textContent = i >= 0 ? String(i + 1) : "";
        if (spec.locked || (i >= 0 && on.length === 1)) b.setAttribute("aria-disabled", "true");
        else b.removeAttribute("aria-disabled");
      }
      about.textContent = !spec.locked && on.length === 1 ? "One must stay on." : "";
    };
    row.update.push(paint);
    wrap.append(pills, about);
    return wrap;
  }

  const CONTROLS = { toggle, text, segmented, chips, action, version, service, unload, sources, prs };

  function buildRow(spec) {
    const row = { spec, update: [] };
    const wide = spec.control === "chips" || spec.control === "segmented" || spec.control === "sources";
    const el = h("div", "row" + (wide ? " wide" : ""));
    el.id = "set-" + spec.key;
    const info = h("div");
    const label = h("div", "label");
    label.append(h("span", "", spec.label), buildMeta(row));
    if (spec.description || spec.control === "service") info.append(label, h("p", "desc", spec.description || ""));
    else info.append(label);
    const control = (CONTROLS[spec.control] || text)(row);
    if (wide) { info.appendChild(control); el.appendChild(info); }
    else el.append(info, control);
    if (row.afterBuild) row.afterBuild(el);
    row.el = el;
    return row;
  }

  function applyState(state) {
    models = state.models || models;
    if (!rows.size) {
      const strip = document.getElementById("secNav");
      for (const sec of state.sections) {
        const s = h("section", "section");
        s.id = "sec-" + (sec.id || sec.title.toLowerCase());
        s.appendChild(h("h2", "", sec.title));
        const nb = h("button", "nav-btn");
        nb.innerHTML = icon(sec.id);
        nb.dataset.tip = sec.title;
        nb.dataset.sec = s.id;
        nb.setAttribute("aria-label", sec.title);
        nb.onclick = () => { s.scrollIntoView({ block: "start", behavior: "smooth" }); markNav(s.id); };
        strip.appendChild(nb);
        const card = h("div", "card");
        for (const spec of sec.rows) { const r = buildRow(spec); rows.set(spec.key, r); card.appendChild(r.el); }
        s.appendChild(card);
        sectionsEl.appendChild(s);
      }
      // Update shortcut at the strip's right end, so updating never needs a scroll to Tools.
      const up = h("button", "nav-btn nav-update");
      up.id = "navUpdate";
      up.innerHTML = icon("download");
      up.dataset.tip = "Update mentat";
      up.setAttribute("aria-label", "Update mentat");
      up.onclick = () => send({ type: "action", action: "update" });
      strip.appendChild(up);
      document.getElementById("openWsJson").style.visibility = state.hasWorkspace ? "visible" : "hidden";
      watchSections();
    }
    for (const sec of state.sections) {
      for (const spec of sec.rows) {
        const r = rows.get(spec.key);
        if (!r) continue;
        Object.assign(r.spec, spec);
        for (const fn of r.update) fn(r.spec);
      }
    }
  }

  // The section strip marks the section at the top of the view (the last one whose title has scrolled past).
  function markNav(id) {
    for (const b of document.querySelectorAll("#secNav .nav-btn")) b.setAttribute("aria-current", String(b.dataset.sec === id));
  }
  function currentSection() {
    const secs = Array.from(document.querySelectorAll(".section"));
    const top = (document.querySelector(".sticky").getBoundingClientRect().bottom || 0) + 8;
    let cur = secs[0];
    for (const s of secs) if (s.getBoundingClientRect().top <= top + 1) cur = s;
    if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2) cur = secs[secs.length - 1];
    return cur ? cur.id : "";
  }
  function watchSections() {
    let raf = 0;
    const on = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; markNav(currentSection()); }); };
    window.addEventListener("scroll", on, { passive: true });
    window.addEventListener("resize", on);
    markNav(currentSection());
  }

  // The chat's current mode tints the page like the rail: Ask bene, Edit oasis, Auto spice, Shai-Hulud ibad.
  function setMode(mode) {
    const mk = { ask: "m-ask", edit: "m-edit", auto: "m-auto", "shai-hulud": "m-worm" }[mode] || "m-edit";
    document.body.classList.remove("m-ask", "m-edit", "m-auto", "m-worm");
    document.body.classList.add(mk);
  }

  window.addEventListener("message", ({ data: m }) => {
    if (m.type === "state") applyState(m);
    else if (m.type === "mode") setMode(m.mode);
    else if (m.type === "models") { models = m.models || []; for (const r of rows.values()) if (r.fillModels) r.fillModels(); }
    else if (m.type === "saved") flashStatus("Saved");
    else if (m.type === "prs" && prRow) { prRow.lastPrs = m.prs || []; prRow.fill(m); }
    else if (m.type === "pr_done" && prRow) prRow.done(m);
    else if (m.type === "focus") {
      const r = rows.get(m.key);
      if (!r) return;
      r.el.scrollIntoView({ block: "center" });
      r.el.classList.add("flash");
      setTimeout(() => r.el.classList.remove("flash"), 900);
      if (r.open) { r.open(); return; }  // Try a PR from the chat menu: the list opens right away
      const inp = r.el.querySelector("input") || r.el.querySelector(".toggle, .seg button");
      if (inp) inp.focus();
    }
  });

  document.getElementById("openUserJson").onclick = () => send({ type: "open_json", scope: "user" });
  document.getElementById("openWsJson").onclick = () => send({ type: "open_json", scope: "workspace" });
  send({ type: "ready" });
})();
