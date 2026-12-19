// mentat Settings panel: a Dune-styled editor tab for every mentat.* setting.
// Values still live in VS Code configuration (User, or the Workspace when it overrides), so Settings
// Sync, per-project overrides and hand-edited settings.json keep working. Local only: the one external
// process is `ollama list` for model suggestions.
"use strict";
const vscode = require("vscode");
const cp = require("child_process");
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const os = require("os");

// Where models download from, in the order mentat tries them (src/mentat/sources.py). The one store is
// ~/.config/mentat/sources.json ({"off": [...]}), shared with `mentat sources on|off NAME`, so the page and
// the CLI never disagree. At least one source stays on.
const MODEL_SOURCES = [
  { value: "docker", label: "Docker Hub" },
  { value: "ollama", label: "Ollama" },
  { value: "hf", label: "Hugging Face" },
];
// MENTAT_SOURCES_FILE moves it (the real VS Code check keeps it in its sandbox).
const sourcesFile = () => process.env.MENTAT_SOURCES_FILE || path.join(os.homedir(), ".config", "mentat", "sources.json");

function readSources() {
  try {
    const v = JSON.parse(fs.readFileSync(sourcesFile(), "utf8"));
    return v && typeof v === "object" && !Array.isArray(v) ? v : {};
  } catch (_) {
    return {};
  }
}

/** Turn one source on or off; refuses to turn off the last one. Returns the sources now on. */
function setSource(source, on) {
  const cfg = readSources();
  const known = MODEL_SOURCES.map((s) => s.value);
  const off = (Array.isArray(cfg.off) ? cfg.off : []).filter((s) => known.includes(s) && s !== source);
  if (!on) off.push(source);
  if (off.length < known.length) {
    cfg.off = off;
    fs.mkdirSync(path.dirname(sourcesFile()), { recursive: true });
    const tmp = sourcesFile() + ".tmp-" + process.pid;  // write then rename: a reader never sees half a file
    fs.writeFileSync(tmp, JSON.stringify(cfg, null, 2) + "\n");
    fs.renameSync(tmp, sourcesFile());
  }
  return sourcesOn();
}

function sourcesOn() {
  const env = String(process.env.MENTAT_MODEL_SOURCES || "").trim();  // overrides the file, as in sources.py
  if (env) return env.split(",").map((x) => x.trim()).filter((x) => MODEL_SOURCES.some((s) => s.value === x));
  const off = readSources().off;
  return MODEL_SOURCES.map((s) => s.value).filter((s) => !(Array.isArray(off) && off.includes(s)));
}

