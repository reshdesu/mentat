#!/usr/bin/env node
// Real VS Code check: run a uicheck recipe inside a real, sandboxed VS Code desktop window (headless, 1x),
// take screenshots and pixel measurements, then shut everything down. For bugs the uicheck harness
// (scripts/uicheck/run.mjs, Chromium + a fake host) cannot show: real fonts, real theme, real sidebar,
// the real webview iframe, the extension host. See docs/real-vscode-testing.md.
//
//   node scripts/vscode-real-check.mjs RECIPE.json [RECIPE.json...] [options]   run recipes, then tear down
//   node scripts/vscode-real-check.mjs open [options]                           start a sandbox, leave it running
//   node scripts/vscode-real-check.mjs eval 'JS'                                run JS in the open mentat panel
//   node scripts/vscode-real-check.mjs shot NAME [--crop SEL] [--zoom N]        screenshot the open sandbox
//   node scripts/vscode-real-check.mjs measure SEL                              rects of SEL in window pixels
//   node scripts/vscode-real-check.mjs stop                                     tear the open sandbox down
//
// Options:
//   --ext DIR        extension folder to load (default: this repo's vscode-extension, agent from this repo's src)
//   --installed      load the installed mentat extension (~/.vscode/extensions), agent = installed `mentat` CLI
//   --vsix FILE      load a built .vsix (e.g. dist/mentat-agent.vsix from scripts/build_vsix.py), agent from this repo's src
//   --theme dark,light   (default dark)      --out DIR  (default /tmp/mentat-real-check)
//   --size 1280x800  window size in CSS px  --sidebar 300,420  mentat sidebar width(s) in px, each runs (default: VS Code's own, ~298)
//   --setting k=v    extra VS Code setting, repeatable (JSON values: --setting mentat.railStyle='"dots"')
//   --show           show the window on the desktop (watch it work) instead of headless; --visible is the same
//   --my-profile     final check in YOUR setup: a throwaway copy of your VS Code user settings, keybindings,
//                    snippets and extensions (~/.config/Code/User, ~/.vscode/extensions; the originals are only
//                    read), your theme (unless --theme is given) and your display scaling. Not for CI.
//   --scale N        device scale factor (default 1; with --my-profile your display's, read from GNOME)
//
// Recipes use the scripts/uicheck step format (send, stop, click, press, clickCard, type, host, wait, assert,
// js, sleep, shot) plus: {"shot": "name", "crop": "#sel", "pad": 8, "zoom": 8} (1x crop, nearest-neighbour
// zoom), {"measure": "#sel", "as": "name"} (bounding rects in window pixels, saved to report.json),
// {"mouse": "#sel"} (a real mouse click through VS Code, not element.click()), {"key": "Escape"}.
// Recipe "vscodeSettings": {...} adds VS Code settings; "files" and "model" work as in uicheck.
// Recipe "sshHosts": "/tmp/mentat-ssh-hosts" points mentat at throwaway SSH hosts (scripts/ssh-test-hosts.sh).
// Not supported here: "reload", "attachImage", recipe "width" (use --sidebar, or recipe "sidebar"), layout-shift checks.
//
// --regions: at every full shot also save the panel alone (OUT/<tag>-<shot>.panel.png) and its named regions
// (OUT/<tag>-<shot>.regions.json, scripts/mockups/regions.mjs), for the fidelity score (scripts/mockups/fidelity.mjs).
// Output: OUT/<recipe>-<theme>-<shot>.png, OUT/report.json. Exit code 1 if any recipe failed.
// Local only: VS Code, the fake model and the CDP port all bind 127.0.0.1. Needs Node 22+ and VS Code.
import { spawn, spawnSync, execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import net from "node:net";

const HERE = path.dirname(new URL(import.meta.url).pathname);
const ROOT = path.resolve(HERE, "..");
const argv = process.argv.slice(2);
const opt = (name, dflt) => { const i = argv.indexOf(name); if (i < 0) return dflt; const v = argv[i + 1]; argv.splice(i, 2); return v; };
const opts = (name) => { const out = []; for (let v; (v = opt(name, null)) !== null;) out.push(v); return out; };
const flag = (name) => { const i = argv.indexOf(name); if (i < 0) return false; argv.splice(i, 1); return true; };
const outDir = path.resolve(opt("--out", path.join(os.tmpdir(), "mentat-real-check")));
// Scratch folders go on disk when /tmp is RAM (tmpfs): on Dec 18 /tmp held 9 GB of RAM when the PC froze.
function scratchBase() {
  const t = os.tmpdir();
  if (process.platform !== "linux" || process.env.TMPDIR) return t;
  let ram = false;
  try { ram = fs.readFileSync("/proc/mounts", "utf8").split("\n").some((l) => { const f = l.split(" "); return f[1] === t && f[2] === "tmpfs"; }); } catch {}
  if (!ram) return t;
  const d = path.join(os.homedir(), ".cache", "mentat", "tmp");
  fs.mkdirSync(d, { recursive: true });
  return d;
}
const SESSION = path.join(outDir, "session.json");
const themeOpt = opt("--theme", "");
const themes = (themeOpt || (argv.includes("--my-profile") ? "mine" : "dark")).split(",");  // "mine": your own theme
const [W, H] = opt("--size", "1280x800").split("x").map(Number);
const sidebars = opt("--sidebar", "0").split(",").map(Number);  // several (e.g. 300,420) run each recipe at each width
let sidebar = sidebars[0];
const extOpt = opt("--ext", ""), vsixOpt = opt("--vsix", ""), installed = flag("--installed");
const visible = flag("--show") || flag("--visible");
const myProfile = flag("--my-profile");
const dumpRegions = flag("--regions");
const { regionsJS } = await import(path.join(HERE, "mockups", "regions.mjs"));
const scaleOpt = opt("--scale", "");
const extraSettings = Object.fromEntries(opts("--setting").map((kv) => { const i = kv.indexOf("="); const v = kv.slice(i + 1); let j; try { j = JSON.parse(v); } catch { j = v; } return [kv.slice(0, i), j]; }));
fs.mkdirSync(outDir, { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (...a) => console.log(...a);
const freePort = () => new Promise((r) => { const s = net.createServer(); s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => r(p)); }); });
const waitHttp = async (url, ms = 20000) => { const t = Date.now() + ms; while (Date.now() < t) { try { const r = await fetch(url); if (r.ok) return r; } catch {} await sleep(200); } throw new Error("no answer from " + url); };

