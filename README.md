# mentat

One command to set up local AI coding: [Ollama](https://ollama.com) runs an open model on your GPU,
and Mentat's own local-only VS Code extension (plus `mentat` in the terminal) uses it as a coding
agent. After the model download, nothing leaves your machine.

Works on Linux, inside WSL, and on Windows (where it sets up WSL for you). macOS isn't supported yet.

## Install and run

You need [uv](https://docs.astral.sh/uv/) and git (uv fetches mentat from GitHub with it; without git it fails
with "git executable not found"). Install git first: `sudo apt install git` on Ubuntu/WSL,
`winget install --id Git.Git -e --source winget` on Windows (without `--source winget`, winget may fail with
"failed to search msstore"; if winget doesn't work at all, download git from https://git-scm.com/download/win).

**Linux / WSL**

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
uvx --from git+https://github.com/mentat-hq/mentat mentat setup
```

**Windows (PowerShell)**

```powershell
irm https://raw.githubusercontent.com/mentat-hq/mentat/main/install.ps1 | iex
```

This installs git and uv if they are missing, then runs `mentat setup`.

On Windows this installs WSL with Ubuntu, VS Code and its WSL extension, then runs the Linux setup
inside WSL. The first run may stop after installing Ubuntu: open Ubuntu once to create your Linux
user, then run the same command again.

Setup also installs the `mentat` command (with `uv tool install`), so afterwards `mentat doctor`,
`mentat demo` and the rest work in a new terminal. To install or update it yourself:
`uv tool install --force git+https://github.com/mentat-hq/mentat`.

> **Always install from this repo's URL.** The name `mentat` on PyPI belongs to a different,
> unrelated AI coding assistant, so a bare `uvx mentat` or `pip install mentat` installs that one,
> not this tool.

## What setup does

1. Installs Ollama (asks for sudo) and sets it to listen on localhost only, with a 32k context window.
2. Picks the best Vision-capable model that fits your GPU (`gemma4:12b` on 12–20 GB GPUs) and downloads it.
3. Installs VS Code if needed (Linux), checks it's new enough, and installs Mentat's bundled local-only
   VS Code extension from disk (zero network calls).
4. Privacy and safety defaults: VS Code telemetry, experiments, update checks, and extension auto-updates
   off, optional Copilot disable (`[Y/n]`, or `--keep-copilot`), and `mentat` starts in safe **Edit** mode
   (asks before editing files or running non-test commands).
5. Loads the model once and reports speed and how much of it fits on the GPU.

Setup also writes a small demo project with bugs to `~/mentat-demo`.

## Try it

```bash
mentat demo
```

(or `uvx --from git+https://github.com/mentat-hq/mentat mentat demo` if you ran setup with uvx)

This opens the demo in VS Code. Click **Trust** if it says Restricted Mode, click the **mentat** icon
(or right-click it → **Move to Secondary Side Bar** to dock it on the right), and follow `TRY.md`:
ask `mentat` to run the tests and fix the bugs. `mentat demo --reset` puts the files back to the start.

## VS Code Extension Highlights

- **100% local-only** — Zero runtime dependencies, zero telemetry, zero outbound network calls.
- **Vision-first** — Paste screenshots directly (`Ctrl+V`) or attach images; powered by `gemma4:12b` (30/30 on our coding benchmark, 72.5 tok/s) and `qwen3.5:9b` (29/30).
- **Three clear modes (`Shift+Tab`, remembered per workspace):**
  - **Ask** — Read-only analysis, code review, and planning.
  - **Edit** — Safe default: asks before editing files or running commands.
  - **Auto** — Auto-applies workspace file edits & safe test/lint commands; still asks before arbitrary shell commands.
- **Safety & workflow** — Side-by-side diff previews, 1-click **Undo**, per-turn **Rollback**, **Chat History**, **Prompt queuing**, **Git diff** context attach, `.mentat/rules.md` / `AGENTS.md` auto-load, and local stdio **MCP** discovery.
- **Stats for Nerds** — Circular context ring gauge, live `tok/s` sparkline, GPU/VRAM status, and all-time local history.
- **1-click updates** — Type `/update` (or **mentat menu → Update mentat**) to update and auto-reload VS Code.

## Stopping the model server

Ollama runs as a background service and starts with the computer. When idle it uses little memory,
and it unloads the model from the GPU after 5 minutes without requests.

```bash
ollama stop gemma4:12b             # free the GPU now (or click Unload GPU in the model popover)
sudo systemctl stop ollama         # stop the server until next boot
sudo systemctl disable ollama      # don't start it at boot (enable to undo)
```

On WSL, `wsl --shutdown` from Windows stops everything.

## Model tiers

| Tier | Model | Download | GPU memory | Benchmark (30 runs) |
|---|---|---|---|---|
| small | `qwen3.5:9b` (Vision) | 6.6 GB | 8–12 GB (or `qwen3.5:4b` on 6 GB) | 29/30 (96.7%, 42 tok/s) |
| medium | `gemma4:12b` (Vision) | 9.6 GB | 12–20 GB *(default)* | 30/30 (100%, 72.5 tok/s) |
| large | `qwen3-coder:30b` | 19 GB | 22 GB+ | — |

`auto` (the default) picks the largest tier that fits your GPU. `mentat models` shows what fits your machine and what's downloaded. You can also download, switch, or remove models directly from the **Model · Local** popover in VS Code.

## Commands

```
mentat [--dir PATH] [--model NAME] [--plan] [--sysops] [--auto-edit] [--once] [TASK]   chat in this folder
mentat setup [--tier auto|small|medium|large] [--vision] [--model NAME] [--models-from SOURCE] [--dry-run] [--yes]
                 [--update-vscode] [--skip-vscode]
mentat update [--ext-only] update CLI + reinstall bundled VS Code extension
mentat models              tiers, what fits, what's downloaded
mentat demo [--reset]      open a small project with bugs to try the agent on
mentat use MODEL           download any Ollama model and switch mentat to it
mentat doctor [--speed]    check everything
mentat offline on|off|status   block the Ollama service from the internet
mentat uninstall [--models]
```

## Rules, attribution & workflow

- **Built-in rules (`~/.config/mentat/rules.md`):** `mentat` ships with built-in engineering rules (`DEFAULT_RULES`: git hygiene, never ignore warnings, test before claiming done, stay in scope). Edit or reset them anytime from **mentat menu → Rules...**; saving reloads them automatically. Project-level `.mentat/rules.md` and `AGENTS.md` are also loaded automatically.
- **Attribution (`mentat.attribution`):** On by default (`--no-attribution` to disable). Commits made by `mentat` include a `Co-Authored-By: mentat (<model>) <mentat@local>` trailer, and PR descriptions end with `Generated with mentat · <model> · offline`.
- **PR-only `main`:** `main` is protected — all changes go through a branch (`<agent>/<topic>`) and a pull request with green CI (`pytest`, `node --check`, `webcheck.mjs`, `uicheck`).

## Other models

Any model from [ollama.com/library](https://ollama.com/library) works:
`mentat use qwen3:4b`. Hugging Face GGUF repos too: `mentat use hf.co/<user>/<repo>:Q4_K_M`.
For a local `.gguf` file, create a `Modelfile` containing `FROM ./my-model.gguf`, run
`ollama create my-model -f Modelfile`, then `mentat use my-model`.

## Where models download from

mentat gets every model from the first of these sources that works:

1. **Docker Hub** (Docker's official `ai/` models): the same weights as on ollama.com, pinned by digest and
   checked against Docker Hub's checksum, installed into Ollama with Ollama's own settings for that model.
2. **Ollama library** (ollama.com), if Docker Hub fails or is blocked.
3. **Hugging Face** GGUF, if both are blocked, with the same Ollama settings applied.

Each model installs under its usual name whatever the source, and must call a tool correctly before setup
counts it. Fallbacks are printed as warnings.

- `mentat sources` shows the order. `mentat sources off hf` turns one off, `mentat sources on hf` back on.
- `--models-from docker|ollama|hf` uses only that source for one run.
- `scripts/model_sources.py` prints which models are available where (run weekly in CI).

## Network

Model downloads come from `registry.ollama.ai`, which redirects to `*.r2.cloudflarestorage.com`.
Both must be reachable over HTTPS. Quick check:

```bash
curl -s https://registry.ollama.ai/v2/library/qwen3/manifests/0.6b | head -c 120
```

It should print JSON starting with `{"schemaVersion":2`.

## Status

Tested end-to-end on Linux (Ubuntu, RTX 4060 Ti 16 GB) and Windows 11 + WSL2 (RTX A4000 16 GB).
105 automated tests (`uv run --group dev pytest -q`).

## Offline / air-gapped install

Build a self-contained ~96 KB bundle (`dist/mentat-offline.tar.gz`) containing the zero-dependency wheel,
`mentat-agent.vsix`, `install.sh` (Linux/WSL), and `install.ps1` (Windows):

```bash
python3 scripts/build_offline_bundle.py
```

Copy `dist/mentat-offline.tar.gz` to the offline machine, unpack, and run `./install.sh` (or `.\install.ps1` on Windows).

## Development

```bash
uv run --group dev pytest -q
```