// Layout of the panel. Types, defaults and enum values come from package.json, so this only adds labels,
// grouping and plain descriptions ("description" here wins over package.json's, "" means none). Every
// mentat.* setting is listed (a test checks), so no raw key ever shows. Settings hold values that persist;
// one-shot chat actions (ghost chat, rollback, stats, worker log) live in the chat panel, and the
// Ollama and build commands sit together under Tools (issue 321).
const SECTIONS = [
  { id: "agent", title: "Agent", rows: [
    { key: "model", label: "Model", control: "text", placeholder: "mentat's default", suggest: "models", fixed: [""], description: "Blank uses mentat's default." },
    { key: "orchestrator", label: "Orchestrator", control: "toggle", description: "A conductor plans and workers do the steps." },
    { key: "workerWorktrees", label: "Worker worktrees", control: "toggle", description: "Each worker edits on its own branch, with a checkpoint per step." },
    { key: "autoEdit", label: "Apply edits without asking", control: "toggle", description: "Skip the diff card." },
    { key: "autoChecks", label: "Check after edits", control: "toggle", description: "Run the tests after an edit and fix what fails." },
    { key: "reviewer", label: "Reviewer", control: "text", placeholder: "auto", suggest: "models", fixed: ["auto", "off"], description: "A second model checks each diff." },
    { key: "attribution", label: "Sign commits", control: "toggle", description: "Add mentat as co-author." },
  ] },
  { id: "permissions", title: "Permissions", rows: [
    { key: "allowCommands", label: "Allowed commands", control: "chips", placeholder: "e.g. docker compose ps", description: "Run without asking." },
    { action: "rules", label: "Approved commands", description: "What you allowed from a card.", button: "Manage", icon: "list" },
    { action: "add_folder", label: "Readable folders", description: "Folders outside the project mentat may read.", button: "Add", icon: "folder" },
    { action: "trust_env", label: ".env values", description: "Values mentat may see unmasked.", button: "Choose", icon: "key" },
    { action: "auto_presets", setting: "autoPresets", label: "Auto presets", description: "Your own Auto modes, picked from the Auto popover.", button: "Edit", icon: "edit" },
  ] },
  { id: "project", title: "Project", rows: [
    { action: "profile", label: "Profile", description: "A specialist role for this project.", button: "Choose", icon: "person" },
    { action: "agent_rules", label: "Agent rules", description: "Rules mentat always follows.", button: "Edit", icon: "edit" },
    { action: "init", label: "Project rules", description: "Write .mentat/rules.md from the code.", button: "Generate", icon: "spark" },
  ] },
  { id: "chat", title: "Chat", rows: [
    { action: "starters", label: "Starters", description: "Chips on the new chat screen.", button: "Edit", icon: "edit" },
    { key: "historyKeep", label: "Keep chats", control: "segmented", description: "" },
  ] },
  { id: "appearance", title: "Appearance", rows: [
    { key: "railStyle", label: "Turn rail", control: "segmented", preview: "rail", description: "" },
  ] },
  { id: "tools", title: "Tools", rows: [
    { action: "start", label: "Ollama", control: "service", description: "" },
    { action: "unload", label: "Unload model", control: "unload", description: "Frees GPU memory; it reloads on the next prompt.", button: "Unload", icon: "eject" },
    { info: "sources", label: "Model sources", description: "Tried left to right." },
    { action: "remove_model", label: "Remove model", description: "Delete a downloaded model to free disk.", button: "Remove", icon: "trash", danger: true },
    { action: "update", label: "Update mentat", description: "", button: "Update", icon: "download" },
    { action: "try_pr", label: "Try a PR", control: "prs", description: "Install a pull request's build to test it.", button: "Pick", icon: "branch" },
    { key: "command", label: "mentat CLI", control: "text", placeholder: "mentat", mono: true, description: "" },
    { info: "version", label: "Version" },
  ] },
];

function schema() {
  const pkg = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "package.json"), "utf8"));
  const props = pkg.contributes.configuration.properties;
  const out = {};
  for (const [full, s] of Object.entries(props)) {
    if (full.startsWith("mentat.")) out[full.slice("mentat.".length)] = s;
  }
  return out;
}

function pkgVersion() {
  return JSON.parse(fs.readFileSync(path.join(__dirname, "..", "package.json"), "utf8")).version;
}

// Actions whose result shows in the chat: bring the chat into view first.
const CHAT_ACTIONS = new Set(["starters"]);