function findCode() {
  for (const c of [process.env.MENTAT_VSCODE, "/usr/share/code/code", "/opt/visual-studio-code/code", "/snap/code/current/usr/share/code/code",
    "/Applications/Visual Studio Code.app/Contents/MacOS/Electron"]) if (c && fs.existsSync(c)) return c;
  throw new Error("VS Code not found; set MENTAT_VSCODE to its Electron binary (e.g. /usr/share/code/code, not the `code` shell script)");
}

// ---------- --my-profile: the person's own VS Code setup, copied, never written ----------
const USER_DIR = process.env.MENTAT_VSCODE_USER || (process.platform === "darwin"
  ? path.join(os.homedir(), "Library", "Application Support", "Code", "User") : path.join(os.homedir(), ".config", "Code", "User"));
const USER_EXTS = path.join(os.homedir(), ".vscode", "extensions");
// settings.json is JSONC: drop comments and trailing commas, leave strings alone.
function parseJsonc(text) {
  let out = "", i = 0;
  while (i < text.length) {
    const ch = text[i];
    if (ch === '"') { let j = i + 1; while (j < text.length && text[j] !== '"') j += text[j] === "\\" ? 2 : 1; out += text.slice(i, j + 1); i = j + 1; }
    else if (ch === "/" && text[i + 1] === "/") { while (i < text.length && text[i] !== "\n") i++; }
    else if (ch === "/" && text[i + 1] === "*") { const j = text.indexOf("*/", i + 2); i = j < 0 ? text.length : j + 2; }
    else { out += ch; i++; }
  }
  return JSON.parse(out.replace(/,(\s*[}\]])/g, "$1") || "{}");
}
// The display scaling the person's VS Code renders at: GNOME's primary monitor scale (monitors.xml, else
// the scaling-factor setting) times the text scaling factor, which Chromium also applies. 1 if unknown.
function detectScale() {
  let scale = 1, text = 1;
  try {
    const xml = fs.readFileSync(path.join(os.homedir(), ".config", "monitors.xml"), "utf8");
    const lm = [...xml.matchAll(/<logicalmonitor>([\s\S]*?)<\/logicalmonitor>/g)].map((m) => m[1]);
    const prim = lm.find((m) => /<primary>yes<\/primary>/.test(m)) || lm[0];
    const s = prim && prim.match(/<scale>([\d.]+)<\/scale>/);
    if (s) scale = Number(s[1]) || 1;
  } catch {}
  try {
    const g = Number(execFileSync("gsettings", ["get", "org.gnome.desktop.interface", "scaling-factor"], { encoding: "utf8" }).trim().split(" ").pop());
    if (g > 0 && scale === 1) scale = g;
    text = Number(execFileSync("gsettings", ["get", "org.gnome.desktop.interface", "text-scaling-factor"], { encoding: "utf8" }).trim()) || 1;
  } catch {}
  return Math.round(scale * text * 100) / 100;
}
// null = leave it to the real display (a --show window in your own setup)
const SCALE = scaleOpt ? Number(scaleOpt) : myProfile ? (visible ? null : detectScale()) : 1;
function copyMyProfile(ud, exts, skipMentat) {
  const user = path.join(ud, "User");
  let settings = {};
  if (fs.existsSync(USER_DIR)) {
    for (const f of ["settings.json", "keybindings.json", "snippets"]) {
      const src = path.join(USER_DIR, f);
      if (fs.existsSync(src)) fs.cpSync(src, path.join(user, f), { recursive: true });
    }
    try { settings = parseJsonc(fs.readFileSync(path.join(USER_DIR, "settings.json"), "utf8")); }
    catch (e) { log(`   (could not read your settings.json: ${e.message}; using VS Code defaults)`); }
  } else log(`   (no VS Code user folder at ${USER_DIR}; set MENTAT_VSCODE_USER)`);
  let n = 0;
  if (fs.existsSync(USER_EXTS)) {
    for (const d of fs.readdirSync(USER_EXTS)) {
      if (skipMentat && /^mentat\.mentat-agent/.test(d)) continue;  // the extension under test replaces it
      if (d === ".obsolete") continue;
      fs.cpSync(path.join(USER_EXTS, d), path.join(exts, d), { recursive: true, dereference: true });
      if (d !== "extensions.json") n++;
    }
  }
  return { settings, extensions: n };
}

// ---------- which extension to load ----------
function resolveExtension(tmp) {
  if (installed) {
    const base = path.join(os.homedir(), ".vscode", "extensions");
    const dirs = fs.readdirSync(base).filter((d) => /^mentat\.mentat-agent-\d/.test(d))
      .sort((a, b) => a.split("-").pop().localeCompare(b.split("-").pop(), undefined, { numeric: true }));
    if (!dirs.length) throw new Error("no installed mentat extension in " + base);
    return { dir: path.join(base, dirs.at(-1)), devRoot: "", label: "installed " + dirs.at(-1) };
  }
  if (vsixOpt) {
    const dest = path.join(tmp, "vsix");
    execFileSync("python3", ["-c", "import sys,zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])", path.resolve(vsixOpt), dest]);
    return { dir: path.join(dest, "extension"), devRoot: ROOT, label: "vsix " + vsixOpt };
  }
  const dir = path.resolve(extOpt || path.join(ROOT, "vscode-extension"));
  // --ext CHECKOUT/vscode-extension of another mentat checkout (an approved mockup's commit): its agent too.
  const other = path.dirname(dir);
  const devRoot = extOpt && fs.existsSync(path.join(other, "src", "mentat")) ? other : ROOT;
  return { dir, devRoot, label: "source " + dir };
}

// ---------- a small CDP client over the workbench page, with the webview frames auto-attached ----------
async function connect(port) {
  let page;
  for (let i = 0; i < 100 && !page; i++) {
    try { page = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find((t) => t.type === "page" && t.url.includes("workbench")); } catch {}
    if (!page) await sleep(200);
  }
  if (!page) throw new Error("VS Code workbench did not open a debug target on port " + port);
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
  let id = 0; const pend = new Map(); const contexts = []; const errors = [];
  const cdp = (method, params = {}, sessionId) => new Promise((r) => { const i = ++id; pend.set(i, r); ws.send(JSON.stringify({ id: i, method, params, sessionId })); });
  const attach = { autoAttach: true, waitForDebuggerOnStart: false, flatten: true };
  ws.onmessage = (e) => {
    const d = JSON.parse(e.data);
    if (d.id && pend.has(d.id)) { pend.get(d.id)(d); pend.delete(d.id); return; }
    if (d.method === "Target.attachedToTarget") {
      const sid = d.params.sessionId;
      cdp("Runtime.enable", {}, sid); cdp("Target.setAutoAttach", attach, sid);
    } else if (d.method === "Runtime.executionContextCreated" && d.sessionId) contexts.push({ sid: d.sessionId, id: d.params.context.id });
    else if (d.method === "Runtime.executionContextDestroyed") { const k = contexts.findIndex((c) => c.sid === d.sessionId && c.id === d.params.executionContextId); if (k >= 0) contexts.splice(k, 1); }
    else if (d.method === "Runtime.exceptionThrown" && d.sessionId) errors.push("exception: " + (d.params.exceptionDetails.exception?.description || d.params.exceptionDetails.text).split("\n")[0]);
    else if (d.method === "Runtime.consoleAPICalled" && d.sessionId && d.params.type === "error") errors.push("console.error: " + d.params.args.map((a) => a.value ?? a.description).join(" ").slice(0, 300));
  };
  await cdp("Target.setAutoAttach", attach);
  const ev = async (expr, sid, ctx) => {
    const r = await cdp("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true, contextId: ctx }, sid);
    if (r.error) throw new Error(r.error.message);
    if (r.result?.exceptionDetails) throw new Error(r.result.exceptionDetails.exception?.description || "evaluate failed");
    return r.result?.result?.value;
  };
  let panel = null; // { sid, id } of the frame that steps run in: the chat panel (window.__mentat), or another webview
  // Recipe step {"frame": "settings"} moves steps into the mentat Settings tab; {"frame": "panel"} moves them back.
  const FRAMES = { panel: "typeof window.__mentat === 'object'", settings: "!!document.querySelector('main.wrap #sections .row')" };
  let frame = "panel";
  const findPanel = async (ms = 30000) => {
    const t = Date.now() + ms;
    while (Date.now() < t) {
      for (const c of [...contexts]) { try { if (await ev(FRAMES[frame], c.sid, c.id)) return (panel = c); } catch {} }
      await sleep(300);
    }
    throw new Error(frame === "panel" ? "mentat panel not found (no frame with window.__mentat)" : `mentat ${frame} frame not found`);
  };
  const useFrame = async (name, ms) => { if (!FRAMES[name]) throw new Error("unknown frame " + name); frame = name; panel = null; await findPanel(ms); };
  const inPanel = async (expr) => {
    for (let k = 0; k < 2; k++) {
      if (!panel || !contexts.includes(panel)) await findPanel();
      try { return await ev(expr, panel.sid, panel.id); } catch (e) { if (k || !/context|Cannot find/i.test(e.message)) throw e; panel = null; }
    }
  };
  const top = (expr) => ev(expr);
  // Offset of the panel's document inside the window: the visible webview iframe in the workbench, plus the
  // inner #active-frame inside it (normally 0,0).
  // With several webviews showing (panel and Settings tab), it is the visible one whose size matches the frame's.
  const panelOffset = async () => {
    const sz = await inPanel("[innerWidth, innerHeight]").catch(() => null);
    return top(`(() => { const sz = ${JSON.stringify(sz)}; const fs = [...document.querySelectorAll('iframe.webview')].map((e) => e.getBoundingClientRect()).filter((r) => r.width > 0 && r.height > 0); if (!fs.length) return null; const d = (r) => sz ? Math.abs(r.width - sz[0]) + Math.abs(r.height - sz[1]) : 0; const f = fs.sort((a, b) => d(a) - d(b))[0]; return [f.left, f.top, f.width, f.height]; })()`);
  };
  const mouse = async (x, y) => { for (const type of ["mouseMoved", "mousePressed", "mouseReleased"]) await cdp("Input.dispatchMouseEvent", { type, x, y, button: "left", clickCount: 1 }); };
  const key = async (k) => { for (const type of ["keyDown", "keyUp"]) await cdp("Input.dispatchKeyEvent", { type, key: k, code: k, windowsVirtualKeyCode: { Escape: 27, Enter: 13, Tab: 9, F1: 112 }[k] || 0 }); };
  return { cdp, ev, top, inPanel, findPanel, useFrame, panelOffset, mouse, key, errors, close: () => { try { ws.close(); } catch {} } };
}

// ---------- start / stop one sandbox ----------
async function startSandbox(theme, recipe = {}) {
  const tmp = fs.mkdtempSync(path.join(scratchBase(), "mentat-real-"));
  const ext = resolveExtension(tmp);
  const work = path.join(tmp, "ws"), ud = path.join(tmp, "user-data"), exts = path.join(tmp, "extensions");
  for (const d of [work, path.join(work, ".vscode"), path.join(ud, "User"), exts]) fs.mkdirSync(d, { recursive: true });
  fs.writeFileSync(path.join(work, "README.md"), "# real VS Code check workspace\n");
  for (const [rel, content] of Object.entries(recipe.files || {})) {
    const dest = path.join(work, rel);
    if (!dest.startsWith(work + path.sep)) continue;
    fs.mkdirSync(path.dirname(dest), { recursive: true }); fs.writeFileSync(dest, content);
  }
  const model = (recipe.model && recipe.model.model) || "fake:1b";
  const themeName = theme === "light" ? "Default Light Modern" : "Default Dark Modern";
  const quiet = { "security.workspace.trust.enabled": false, "workbench.startupEditor": "none", "telemetry.telemetryLevel": "off",
    "update.mode": "none", "extensions.autoCheckUpdates": false, "extensions.autoUpdate": false, "workbench.enableExperiments": false,
    "workbench.tips.enabled": false };
  let profile = "clean profile";
  if (myProfile) {
    // Your settings win (theme, fonts, zoom, AI features, sidebars); only update/trust/telemetry noise is off.
    const mine = copyMyProfile(ud, exts, !installed);
    const s = { ...mine.settings, ...quiet, ...(themeOpt ? { "workbench.colorTheme": themeName } : {}) };
    fs.writeFileSync(path.join(ud, "User", "settings.json"), JSON.stringify(s, null, 1));
    profile = `your profile (copy: ${mine.extensions} extensions, theme ${s["workbench.colorTheme"] || "VS Code default"}, zoom ${s["window.zoomLevel"] ?? 0})`;
  } else {
    fs.writeFileSync(path.join(ud, "User", "settings.json"), JSON.stringify({
      "workbench.colorTheme": themeName, "window.zoomLevel": 0, ...quiet,
      "chat.disableAIFeatures": true, "workbench.secondarySideBar.defaultVisibility": "hidden",
    }, null, 1));
  }
  fs.writeFileSync(path.join(work, ".vscode", "settings.json"), JSON.stringify({
    "mentat.model": model, "mentat.orchestrator": !!recipe.orchestrator, ...(recipe.vscodeSettings || {}), ...extraSettings,
  }, null, 1));
  // Recipe "git": true makes the workspace a git repo with one commit (worktrees, checkpoints).
  if (recipe.git) {
    const g = (...a) => execFileSync("git", a, { cwd: work, stdio: "ignore" });
    g("init", "-q", "-b", "main");
    g("config", "user.name", "real-check");
    g("config", "user.email", "real-check@localhost");
    fs.writeFileSync(path.join(work, ".gitignore"), "__pycache__/\n");
    g("add", "-A");
    g("commit", "-q", "-m", "init");
  }
  // The fake model (scripts/uicheck/fake_ollama.py), unless the recipe asks for the real local Ollama.
  let ollama = "http://127.0.0.1:11434", modelProc = null;
  if (!recipe.real) {
    const oport = await freePort();
    fs.writeFileSync(path.join(tmp, "fake-model.json"), JSON.stringify(recipe.model || { turns: [] }));
    modelProc = spawn("python3", [path.join(ROOT, "scripts", "uicheck", "fake_ollama.py"), path.join(tmp, "fake-model.json"),
      "--port", String(oport), "--log", path.join(tmp, "fake-requests.jsonl")], { stdio: "ignore", detached: true });
    ollama = `http://127.0.0.1:${oport}`;
  }
  await waitHttp(`${ollama}/api/version`);
  const port = await freePort();
  const env = { ...process.env, MENTAT_OLLAMA_API: ollama };
  delete env.MENTAT_DEV_ROOT; delete env.ELECTRON_RUN_AS_NODE; delete env.VSCODE_IPC_HOOK_CLI;
  if (ext.devRoot) env.MENTAT_DEV_ROOT = ext.devRoot;
  env.XDG_DATA_HOME = path.join(tmp, "data");  // the Context page's store stays in the sandbox (src/mentat/context.py)
  env.MENTAT_SOURCES_FILE = path.join(tmp, "config", "sources.json");  // Settings > Model sources never edits the runner's own
  env.MENTAT_MODEL_ENSURE = "off";  // never start a real model download from a sandbox (#437)
  env.MENTAT_GPU_QUEUE = "off";  // the host never answers gpu_queue itself, so a recipe's fake queue is not replaced by the real one
  // Likewise the SSH hosts list: recipes play it, the runner's ~/.ssh/config never shows. A recipe with
  // "sshHosts": DIR (scripts/ssh-test-hosts.sh) talks to those throwaway hosts instead, never the real ones.
  if (recipe.sshHosts) env.MENTAT_SSH_DIR = path.resolve(recipe.sshHosts);
  else env.MENTAT_HOSTS = "off";
  env.MENTAT_HW = env.MENTAT_HW || "full";  // same hardware tier on every machine
  Object.assign(env, recipe.env || {});  // recipe "env", e.g. MENTAT_HW=cpu
  // Try a PR never installs from a sandbox: a recipe's stub answers `mentat try`, else it fails at once.
  env.MENTAT_TRY_CLI = recipe.tryStub ? path.resolve(ROOT, recipe.tryStub) : "false";
  // Recipe "modelEnsureStub": "stub.sh" lets the start-up model check run, with that stub as the agent's python3
  // (it answers `models ensure`, see scripts/uicheck/real/stubs/model-ensure.sh). Without a stub it stays off.
  if (recipe.modelEnsureStub && ext.devRoot) {  // the stub is only used with a dev agent (not --installed)
    env.MENTAT_DEV_PYTHON = path.resolve(ROOT, recipe.modelEnsureStub); delete env.MENTAT_MODEL_ENSURE; }
  else env.MENTAT_MODEL_ENSURE = "off";
  const args = [work, `--user-data-dir=${ud}`, `--extensions-dir=${exts}`, `--extensionDevelopmentPath=${ext.dir}`,
    `--remote-debugging-port=${port}`, "--remote-debugging-address=127.0.0.1"]
    .concat(SCALE ? [`--force-device-scale-factor=${SCALE}`] : []).concat(["--disable-gpu", "--new-window", "--skip-welcome", "--skip-release-notes", "--disable-workspace-trust"])
    .concat(visible ? [] : ["--ozone-platform=headless"])
    .concat(process.getuid && process.getuid() === 0 ? ["--no-sandbox"] : []);  // Electron refuses root without it (cloud containers)
  const codeProc = spawn(findCode(), args, { env, stdio: ["ignore", fs.openSync(path.join(tmp, "vscode.log"), "a"), fs.openSync(path.join(tmp, "vscode.log"), "a")], detached: true });
  const sb = { tmp, ud, work, port, ext: ext.label, extDir: ext.dir, profile, scale: SCALE || 0, pids: [codeProc.pid, modelProc && modelProc.pid].filter(Boolean), theme };
  try {
    const c = await connect(port);
    await c.cdp("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: SCALE || 0, mobile: false });
    // Open the mentat view with a real click on its activity bar icon.
    let icon = null;
    for (let i = 0; i < 100 && !icon; i++) {
      icon = await c.top(`(() => { const e = [...document.querySelectorAll('.activitybar .action-item, .activitybar .action-label')].find((x) => /^mentat/i.test(x.getAttribute('aria-label') || '')); if (!e) return null; const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()`).catch(() => null);
      if (!icon) await sleep(300);
    }
    if (!icon) throw new Error("mentat icon not in the activity bar (extension did not load? see " + path.join(tmp, "vscode.log") + ")");
    await c.mouse(icon[0], icon[1]);
    await c.findPanel(40000);
    // Park the mouse in the editor area: left on the icon, VS Code's "mentat" hover label sat over the chat in every shot.
    await c.cdp("Input.dispatchMouseEvent", { type: "mouseMoved", x: W - 40, y: Math.round(H / 2) });
    if (sidebar) await setSidebar(c, sidebar);
    const t = Date.now() + 20000;
    while (Date.now() < t && !(await c.inPanel("(() => { const s = window.__mentat.state(); return s.messages !== undefined && document.getElementById('modelBadge') && document.getElementById('modelBadge').textContent.length > 0; })()").catch(() => false))) await sleep(200);
    sb.info = await c.inPanel("({ dpr: devicePixelRatio, w: innerWidth, h: innerHeight, theme: document.body.dataset.vscodeThemeId || '' })");
    await c.inPanel("window.__mentat.pin && window.__mentat.pin()");  // the same welcome quote every run (mockups)
    // The theme VS Code actually applied (with no workbench.colorTheme setting that is its default, e.g. "Dark 2026").
    if (sb.info.theme) sb.profile = sb.profile.replace(/theme [^,]*,/, `theme ${sb.info.theme},`);
    sb.info.vscode = await c.top("navigator.userAgent.match(/Code\\/([\\d.]+)/)?.[1] || ''");
    return { sb, c };
  } catch (e) { stopSandbox(sb); throw e; }
}

// Drag the sash between the sidebar and the editor until the sidebar is `px` wide.
async function setSidebar(c, px) {
  const r = await c.top(`(() => { const s = document.querySelector('.part.sidebar'); if (!s) return null; const b = s.getBoundingClientRect(); return [b.left, b.right, b.top + b.height / 2]; })()`);
  if (!r) return;
  const [left, right, y] = r, to = left + px;
  await c.cdp("Input.dispatchMouseEvent", { type: "mouseMoved", x: right, y });
  await c.cdp("Input.dispatchMouseEvent", { type: "mousePressed", x: right, y, button: "left", clickCount: 1 });
  for (let k = 1; k <= 10; k++) await c.cdp("Input.dispatchMouseEvent", { type: "mouseMoved", x: right + (to - right) * k / 10, y, button: "left", buttons: 1 });
  await c.cdp("Input.dispatchMouseEvent", { type: "mouseReleased", x: to, y, button: "left", clickCount: 1 });
  await sleep(500);
}

function stopSandbox(sb) {
  for (const pid of sb.pids || []) { try { process.kill(-pid, "SIGTERM"); } catch {} }
  // Backstop: anything still holding the sandbox's own user-data dir (VS Code helpers that left the group).
  try { execFileSync("pkill", ["-f", sb.ud]); } catch {}
  const t = Date.now() + 5000;
  while (Date.now() < t) { try { execFileSync("pgrep", ["-f", sb.ud]); } catch { break; } execFileSync("sleep", ["0.2"]); }
  try { execFileSync("pkill", ["-9", "-f", sb.ud]); } catch {}
  for (const pid of sb.pids || []) { try { process.kill(-pid, "SIGKILL"); } catch {} }
  try { fs.rmSync(sb.tmp, { recursive: true, force: true }); } catch {}
}

// ---------- screenshots and measurements ----------
async function measure(c, sel) {
  const off = (await c.panelOffset()) || [0, 0];
  const rects = await c.inPanel(`[...document.querySelectorAll(${JSON.stringify(sel)})].map((e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; })`);
  return rects.map(([l, t, r, b]) => ({ left: l + off[0], top: t + off[1], right: r + off[0], bottom: b + off[1], width: r - l, height: b - t }));
}
async function shot(c, file, crop, pad = 8, zoom = 0) {
  const params = { format: "png" };
  let clip = null;
  if (crop) {
    const rs = await measure(c, crop);
    if (!rs.length) throw new Error(`crop: nothing matches ${crop}`);
    const l = Math.min(...rs.map((r) => r.left)) - pad, t = Math.min(...rs.map((r) => r.top)) - pad;
    const r = Math.max(...rs.map((x) => x.right)) + pad, b = Math.max(...rs.map((x) => x.bottom)) + pad;
    clip = { x: Math.max(0, Math.floor(l)), y: Math.max(0, Math.floor(t)), width: Math.ceil(r - l), height: Math.ceil(b - t), scale: 1 };
    params.clip = clip;
  }
  const r = await c.cdp("Page.captureScreenshot", params);
  if (!r.result) throw new Error("screenshot failed: " + JSON.stringify(r.error));
  fs.writeFileSync(file, Buffer.from(r.result.data, "base64"));
  const files = [file];
  if (zoom > 1) {
    const zf = file.replace(/\.png$/, `-x${zoom}.png`);
    try {
      execFileSync("python3", ["-c", "import sys; from PIL import Image; im=Image.open(sys.argv[1]); z=int(sys.argv[3]); im.resize((im.width*z, im.height*z), Image.NEAREST).save(sys.argv[2])", file, zf, String(zoom)]);
      files.push(zf);
    } catch { log(`   (zoom skipped: python3 Pillow not available)`); }
  }
  return { files, clip };
}

// ---------- UI limits, checked at every shot and at the end of each recipe (recipe "uiLimits": false skips) ----------
// The person's rule (.mentat/rules.md 13): minimal UI. Tooltips are mentat's themed one (data-tip, rail.js); a
// native title attribute is a failure (the OS's grey box). Tooltip text is checked too: each line six words at most
// (paths and a tooltip that only repeats the element's own, possibly cut-off, text are exempt, and so is a
// data-tip-kind="list" list of items). Open popovers and a showing tooltip must sit inside the panel, and popovers
// stay within a height budget.
const UI_LIMITS = `(() => {
  const bad = [];
  const words = (line) => line.split(/\\s+/).filter((w) => w && !/[\\/~]/.test(w) && /[A-Za-z]/.test(w)).length;
  for (const e of document.querySelectorAll("body [title]")) bad.push("native title tooltip on " + e.tagName.toLowerCase() + "." + String(e.className || "").split(" ")[0] + ": " + JSON.stringify((e.getAttribute("title") || "").slice(0, 60)));
  for (const e of document.querySelectorAll("[data-tip]")) {
    const t = e.dataset.tip || "";
    if (!t || t.trim() === (e.textContent || "").trim() || e.dataset.tipKind === "list") continue;
    for (const line of t.split("\\n")) if (words(line) > 6) { bad.push("tooltip over 6 words: " + JSON.stringify(line.slice(0, 90))); break; }
  }
  const W = innerWidth, H = innerHeight, budget = Math.min(320, Math.round(H * 0.6));
  for (const p of document.querySelectorAll(".mode-pop.open, .usage-pop.open, .allow-pop.open, .model-menu.open, .m-tip.on")) {
    const r = p.getBoundingClientRect(), n = (p.id ? "#" + p.id : p.className.split(" ")[0]);
    if (r.left < 0 || r.top < 0 || r.right > W || r.bottom > H) bad.push(n + " leaves the panel: " + [r.left, r.top, r.right, r.bottom].map(Math.round) + " in " + W + "x" + H);
    if (r.height > budget && !p.classList.contains("m-tip")) bad.push(n + " is " + Math.round(r.height) + "px tall, budget " + budget);
  }
  return [...new Set(bad)];
})()`;

// ---------- one recipe in one theme ----------
async function runOne(recipe, theme) {
  const tag = `${recipe.name}-${theme}` + (sidebars.length > 1 ? `-w${sidebar || "default"}` : "");
  const failures = [], shots = [], measures = {}, skipped = [];
  let sb = null, c = null;
  try {
    ({ sb, c } = await startSandbox(theme, recipe));
    log(`   VS Code ${sb.info.vscode}, ${sb.ext}, ${sb.profile}, panel ${sb.info.w}x${sb.info.h} at devicePixelRatio ${sb.info.dpr}`);
    const state = (expr) => `(() => { const s = window.__mentat ? window.__mentat.state() : {}; return (${expr}); })()`;
    const waitFor = async (expr, ms) => { const t = Date.now() + ms; while (Date.now() < t) { try { if (await c.inPanel(state(expr))) return true; } catch {} await sleep(100); } return false; };
    const QS = "((x) => document.querySelector(x))";
    for (const [i, step] of (recipe.steps || []).entries()) {
      const label = `step ${i + 1} ${JSON.stringify(step).slice(0, 80)}`;
      const ms = step.timeout || 15000;
      if ("send" in step) await c.inPanel(`window.__mentat.send(${JSON.stringify(step.send)})`);
      else if ("stop" in step) await c.inPanel("window.__mentat.stop()");
      else if ("clickCard" in step) { if (!(await waitFor(`window.__mentat.clickCard(${JSON.stringify(step.clickCard)})`, ms))) failures.push(`${label}: no card button "${step.clickCard}"`); }
      else if ("host" in step) await c.inPanel(`window.postMessage(${JSON.stringify(step.host)}, "*")`);
      else if ("type" in step) await c.inPanel(`(() => { const e = ${QS}(${JSON.stringify(step.type[0])}); e.value = ${JSON.stringify(step.type[1])}; e.dispatchEvent(new Event("input")); })()`);
      // A real mouse press hides mentat's tooltip and leaves no keyboard focus ring; .click() does neither, so focus
      // moved by the click (e.g. Overview's back button) armed its tip, which the settle wait then caught on screen.
      else if ("click" in step) await c.inPanel(`${QS}(${JSON.stringify(step.click)}).click(); window.__mTip && window.__mTip.hide()`);
      else if ("mouse" in step) { const [r] = await measure(c, step.mouse); if (!r) failures.push(`${label}: nothing matches`); else await c.mouse(r.left + r.width / 2, r.top + r.height / 2); }
      else if ("hover" in step) {
        // A real mouse move (no click), so :hover styles apply. {"hover": null} moves the mouse away.
        if (!step.hover) await c.cdp("Input.dispatchMouseEvent", { type: "mouseMoved", x: 1, y: 1 });
        else { const [r] = await measure(c, step.hover); if (!r) failures.push(`${label}: nothing matches`); else {
          // From outside first: after a --regions panel capture the page can miss a move that starts on the target.
          await c.cdp("Input.dispatchMouseEvent", { type: "mouseMoved", x: 1, y: 1 });
          await c.cdp("Input.dispatchMouseEvent", { type: "mouseMoved", x: r.left + r.width / 2, y: r.top + r.height / 2 });
        } }
      }
      else if ("key" in step) await c.key(step.key);
      else if ("frame" in step) await c.useFrame(step.frame, ms);
      else if ("workbench" in step) {
        // A real click on a workbench element (outside the webviews), e.g. a view title action.
        const r = await c.top(`(() => { const e = document.querySelector(${JSON.stringify(step.workbench)}); if (!e) return null; const b = e.getBoundingClientRect(); return [b.left + b.width / 2, b.top + b.height / 2]; })()`);
        if (!r) failures.push(`${label}: nothing matches in the workbench`); else await c.mouse(r[0], r[1]);
      }
      else if ("workbenchAssert" in step) { if (!(await c.top(step.workbenchAssert))) failures.push(`${label}: ${step.msg || "assert failed"}`); }
      else if ("js" in step) { const v = await c.inPanel(step.js); if (v !== undefined && v !== null) log(`   js -> ${JSON.stringify(v).slice(0, 300)}`); }
      else if ("press" in step) {
        const js = `(() => { const b = Array.from(document.querySelectorAll("button")).find((x) => !x.disabled && x.getClientRects().length && x.textContent.trim().startsWith(${JSON.stringify(step.press)})); if (b) b.click(); return !!b; })()`;
        if (!(await waitFor(js, ms))) failures.push(`${label}: no visible button "${step.press}"`);
      }
      else if ("wait" in step) { if (!(await waitFor(step.wait, ms))) failures.push(`${label}: timed out after ${ms} ms; state ${JSON.stringify(await c.inPanel("window.__mentat ? window.__mentat.state() : null")).slice(0, 400)}`); }
      else if ("assert" in step) { if (!(await c.inPanel(state(step.assert)))) failures.push(`${label}: ${step.msg || "assert failed"}`); }
      else if ("sleep" in step) await sleep(step.sleep);
      else if ("measure" in step) { const name = step.as || step.measure; measures[name] = await measure(c, step.measure); log(`   measure ${name}: ${JSON.stringify(measures[name].map((r) => [r.left, r.top, r.right, r.bottom]))}`); }
      else if ("shot" in step) {
        // The turn rail is placed by a queued sync; on a slow machine a picture taken right after a card or a
        // popover appeared caught it a few pixels off (states scored 80 against their own mockup). Ask for one
        // more sync and let it land, so the same state always draws the same way.
        try { await c.inPanel("window.dispatchEvent(new Event('resize'))"); } catch {}
        await sleep(100);
        // Then wait for the panel itself to be still (and the Overview badge in step with the cards), not a fixed time.
        // Older panels (mockups drawn from an approved commit) have no quiet(); their badge timer is 1 s.
        // (The Settings tab has no window.__mentat: it keeps the plain wait.)
        const kind = await c.inPanel("!window.__mentat ? 'none' : typeof window.__mentat.quiet === 'function' ? 'quiet' : 'old'");
        if (kind === "quiet") { if (!(await waitFor("window.__mentat.quiet(400)", 4000))) log("   (panel still changing after 4 s; shooting anyway)"); }
        else await sleep(kind === "old" ? 1100 : 400);
        const r = await shot(c, path.join(outDir, `${tag}-${step.shot}.png`), step.crop, step.pad ?? 8, step.zoom || 0);
        shots.push(...r.files); log(`   shot ${r.files.join(" ")}${r.clip ? ` (crop at ${r.clip.x},${r.clip.y} ${r.clip.width}x${r.clip.height})` : ""}`);
        // "regions": false on a shot: not a panel state (e.g. a native VS Code notification), so no fidelity
        // state and no mockup drawn from an older commit, whose extension can't show it anyway.
        if (dumpRegions && !step.crop && step.regions !== false) {
          const base = path.join(outDir, `${tag}-${step.shot}`);
          const off = await c.panelOffset();
          if (off) {
            // A full capture cropped with Pillow: a clipped Page.captureScreenshot leaves Electron's hit testing off,
            // so a later hover step stops reaching the panel (the reactions recipe's tooltip check failed).
            const p = await c.cdp("Page.captureScreenshot", { format: "png" });
            if (p.result) {
              fs.writeFileSync(base + ".full.png", Buffer.from(p.result.data, "base64"));
              const box = off.map((v) => Math.round(v));
              const py = spawnSync("python3", ["-c", "import sys; from PIL import Image; x, y, w, h = map(int, sys.argv[3:]); Image.open(sys.argv[1]).crop((x, y, x + w, y + h)).save(sys.argv[2])",
                base + ".full.png", base + ".panel.png", ...box.map(String)], { encoding: "utf8" });
              if (py.status !== 0) failures.push(`${label}: panel crop failed (needs Pillow): ${(py.stderr || "").trim().split("\n").pop()}`);
              fs.rmSync(base + ".full.png", { force: true });
            }
          }
          fs.writeFileSync(base + ".regions.json", JSON.stringify(await c.inPanel(regionsJS())));
        }
        if (recipe.uiLimits !== false) for (const b of await c.inPanel(UI_LIMITS)) failures.push(`${label}: ${b}`);
      }
      else skipped.push(label);
      for (const e of c.errors.splice(0)) failures.push(`${label}: ${e}`);
    }
    if (recipe.uiLimits !== false) for (const b of await c.inPanel(UI_LIMITS)) failures.push(`end: ${b}`);
  } catch (e) {
    failures.push(String(e.message || e));
  } finally {
    if (c) c.close();
    if (sb) stopSandbox(sb);
  }
  for (const s of skipped) log(`   skipped (not supported in real VS Code): ${s}`);
  return { recipe: recipe.name, theme, ok: failures.length === 0, failures, shots, measures, skipped, panel: sb && sb.info ? [sb.info.w, sb.info.h] : null, vscode: sb && sb.info && sb.info.vscode, extension: sb && sb.ext, profile: sb && sb.profile, dpr: sb && sb.info && sb.info.dpr };
}

// ---------- machine guard ----------
// Every real VS Code costs ~0.5 GB, and many threads run checks at once: on Dec 17 ~117 launches in an hour
// filled RAM and swap and froze the PC. So a sandbox needs one of MENTAT_REAL_MAX (default 2) slots shared by
// every checkout, and MemAvailable >= MENTAT_REAL_MIN_FREE_GB (4). Swap use alone does not block (swap stays
// full long after the pressure is gone), but with swap over 90% full there is no cushion left (the Dec 18
// freeze), so then it wants twice that much free RAM.
// It waits up to MENTAT_REAL_WAIT seconds (900), then gives up. Waiting notes go to stderr, so stdout keeps its lines.
const SLOTS = path.join(os.homedir(), ".cache", "mentat", "real-vscode-slots");
const alive = (pid) => { try { process.kill(pid, 0); return true; } catch (e) { return e.code === "EPERM"; } };
function memoryShort() {
  if (process.platform !== "linux") return "";
  let m; try { m = Object.fromEntries(fs.readFileSync("/proc/meminfo", "utf8").split("\n").map((l) => l.split(/:\s+/)).filter((p) => p.length > 1).map(([k, v]) => [k, parseInt(v, 10) * 1024])); } catch { return ""; }
  const swapFull = m.SwapTotal > 0 && m.SwapFree < 0.1 * m.SwapTotal;
  const minFree = Number(process.env.MENTAT_REAL_MIN_FREE_GB || 4) * 2 ** 30 * (swapFull ? 2 : 1);
  if (m.MemAvailable < minFree) return `only ${(m.MemAvailable / 2 ** 30).toFixed(1)} GB RAM free${swapFull ? " and swap is full" : ""}`;
  return "";
}
async function takeSlot() {
  const max = Math.max(1, Number(process.env.MENTAT_REAL_MAX || 2));
  const until = Date.now() + 1000 * Number(process.env.MENTAT_REAL_WAIT || 900);
  fs.mkdirSync(SLOTS, { recursive: true });
  let said = 0, why = "";
  for (;;) {
    for (const f of fs.readdirSync(SLOTS)) {  // a slot whose owner died is free again
      const pid = Number(fs.readFileSync(path.join(SLOTS, f), "utf8"));
      if (pid && !alive(pid)) fs.rmSync(path.join(SLOTS, f), { force: true });
    }
    why = memoryShort();
    if (!why) {
      for (let i = 1; i <= max; i++) {
        const file = path.join(SLOTS, `slot-${i}`);
        try { fs.writeFileSync(file, String(process.pid), { flag: "wx" }); return file; } catch {}
      }
      why = `${max} real VS Code checks already running`;
    }
    if (Date.now() > until) { console.error(`GIVE UP: ${why} (waited ${process.env.MENTAT_REAL_WAIT || 900} s). Close something and retry.`); process.exit(3); }
    if (Date.now() - said > 30000) { console.error(`waiting: ${why}`); said = Date.now(); }
    await sleep(5000);
  }
}
let slot = "";
const needsSlot = argv.length > 0 && !["_hold", "eval", "shot", "measure", "stop"].includes(argv[0]);
if (needsSlot && process.env.MENTAT_REAL_NO_GUARD !== "1") {
  slot = await takeSlot();
  process.on("exit", () => { if (slot) fs.rmSync(slot, { force: true }); });
}

// ---------- commands ----------
const cmd = argv[0];
const loadSession = () => { if (!fs.existsSync(SESSION)) { console.error(`no open sandbox (${SESSION}); start one with: node scripts/vscode-real-check.mjs open`); process.exit(2); } return JSON.parse(fs.readFileSync(SESSION, "utf8")); };

if (cmd === "open") {
  if (fs.existsSync(SESSION)) { console.error(`a sandbox is already open (${SESSION}); run: node scripts/vscode-real-check.mjs stop`); process.exit(2); }
  const recipe = argv[1] ? JSON.parse(fs.readFileSync(argv[1], "utf8")) : {};
  const { sb, c } = await startSandbox(themes[0], recipe);
  // Headless VS Code falls back to a 400x270 window once the size override's CDP connection closes (and the
  // sidebar shrinks for good), so a small detached helper holds the override until `stop`. It takes over
  // before this connection closes.
  const ready = path.join(sb.tmp, "hold.ready");
  const hold = spawn(process.execPath, [new URL(import.meta.url).pathname, "_hold", String(sb.port), String(W), String(H), ready, String(sb.scale)], { stdio: "ignore", detached: true });
  hold.unref(); sb.pids.push(hold.pid);
  if (slot) { fs.writeFileSync(slot, String(hold.pid)); slot = ""; }  // the slot stays taken until `stop` ends the helper
  for (let i = 0; i < 100 && !fs.existsSync(ready); i++) await sleep(100);
  c.close();
  fs.writeFileSync(SESSION, JSON.stringify({ ...sb, size: [W, H] }, null, 1));
  log(`OPEN VS Code ${sb.info.vscode}, ${sb.ext}, ${sb.profile}, devicePixelRatio ${sb.info.dpr}, CDP 127.0.0.1:${sb.port}`);
  log(`workspace ${sb.work}`);
  log(`next: eval 'window.__mentat.state()' | shot NAME [--crop SEL --zoom 8] | measure SEL | stop`);
  process.exit(0);
} else if (cmd === "_hold") {
  const c = await connect(Number(argv[1]));
  await c.cdp("Emulation.setDeviceMetricsOverride", { width: Number(argv[2]), height: Number(argv[3]), deviceScaleFactor: Number(argv[5] || 1), mobile: false });
  fs.writeFileSync(argv[4], "1");
  setInterval(() => {}, 1 << 30);
} else if (cmd === "eval" || cmd === "shot" || cmd === "measure") {
  const sb = loadSession();
  const c = await connect(sb.port);
  await c.cdp("Emulation.setDeviceMetricsOverride", { width: sb.size[0], height: sb.size[1], deviceScaleFactor: sb.scale ?? 1, mobile: false });
  try {
    if (cmd === "eval") log(JSON.stringify(await c.inPanel(argv[1]), null, 1));
    else if (cmd === "measure") log(JSON.stringify(await measure(c, argv[1])));
    else {
      const crop = opt("--crop", ""), zoom = Number(opt("--zoom", "0"));
      const r = await shot(c, path.join(outDir, `${argv[1] || "shot"}.png`), crop, 8, zoom);
      log(`saved ${r.files.join(" ")}${r.clip ? ` (crop at ${r.clip.x},${r.clip.y} ${r.clip.width}x${r.clip.height})` : ""}`);
    }
    for (const e of c.errors) log("page error: " + e);
  } catch (e) { console.error("ERROR " + (e.message || e)); process.exitCode = 1; }
  c.close(); process.exit(process.exitCode || 0);
} else if (cmd === "stop") {
  if (!fs.existsSync(SESSION)) { log("nothing open"); process.exit(0); }
  stopSandbox(loadSession()); fs.rmSync(SESSION, { force: true }); log("STOPPED"); process.exit(0);
} else {
  if (!argv.length || argv.some((a) => a.startsWith("--"))) { console.error("usage: vscode-real-check.mjs RECIPE.json... | open | eval JS | shot NAME | measure SEL | stop  (see the header of this file)"); process.exit(2); }
  const results = [];
  for (const file of argv) {
    const recipe = JSON.parse(fs.readFileSync(file, "utf8"));
    recipe.name = recipe.name || path.basename(file, ".json");
    // A recipe "sidebar": 170 always runs at that width (e.g. the phone layout), whatever --sidebar says.
    const ws = recipe.sidebar ? [recipe.sidebar] : sidebars;
    for (const theme of themes) for (const w of ws) {
      sidebar = w;
      const label = ws.length > 1 ? `${theme}, sidebar ${w || "default"}` : theme;
      log(`RUN ${recipe.name} (${label})`);
      const r = await runOne(recipe, theme);
      r.sidebar = w;
      results.push(r);
      log(`${r.ok ? "PASS" : "FAIL"} ${r.recipe} (${label})`);
      for (const f of r.failures) log("   - " + f);
    }
  }
  fs.writeFileSync(path.join(outDir, "report.json"), JSON.stringify(results, null, 1));
  const bad = results.filter((r) => !r.ok).length;
  log(`${results.length - bad}/${results.length} passed. Screenshots and report.json in ${outDir}`);
  process.exit(bad ? 1 : 0);
}