// package.json descriptions are markdown for VS Code's own settings UI: links, code and bold become plain text.
function plainText(md) {
  return String(md || "").replace(/\s*\[[^\]]*\]\([^)]*\)\.?/g, "").replace(/[`*]/g, "").trim();
}

function controlFor(s) {
  if (s.type === "boolean") return "toggle";
  if (s.type === "array") return "chips";
  if (Array.isArray(s.enum)) return "segmented";
  return "text";
}

class SettingsPanel {
  /** Open (or reveal) the panel; focusKey scrolls to and highlights one setting. */
  static show(context, focusKey) {
    if (SettingsPanel.current) {
      SettingsPanel.current.panel.reveal(vscode.ViewColumn.Active);
      if (focusKey) SettingsPanel.current.post({ type: "focus", key: focusKey });
      return SettingsPanel.current;
    }
    SettingsPanel.current = new SettingsPanel(context, focusKey);
    return SettingsPanel.current;
  }

  constructor(context, focusKey) {
    this.dir = __dirname;
    this.focusKey = focusKey;
    this.models = [];
    this.panel = vscode.window.createWebviewPanel("mentat.settings", "mentat Settings", vscode.ViewColumn.Active, {
      enableScripts: true,
      retainContextWhenHidden: true,
      localResourceRoots: [vscode.Uri.file(this.dir), vscode.Uri.file(path.join(this.dir, "..", "media"))],
    });
    const icon = vscode.Uri.file(path.join(this.dir, "..", "media", "icon.svg"));
    this.panel.iconPath = icon;
    this.panel.webview.html = this.html();
    this.subs = [
      this.panel.webview.onDidReceiveMessage((m) => this.onMessage(m)),
      vscode.workspace.onDidChangeConfiguration((e) => { if (e.affectsConfiguration("mentat")) this.postState(); }),
      this.panel.onDidDispose(() => this.dispose()),
      this.panel.onDidChangeViewState((e) => { if (e.webviewPanel.visible) this.postState(); }),  // picks up `mentat sources` changes
    ];
    this.ollama = { known: false, running: false, loaded: [] };
    this.loadModels();
    this.loadOllama();
  }

  /** The chat's mode (ask/edit/auto/shai-hulud): the page takes its accent from it, live. */
  static setMode(mode) {
    SettingsPanel.mode = String(mode || "edit");
    if (SettingsPanel.current) SettingsPanel.current.post({ type: "mode", mode: SettingsPanel.mode });
  }

  /** The running agent's version (from its "ready" event), shown next to the extension's in Advanced. */
  static setAgentVersion(v) {
    SettingsPanel.agentVersion = String(v || "");
    if (SettingsPanel.current) SettingsPanel.current.postState();
  }

  dispose() {
    for (const s of this.subs) s.dispose();
    if (SettingsPanel.current === this) SettingsPanel.current = undefined;
  }

  post(msg) { this.panel.webview.postMessage(msg); }

  html() {
    const w = this.panel.webview;
    const nonce = crypto.randomBytes(16).toString("hex");
    const uri = (f) => w.asWebviewUri(vscode.Uri.file(path.join(this.dir, f))).toString();
    return fs.readFileSync(path.join(this.dir, "settings.html"), "utf8")
      .replace(/\{\{csp\}\}/g, `default-src 'none'; img-src ${w.cspSource} data:; style-src ${w.cspSource}; script-src 'nonce-${nonce}';`)
      .replace(/\{\{nonce\}\}/g, nonce)
      .replace(/\{\{css\}\}/g, uri("settings.css"))
      .replace(/\{\{paletteCss\}\}/g, uri("../media/palette.css"))
      .replace(/\{\{railCss\}\}/g, uri("../media/rail.css"))
      .replace(/\{\{railJs\}\}/g, uri("../media/rail.js"))
      .replace(/\{\{js\}\}/g, uri("settings.js"));
  }

  state() {
    const cfg = vscode.workspace.getConfiguration("mentat");
    const sch = schema();
    const seen = new Set();
    const row = (spec) => {
      if (spec.setting) seen.add(spec.setting);  // an action row that edits a setting elsewhere (settings.json)
      if (spec.action) return { control: "action", ...spec, key: "action:" + spec.action, ollama: this.ollama, model: cfg.get("model") || "" };
      if (spec.info === "version") {
        // One version for the extension and the agent; the running agent can lag until Update.
        const ext = pkgVersion();
        const agent = SettingsPanel.agentVersion || "";
        return { ...spec, control: "version", key: "info:version", value: ext, agentVersion: agent,
          description: agent && agent !== ext ? "Agent differs." : "Agent and extension." };
      }
      if (spec.info === "sources") {
        const locked = Boolean(String(process.env.MENTAT_MODEL_SOURCES || "").trim());
        return { ...spec, control: "sources", key: "info:sources", options: MODEL_SOURCES, value: sourcesOn(), locked,
          description: locked ? "Set by MENTAT_MODEL_SOURCES." : spec.description };
      }
      const s = sch[spec.key];
      if (!s) return null;
      seen.add(spec.key);
      const info = cfg.inspect(spec.key) || {};
      return {
        ...spec,
        control: spec.control || controlFor(s),
        description: "description" in spec ? spec.description : plainText(s.markdownDescription || s.description || ""),
        options: Array.isArray(s.enum) ? s.enum.map((v, i) => ({ value: v, about: (s.enumDescriptions || [])[i] || "" })) : undefined,
        value: cfg.get(spec.key),
        defaultValue: info.defaultValue !== undefined ? info.defaultValue : s.default,
        userSet: info.globalValue !== undefined,
        workspaceSet: info.workspaceValue !== undefined,
      };
    };
    const sections = SECTIONS.map((sec) => ({ id: sec.id, title: sec.title, rows: sec.rows.map(row).filter(Boolean) }));
    // A setting added to package.json but not to SECTIONS still shows (under Agent), never silently missing.
    const rest = Object.keys(sch).filter((k) => !seen.has(k)).map((k) => row({ key: k, label: k }));
    if (rest.length) sections[0].rows.push(...rest);
    return { type: "state", sections, hasWorkspace: Boolean(vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders.length), models: this.models };
  }

  postState() { this.post(this.state()); }

  loadModels() {
    cp.execFile("ollama", ["list"], { encoding: "utf8", timeout: 4000, windowsHide: true }, (err, out) => {
      if (err || !out) return;
      this.models = out.split("\n").slice(1).map((l) => l.trim().split(/\s+/)[0]).filter(Boolean);
      this.post({ type: "models", models: this.models });
    });
  }

  /** Is Ollama up, and which models sit in memory (`ollama ps`, local only): Start or Stop, Unload or nothing. */
  loadOllama() {
    cp.execFile("ollama", ["ps"], { encoding: "utf8", timeout: 4000, windowsHide: true }, (err, out) => {
      const loaded = err || !out ? [] : out.split("\n").slice(1).map((l) => l.trim().split(/\s+/)[0]).filter(Boolean);
      const next = { known: true, running: !err, loaded };
      if (JSON.stringify(next) === JSON.stringify(this.ollama)) return;
      this.ollama = next;
      this.postState();
    });
  }

  async onMessage(m) {
    const cfg = vscode.workspace.getConfiguration("mentat");
    if (m.type === "ready") {
      this.postState();
      this.post({ type: "mode", mode: SettingsPanel.mode });
      if (this.focusKey) this.post({ type: "focus", key: this.focusKey });
    } else if (m.type === "set" && typeof m.key === "string") {
      // Edit where the value currently comes from: the workspace when it overrides, else the user.
      const info = cfg.inspect(m.key) || {};
      const target = info.workspaceValue !== undefined ? vscode.ConfigurationTarget.Workspace : vscode.ConfigurationTarget.Global;
      let value = m.value;
      if (info.defaultValue !== undefined && JSON.stringify(value) === JSON.stringify(info.defaultValue) && target === vscode.ConfigurationTarget.Global) {
        value = undefined; // back to default: drop the line from settings.json
      }
      await this.update(cfg, m.key, value, target);
      this.post({ type: "saved", key: m.key, reload: Boolean(m.reload) });
    } else if (m.type === "reset" && typeof m.key === "string") {
      const target = m.scope === "workspace" ? vscode.ConfigurationTarget.Workspace : vscode.ConfigurationTarget.Global;
      await this.update(cfg, m.key, undefined, target);
      this.post({ type: "saved", key: m.key });
    } else if (m.type === "action" && typeof m.action === "string") {
      if (m.action === "auto_presets") {
        // The same place the Auto popover's edit button opens: one way to edit presets.
        vscode.commands.executeCommand("workbench.action.openSettingsJson", { revealSetting: { key: "mentat.autoPresets", edit: true } });
        return;
      }
      if (CHAT_ACTIONS.has(m.action)) await vscode.commands.executeCommand("mentat.chatView.focus").then(undefined, () => {});
      vscode.commands.executeCommand("mentat.menuAction", m.action);
      if (/^(start|stop|unload)$/.test(m.action)) for (const ms of [1500, 4000, 9000]) setTimeout(() => this.loadOllama(), ms);
    } else if (m.type === "source" && MODEL_SOURCES.some((s) => s.value === m.source) && !process.env.MENTAT_MODEL_SOURCES) {
      try {
        setSource(m.source, Boolean(m.on));
      } catch (err) {
        vscode.window.showErrorMessage(`Could not save model sources: ${err.message}`);
      }
      this.postState();
    } else if (m.type === "pr_list") {
      const res = await vscode.commands.executeCommand("mentat.tryPrList").then((r) => r || { error: "no answer" }, (e) => ({ error: String(e && e.message || e) }));
      this.post({ type: "prs", ...res });
    } else if (m.type === "pr_try" && /^(main|\d+)$/.test(String(m.ref || ""))) {
      const res = await vscode.commands.executeCommand("mentat.tryPrInstall", String(m.ref)).then((r) => r || { error: "no answer" }, (e) => ({ error: String(e && e.message || e) }));
      this.post({ type: "pr_done", ref: String(m.ref), ...res });
    } else if (m.type === "reload_window") {
      vscode.commands.executeCommand("workbench.action.reloadWindow");
    } else if (m.type === "open_json") {
      vscode.commands.executeCommand(m.scope === "workspace" ? "workbench.action.openWorkspaceSettingsFile" : "workbench.action.openSettingsJson");
    }
  }

  async update(cfg, key, value, target) {
    try {
      await cfg.update(key, value, target);
    } catch (err) {
      vscode.window.showErrorMessage(`Could not save mentat.${key}: ${err.message}`);
    }
    this.postState();
  }
}

SettingsPanel.mode = "edit";
SettingsPanel.agentVersion = "";

module.exports = { SettingsPanel, SECTIONS, MODEL_SOURCES, setSource, sourcesOn };
