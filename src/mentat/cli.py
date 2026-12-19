"""mentat command line."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

from . import __version__, agent, banner, demo, devchannel, gpuqueue, offline, ollama, reviewer, sources, vscode, windows
from .models import ORDER, TIERS, VISION, Tier, get_tier, pick_tier
from .system import Machine, Runner, detect


def ok(msg: str) -> None:
    print(f"  [ok]   {msg}")


def bad(msg: str) -> None:
    print(f"  [fail] {msg}")


def warn(msg: str) -> None:
    print(f"  [warn] {msg}")


def describe(m: Machine) -> str:
    gpu = f"{m.gpu_name} ({m.vram_gb:g} GB)" if m.gpu_name else "no NVIDIA GPU found"
    ram = f"{m.ram_gb:g} GB RAM" if m.ram_gb else "RAM unknown"
    return f"{m.os}, {gpu}, {ram}"


def confirm(question: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        print("  Not a terminal: pass --yes to go ahead without asking.")
        return False
    return input(f"{question} [Y/n] ").strip().lower() in ("", "y", "yes")


def make_ask(args: argparse.Namespace):
    """Yes/no for optional changes like updating VS Code: --update-vscode says yes; otherwise ask
    in a terminal, and say no when nobody can answer. --yes does not cover it."""
    def ask(question: str) -> bool:
        if getattr(args, "update_vscode", False):
            return True
        if not sys.stdin.isatty():
            print("         (not a terminal; pass --update-vscode to allow this)")
            return False
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    return ask


def should_disable_copilot(args: argparse.Namespace) -> bool:
    if getattr(args, "keep_copilot", False):
        return False
    if getattr(args, "yes", False) or not sys.stdin.isatty():
        return True
    ans = input("  Disable VS Code Copilot / built-in AI features? [Y/n] ").strip().lower()
    return ans in ("", "y", "yes")


# ---------- models ----------

def cmd_models(args: argparse.Namespace) -> int:
    if getattr(args, "action", None) == "ensure":
        emit = (lambda obj: print(json.dumps(obj), flush=True)) if args.json else None
        return ensure_defaults(Runner(dry_run=args.dry_run), check_only=args.check, emit=emit,
                               model=args.model, reviewer_setting=args.reviewer)
    m = detect()
    fit = pick_tier(m.vram_gb)
    print(f"This machine: {describe(m)}\n")
    for name in ORDER:
        t = TIERS[name]
        mark = "  <- fits this machine" if t.name == fit.name else ""
        print(f"  {t.name:<7} {t.model:<17} {t.download_gb:>4g} GB download, needs {t.min_vram_gb:g} GB+ VRAM, "
              f"{t.context // 1024}k context{mark}")
        print(f"          {t.summary}")
        vm, vgb = VISION[name]
        print(f"          with --vision: {vm} ({vgb:g} GB), also reads images")
    print("\nPick one with: mentat setup --tier small|medium|large [--vision]  (default: auto)")
    have = ollama.local_models()
    if have:
        print("\nDownloaded:")
        for name in have:
            print(f"  {name}")
    return 0


# ---------- use ----------

def cmd_use(args: argparse.Namespace) -> int:
    """Download a model if needed and make it the mentat extension's model, keeping everything else."""
    r = Runner(dry_run=args.dry_run)
    if not r.dry_run and not ollama.running():
        bad("Ollama isn't running (try: sudo systemctl restart ollama)")
        return 1
    model = args.model
    if r.dry_run or not ollama.has_model(model):
        if not r.dry_run and offline.is_on():
            bad("offline mode is on; run 'mentat offline off' to download, then turn it back on")
            return 1
        print(f"Downloading {model}")
        model = download_model(r, model, "hf" if args.from_hf else args.source_models)
        if model is None:
            return 1
    args.model = model
    settings = vscode.user_settings_path(detect().os)
    if settings:
        vscode.merge_json_file(settings, {"mentat.model": args.model}, r)
        ok(f"mentat now uses {args.model}. If VS Code is open: Ctrl+Shift+P > Developer: Reload Window.")
    return 0


# ---------- downloading ----------

def download_model(r: Runner, model: str, source: str = "auto") -> str | None:
    """Get `model` from the first enabled source that works: Docker Hub, then the Ollama library, then Hugging
    Face (sources.py; `mentat sources` turns one off). It installs under its own name whatever the source and
    must pass a tool-call check. Returns the installed name."""
    if not r.dry_run and ollama.has_model(model):
        ok(f"already downloaded: {model}")
        return model
    got = sources.install(r, model, None if source == "auto" else source, say=print)
    if got is None:
        bad(f"could not download {model} from {source if source != 'auto' else ', '.join(sources.enabled())}. "
            "If this network blocks them, ask IT to allow Docker Hub, ollama.com or Hugging Face, "
            "or turn a source back on with 'mentat sources on NAME'.")
        return None
    ok(f"{model} from {got.source}")
    return model


def _panel_settings(os_name: str) -> tuple[str, str]:
    """mentat.model and mentat.reviewer from VS Code's user settings ("" / "auto" when unset or unreadable)."""
    path = vscode.user_settings_path(os_name)
    try:
        data = json.loads(vscode.strip_jsonc(path.read_text(encoding="utf-8")) or "{}") if path and path.is_file() else {}
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    return str(data.get("mentat.model") or "").strip(), str(data.get("mentat.reviewer") or "auto").strip()


def mentat_defaults(m: Machine | None = None) -> set[str]:
    """mentat's own defaults for this machine: its tier's model, that tier's vision model and the reviewer
    pick. Only these install without asking (#437). Anything else (another tier's 30B model, a name typed
    into Settings, a typo) asks first: a Download button in VS Code, `mentat use NAME` in a terminal."""
    m = m or detect()
    tier = pick_tier(m.vram_gb)
    return {tier.model, VISION[tier.name][0], reviewer.PREFERRED[0]}


def models_in_use(m: Machine | None = None, model: str | None = None, reviewer_setting: str | None = None) -> list[str]:
    """The models this machine runs: the panel's model (else the tier's) and the reviewer (auto = the one setup
    installs: 12 GB+, another family; off = none). `model` / `reviewer_setting` come from the extension
    (profiles, workspace, Remote-WSL); None reads VS Code's user settings, so `mentat update` in a terminal
    follows the panel too."""
    m = m or detect()
    if model is None or reviewer_setting is None:
        set_model, set_rev = _panel_settings(m.os)
        model = set_model if model is None else model
        reviewer_setting = set_rev if reviewer_setting is None else reviewer_setting
    worker = model.strip() or pick_tier(m.vram_gb).model
    out = [worker]
    rs = (reviewer_setting or "auto").strip()
    if rs.lower() in ("off", "none", "false", "no", ""):
        return out
    rev = rs if rs.lower() != "auto" else reviewer.PREFERRED[0]
    if rs.lower() == "auto" and ((m.vram_gb or 0) < 12 or reviewer.family(rev) == reviewer.family(worker)):
        return out
    if rev not in out:
        out.append(rev)
    return out


def default_models(m: Machine | None = None, model: str | None = None, reviewer_setting: str | None = None) -> list[str]:
    """The models in use that install without asking: the ones that are mentat's own defaults here."""
    m = m or detect()
    own = mentat_defaults(m)
    return [x for x in models_in_use(m, model, reviewer_setting) if x in own]


def _missing(defaults: list[str]) -> list[str]:
    have = set(ollama.local_models())
    return [x for x in defaults if x not in have and f"{x}:latest" not in have]


def ensure_defaults(r: Runner, check_only: bool = False, emit=None, model: str | None = None,
                    reviewer_setting: str | None = None) -> int:
    """Install any missing default model, without asking. A local check comes first, so nothing touches the
    network when every default is there. One install at a time across windows (lock, then check again)."""
    def say(obj: dict) -> None:
        if emit:
            emit(obj)
    if os.environ.get("MENTAT_MODEL_ENSURE", "").lower() == "off" or offline.is_on():
        say({"missing": [], "skipped": True})  # sandboxes, tests, or Ollama kept off the internet
        return 0
    if not r.dry_run and not ollama.running():
        bad("Ollama isn't running (try: sudo systemctl restart ollama)")
        return 1
    m = detect()
    in_use = models_in_use(m, model, reviewer_setting)
    defaults = [x for x in in_use if x in mentat_defaults(m)]
    missing = _missing(defaults)
    ask = _missing([x for x in in_use if x not in defaults])  # not a default: never downloaded without a yes
    say({"missing": missing, "ask": ask})
    if ask and not emit:
        for x in ask:
            warn(f"{x} is set in mentat's settings but isn't downloaded. It's not a default, so it won't download "
                 f"by itself: run `mentat use {x}` to download it.")
    if not missing:
        if not emit and not ask:
            ok("default models are downloaded")
        return 0
    if check_only:
        if not emit:
            print("missing: " + ", ".join(missing))
        return 0
    lock_path = Path.home() / ".cache" / "mentat" / "models.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as lock:
        try:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)  # another window or `mentat update` may be installing the same model
        except ImportError:  # native Windows: the CLI runs in WSL there
            pass
        failed = []
        todo = _missing(defaults)
        for i, x in enumerate(todo, 1):
            print(f"Default model {i} of {len(todo)}: {x}", flush=True)
            if download_model(r, x) is None:
                failed.append(x)
    return 1 if failed else 0


def cmd_sources(args: argparse.Namespace) -> int:
    try:
        if args.action in ("on", "off"):
            if not args.source:
                bad("name a source: docker, ollama or hf")
                return 1
            sources.set_enabled(args.source, args.action == "on")
    except ValueError as e:
        bad(str(e))
        return 1
    print(sources.describe())
    return 0


# ---------- setup ----------

def setup_linux(r: Runner, tier: Tier, m: Machine, args: argparse.Namespace) -> int:
    steps = 4 if args.skip_vscode else 5
    print(f"\n[1/{steps}] Ollama")
    if m.os == "wsl" and not ollama.has_systemd():
        bad("systemd is off in WSL. Add '[boot]\\nsystemd=true' to /etc/wsl.conf, run 'wsl --shutdown' "
            "in Windows, then run setup again.")
        return 1
    if ollama.installed():
        ok("already installed")
    else:
        ollama.install(r)

    print(f"\n[2/{steps}] Ollama settings: {tier.context // 1024}k context, localhost only")
    ollama.configure(r, tier)

    print(f"\n[3/{steps}] Model {tier.model}")
    model = download_model(r, tier.model, "hf" if args.from_hf else args.source_models)
    if model is None:
        return 1
    tier = replace(tier, model=model)
    # The reviewer model (the person's pick, see reviewer.PREFERRED): small enough to stay loaded beside the
    # worker on 12 GB or more. Another reviewer (--reviewer NAME) is downloaded when someone switches to it.
    rev = reviewer.PREFERRED[0]
    if m.vram_gb >= 12 and reviewer.family(rev) != reviewer.family(tier.model):
        print(f"  Reviewer model {rev}")
        if not r.dry_run and ollama.has_model(rev):
            ok(f"already downloaded: {rev}")
        elif download_model(r, rev, args.source_models) is None:
            warn(f"could not download {rev}; mentat works without it (no reviewer)")
    if (not r.dry_run and m.vram_gb >= 12 and tier.model != "qwen3.5:9b"
            and "qwen3.5:9b" not in ollama.local_models() and sys.stdin.isatty()):
        ans = input("  Also download lightweight Vision companion qwen3.5:9b (~6.6 GB, 29/30)? [y/N] ").strip().lower()
        if ans in ("y", "yes"):
            download_model(r, "qwen3.5:9b", args.source_models)

    if not args.skip_vscode:
        print(f"\n[4/{steps}] VS Code and Mentat extension")
        code = vscode.find_code(m.os)
        if not code and m.os == "linux":
            vscode.install_linux(r)
            code = vscode.find_code(m.os) or ("code" if r.dry_run else None)
        elif code and not args.from_windows:  # the Windows side already checked
            vscode.check_version(r, code, m.os, make_ask(args))
        if code:
            vsix = vscode.bundled_vsix()
            if vsix.is_file():
                vscode.install_extension(r, code, str(vsix))
                ok("Mentat local-only VS Code extension installed from disk")
            settings = vscode.user_settings_path(m.os)
            if settings and not args.from_windows:  # the Windows side already wrote them
                merged = dict(vscode.PRIVACY_SETTINGS)
                if should_disable_copilot(args):
                    merged.update(vscode.COPILOT_DISABLE_SETTINGS)
                vscode.merge_json_file(settings, merged, r)
        else:
            warn("VS Code not found. On WSL, install VS Code on Windows (or run setup from Windows), then "
                 "run setup again.")

    print(f"\n[{steps}/{steps}] Check")
    if r.dry_run:
        return 0
    res = ollama.warm_check(tier.model)
    ok(f"{tier.model} answered at {res['tokens_per_sec']} tokens/sec, {res['gpu_percent']}% on GPU")
    if res["gpu_percent"] < 100 and m.vram_gb:
        warn("part of the model runs on the CPU (slower). A smaller tier would fit fully: mentat models")
    if not args.skip_vscode and demo.create():
        ok(f"demo project written to {demo.DEFAULT_PATH}")
    install_self(r)
    me = demo.self_cmd()
    print("\nDone. Try it:")
    print(f"  {me} demo")
    print("  That opens a small project with bugs in VS Code. Then:")
    print("  1. If VS Code says Restricted Mode, click Trust (extensions stay off")
    print("     in folders you haven't trusted).")
    print("  2. Click the Mentat icon in the left bar and follow TRY.md.")
    print("  If VS Code was already open: Ctrl+Shift+P > Developer: Reload Window first.")
    print(f"Check everything any time: {me} doctor --speed")
    return 0


def install_self(r: Runner) -> None:
    """Run with uvx, the `mentat` command disappears afterwards; install it so `mentat doctor`,
    `mentat demo` and the rest work in any new terminal."""
    import shutil
    if shutil.which("mentat") or not shutil.which("uv"):
        return
    r.run(["uv", "tool", "install", "--force", "--quiet", "--link-mode=copy", demo.SOURCE], check=False)
    r.run(["uv", "tool", "update-shell"], check=False)  # puts ~/.local/bin on PATH if it isn't
    if shutil.which("mentat") is None:
        print("  The 'mentat' command is installed; open a new terminal to use it.")


def cmd_demo(args: argparse.Namespace) -> int:
    path = demo.DEFAULT_PATH
    if demo.create(path, reset=args.reset):
        ok(f"{'reset' if args.reset else 'created'} {path}")
    else:
        ok(f"using {path} (start over with --reset)")
    print(f"  Open it, click Trust, click the Mentat icon, and follow {path / 'TRY.md'}")
    if args.no_open:
        return 0
    code = vscode.find_code(detect().os)
    if not code:
        warn(f"VS Code not found; open {path} in VS Code yourself")
        return 0
    subprocess.Popen(vscode.code_cmd(code, str(path), str(path / "TRY.md")),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    r = Runner(dry_run=args.dry_run)
    m = detect()
    try:
        tier = get_tier(args.tier, m.vram_gb, vision=args.vision)
    except ValueError as e:
        bad(str(e))
        return 2
    if args.model:  # any Ollama model, keeping the tier's context size
        tier = Tier(tier.name, args.model, 0, 0, tier.context, "custom model")
    if m.os == "macos":
        bad("macOS isn't supported yet. Install Ollama from ollama.com")
        return 1

    print(f"mentat {__version__}")
    print(f"Machine: {describe(m)}")
    size = f"{tier.download_gb:g} GB download, " if tier.download_gb else ""
    print(f"Tier:    {tier.name} -> {tier.model} ({size}{tier.context // 1024}k context)")
    if m.vram_gb is None:
        warn("no NVIDIA GPU found: the model will run on the CPU and be slow.")
    elif tier.min_vram_gb and m.vram_gb < tier.min_vram_gb:
        warn(f"{tier.name} wants {tier.min_vram_gb:g} GB of GPU memory; you have {m.vram_gb:g} GB. "
             "It will run partly on the CPU (slower).")
    if m.os == "windows":
        print("Plan:    WSL + Ubuntu, VS Code + WSL extension, then Ollama, the model inside WSL")
    else:
        print("Plan:    Ollama (needs sudo), the model, VS Code, privacy settings")
    if not args.from_windows and not confirm("\nContinue?", args.yes or args.dry_run):
        return 1

    try:
        if m.os == "windows":
            forward = ["--tier", tier.name, "--yes"] + (["--model", args.model] if args.model else [])
            forward += (["--skip-vscode"] if args.skip_vscode else []) + (["--vision"] if args.vision else [])
            forward += (["--models-from", args.source_models] if args.source_models != "auto" else [])
            forward += (["--from-hf"] if args.from_hf else [])
            return windows.setup(r, args.source, forward, make_ask(args))
        return setup_linux(r, tier, m, args)
    except Exception as e:  # show a plain message instead of a traceback
        bad(f"{type(e).__name__}: {e}")
        return 1


def wait_for_vscode_closed(r: Runner, os_name: str, args: argparse.Namespace) -> bool:
    """Wait until VS Code is closed, so settings written now are not overwritten by an open window."""
    if r.dry_run or not vscode.vscode_running(os_name):
        return True
    interactive = sys.stdin.isatty() and not getattr(args, "yes", False)
    for _ in range(5 if interactive else 0):
        input("  VS Code is open. Close every VS Code window, then press Enter: ")
        if not vscode.vscode_running(os_name):
            return True
    warn("VS Code is still open: it may overwrite these settings. Close it, then run the command again.")
    return False


# ---------- doctor ----------

def _doctor_mcp(root: Path) -> None:
    """List the MCP servers mentat would see for this folder, without starting any."""
    from . import mcp
    entries = mcp.scan(root)
    approvals = mcp._Approvals(None)
    print(f"\nMCP servers for {root}:")
    if not entries:
        print("  [info] none configured (mentat reads mentat, Kiro, KiroCrew, Claude Code and Antigravity configs)")
        return
    for e in entries:
        line = f"{e['name']} [{e['source']}]"
        if e["state"] == "ready":
            cmd = " ".join([e["command"], *e["args"]])[:90]
            approved = approvals.has(mcp.server_key(e["name"], e["command"], e["args"]))
            line += f": {cmd}" + ("" if approved else " (will ask before first start)")
            if e["online_risk"]:
                warn(line + " — may download packages or go online")
            else:
                ok(line)
        else:
            print(f"  [info] {line}: {e['state']}" + (f" ({e['error']})" if e["error"] else ""))


def cmd_doctor(args: argparse.Namespace) -> int:
    m = detect()
    problems = 0
    print(f"Machine: {describe(m)}\n")
    if m.os == "windows":
        dist = windows.distros()
        (ok if windows.DISTRO in dist else bad)(f"WSL distro {windows.DISTRO}: {'found' if windows.DISTRO in dist else 'missing'}")
        code = vscode.find_code()
        (ok if code else bad)(f"VS Code: {code or 'missing'}")
        if code:
            has = vscode.REMOTE_WSL in vscode.extensions(code)
            (ok if has else bad)("WSL extension " + ("installed" if has else "missing"))
        if windows.DISTRO in dist:
            (ok if windows.wsl_online() else bad)("WSL internet access (github.com, model registry)")
        print(f"\nRun inside WSL for the rest:  wsl -d {windows.DISTRO} -- ~/.local/bin/uvx mentat doctor")
        return 0

    if ollama.installed():
        ok("Ollama installed")
    else:
        bad("Ollama not installed (run: mentat setup)")
        return 1
    if ollama.running():
        ok("Ollama running on 127.0.0.1:11434")
    else:
        bad("Ollama not answering (try: sudo systemctl restart ollama)")
        problems += 1
    dropin = ollama.read_dropin()
    if dropin and "OLLAMA_CONTEXT_LENGTH" in dropin:
        ctx = dropin.split("OLLAMA_CONTEXT_LENGTH=")[1].split('"')[0]
        ok(f"context window set to {ctx}")
    else:
        warn("mentat's Ollama settings not found (context may be too small)")

    models = ollama.local_models()
    model = models[0] if models else None
    if model and model in models:
        ok(f"Ollama model {model} ready ({len(models)} installed)")
        if args.speed:
            res = ollama.warm_check(model)
            (ok if res["gpu_percent"] == 100 else warn)(
                f"{res['tokens_per_sec']} tokens/sec, {res['gpu_percent']}% on GPU")
            good, detail = ollama.tool_check(model)
            (ok if good else bad)(f"tool calling: {detail}")
            problems += 0 if good else 1
    elif model:
        bad(f"{model} not downloaded (run: ollama pull {model})")
        problems += 1
    else:
        bad("no Ollama models downloaded (run: mentat setup)")
        problems += 1

    code = vscode.find_code(m.os)
    if code:
        exts = vscode.extensions(code)
        has_mentat = vscode.MENTAT_EXT in exts
        if not has_mentat and args.fix and vscode.bundled_vsix().is_file():
            vscode.install_extension(Runner(), code, str(vscode.bundled_vsix()))
            has_mentat = vscode.MENTAT_EXT in vscode.extensions(code)
        (ok if has_mentat else bad)(
            "mentat VS Code extension " + ("installed" if has_mentat else "missing (run: mentat update --ext-only)")
        )
        problems += 0 if has_mentat else 1
    else:
        warn("VS Code command 'code' not found")

    print(f"  [info] offline mode: {'on' if offline.is_on() else 'off'}")
    _doctor_mcp(Path.cwd())
    print("\nAll good." if problems == 0 else f"\n{problems} problem(s) found.")
    return 0 if problems == 0 else 1


# ---------- update ----------

def _installed_commit() -> str | None:
    try:
        import importlib.metadata
        raw = importlib.metadata.distribution("mentat").read_text("direct_url.json")
        if raw:
            info = json.loads(raw)
            return (info.get("vcs_info") or {}).get("commit_id")
    except Exception:
        pass
    return None


def _remote_commit() -> str | None:
    try:
        out = subprocess.run(
            ["git", "ls-remote", "https://github.com/mentat-hq/mentat.git", "HEAD"],
            capture_output=True, text=True, timeout=8,
        ).stdout.strip()
        return out.split()[0] if out else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def cmd_update(args: argparse.Namespace) -> int:
    """Update the mentat CLI from GitHub and reinstall the bundled VS Code extension."""
    import shutil
    r = Runner(dry_run=args.dry_run)
    if Path(sys.prefix).resolve().is_relative_to(devchannel.dev_dir().resolve()):
        # This is the dev channel's CLI: Update means "back to main" there, never touching prod.
        print("  dev channel: installing latest main into the 'mentat dev' profile")
        if r.dry_run:
            return 0
        st = devchannel.install("main", os_name=detect().os)
        ok(f"dev profile now runs main ({st['sha'][:7]}). Reload the window.")
        return 0
    if not args.ext_only:
        if not r.dry_run:
            cur, latest = _installed_commit(), _remote_commit()
            if cur and latest and cur == latest:
                ok("mentat is already up to date.")
                if ollama.running():
                    ensure_defaults(r)
                return 0
        if not shutil.which("uv"):
            bad("uv not found; install uv first")
            return 1
        r.run(["uv", "tool", "install", "--force", "--no-cache", "--link-mode=copy", demo.SOURCE])
        # Re-exec the newly installed mentat binary so it installs the newly bundled .vsix
        if not r.dry_run:
            mentat_bin = shutil.which("mentat") or "mentat"
            return subprocess.run([mentat_bin, "update", "--ext-only"]).returncode
    os_name = detect().os
    code = vscode.find_code(os_name)
    vsix = vscode.bundled_vsix()
    if not vsix.is_file():
        bad(f"bundled extension not found at {vsix}")
        return 1
    if not code:
        warn("VS Code not found; updated CLI only")
        if not r.dry_run and ollama.running():
            ensure_defaults(r)  # terminal-only machines get the default models too
        return 0
    vscode.install_extension(r, code, str(vsix))
    settings = vscode.user_settings_path(os_name)
    if settings:
        vscode.merge_json_file(settings, vscode.PRIVACY_SETTINGS, r)
    ok("Mentat updated (CLI + VS Code extension). Reload VS Code: Ctrl+Shift+P > Developer: Reload Window.")
    if not r.dry_run and ollama.running():
        ensure_defaults(r)  # a release can change the defaults; a failure here doesn't fail the update
    return 0


# ---------- try (dev channel) ----------

def cmd_try(args: argparse.Namespace) -> int:
    """Try an open PR, or main, in the "mentat dev" VS Code profile. Prod stays as it is."""
    emit = (lambda obj: print(json.dumps(obj), flush=True)) if args.json else None
    try:
        if args.list:
            prs = devchannel.list_prs()
            if not args.all:
                prs = [p for p in prs if p["ci"] == "pass"]
            if emit:
                emit({"prs": prs, "current": devchannel.load_state()})
            else:
                for p in prs:
                    print(f"#{p['number']:<5} {p['ci']:<8} {p['title']}")
                if not prs:
                    print("No open PRs with green CI.")
            return 0
        if args.status or not args.ref:
            st = devchannel.load_state()
            if emit:
                emit({"current": st})
            else:
                print(f"dev: {st.get('label')} {st.get('sha', '')[:7]} {st.get('title', '')}" if st else "dev: not installed")
            return 0
        log = (lambda m: None) if emit else (lambda m: print(f"  {m}"))
        st = devchannel.install(args.ref, open_dir=args.open, os_name=detect().os, log=log)
    except Exception as e:  # noqa: BLE001 - reported to the panel as one line
        detail = getattr(e, "stderr", None) or str(e)
        if emit:
            emit({"error": str(detail).strip()[-400:]})
        else:
            bad(str(detail).strip()[-400:])
        return 1
    if emit:
        emit({"current": st})
    else:
        ok(f"dev profile now runs {st['label']} ({st['sha'][:7]}). Open it: code --profile \"{devchannel.PROFILE}\"")
    return 0


# ---------- agent ----------

def _dropin_context() -> int:
    dropin = ollama.read_dropin() or ""
    if "OLLAMA_CONTEXT_LENGTH=" in dropin:
        try:
            return int(dropin.split("OLLAMA_CONTEXT_LENGTH=")[1].split('"')[0])
        except ValueError:
            pass
    return 32768


def cmd_agent(args: argparse.Namespace) -> int:
    if getattr(args, "working_memory", False):
        os.environ["MENTAT_WORKING_MEMORY"] = "1"  # env, so workers the orchestrator spawns get it too
    if getattr(args, "code_map", False):
        os.environ["MENTAT_CODE_MAP"] = "1"
    if getattr(args, "temperature", None) is not None:  # env, so workers and the reviewer get it too
        os.environ["MENTAT_TEMPERATURE"] = str(args.temperature)
    if getattr(args, "seed", None) is not None:
        os.environ["MENTAT_SEED"] = str(args.seed)
    from . import hardware
    if getattr(args, "hardware", "auto") != "auto":
        os.environ["MENTAT_HW"] = args.hardware
    hw = hardware.detect()
    hardware.apply_env(hw, simulated=bool(os.environ.get("MENTAT_HW") or os.environ.get("MENTAT_VRAM_GB")))
    if hw.reviewer == "off" and getattr(args, "reviewer", "auto") == "auto":
        args.reviewer = "off"
    root = Path(args.dir).expanduser().resolve()
    if not root.is_dir():
        bad(f"not a folder: {root}")
        return 1
    profile = "sysops" if getattr(args, "sysops", False) else getattr(args, "profile", "coder")
    sysops = profile == "sysops"
    plan = bool(args.plan or sysops)
    model = args.model or hw.model
    chat = not args.json
    if chat and banner.is_tty() and sys.stdin.isatty():
        from . import tui
        if not tui.trust_check(root):
            return 0
        print("\033[2J\033[H", end="", flush=True)  # the chat starts on a clean screen, like `claude`
    # piped stdout carries only the answer (#375): the banner goes to stderr
    intro = banner.Intro(__version__, stream=None if sys.stdout.isatty() else sys.stderr) if chat else None
    rev = None
    try:
        if chat:
            intro.step("connecting to Ollama")
        up = ollama.running()
        installed = ollama.local_models() if up and chat else []
        if up and chat:
            from . import reviewer as reviewer_mod
            rev = reviewer_mod.pick(model, installed, getattr(args, "reviewer", "auto"))
            intro.show(model, ollama.API, root, plan=plan, reviewer=rev)
    except BaseException:
        if intro:
            intro.done()
        raise
    if not up:
        if intro:
            intro.done()
        bad(f"Ollama isn't answering on {ollama.API} (try: sudo systemctl restart ollama)")
        return 1
    ctx = hardware.max_ctx(args.context or _dropin_context())
    allow = agent.split_allow(args.allow, sysops=sysops)
    for extra in agent.split_allow(getattr(args, "allow_add", None) or "", sysops=sysops):
        if extra not in allow:
            allow.append(extra)
    sfile = agent.session_path(root)
    if args.json:
        ui = agent.JsonUI(allow=allow, auto_edit=args.auto_edit)
        a = agent.Agent(root=root, model=model, ui=ui, context=ctx, plan=plan, profile=profile, session_file=sfile,
                        read_dirs=getattr(args, 'read_dir', None), incognito=getattr(args, "incognito", False),
                        attribution=getattr(args, "attribution", True),
                        auto_checks=getattr(args, "checks", True),
                        reviewer=getattr(args, "reviewer", "auto"))
        a.hardware = {**hw.to_dict(), "model": model}
        a.history_days = max(0, int(getattr(args, "history_days", 0) or 0))
        a.prune_history()
        orch = None
        if getattr(args, "orchestrator", False):
            from .orchestrator import Orchestrator
            orch = Orchestrator(root=root, model=model, ui=ui, plan_only=plan, profile=profile,
                                attribution=getattr(args, "attribution", True),
                                transcript_dir=None if getattr(args, "incognito", False) else agent.worker_log_dir(sfile),
                                auto_checks=getattr(args, "checks", True),
                                reviewer=getattr(args, "reviewer", "auto"),
                                worktrees=getattr(args, "worktrees", False))
        return agent.json_repl(a, orchestrator=orch)
    ui = agent.TerminalUI(allow=allow, auto_edit=args.auto_edit)
    if getattr(args, "orchestrator", False):
        intro.done()
        from .orchestrator import Orchestrator
        orch = Orchestrator(root=root, model=model, ui=ui, plan_only=plan, profile=profile,
                            attribution=getattr(args, "attribution", True),
                            transcript_dir=None if getattr(args, "incognito", False) else agent.worker_log_dir(sfile),
                            auto_checks=getattr(args, "checks", True),
                            reviewer=getattr(args, "reviewer", "auto"),
                            worktrees=getattr(args, "worktrees", False))
        if args.task:
            print(orch.run(args.task))
            if args.once or not sys.stdin.isatty():
                return 0
        while True:
            try:
                line = input("\nmentat (orchestrator)> ").strip()
            except (EOFError, KeyboardInterrupt):
                return 0
            if not line:
                continue
            if line in ("/quit", "/exit"):
                return 0
            print(orch.run(line))
    try:
        intro.step("reading project")
        a = agent.Agent(root=root, model=model, ui=ui, context=ctx, plan=plan, profile=profile, session_file=sfile,
                        read_dirs=getattr(args, 'read_dir', None), incognito=getattr(args, "incognito", False),
                        attribution=getattr(args, "attribution", True),
                        auto_checks=getattr(args, "checks", True),
                        reviewer=getattr(args, "reviewer", "auto"))
    finally:
        intro.done()
    a.reviewer_label = rev or "off"
    if getattr(args, "resume", False):
        n = a.load_session()
        if n:
            ui.info(f"resumed previous session ({n} messages)")
    return agent.repl(a, first_task=args.task, once=args.once or bool(args.task and not sys.stdin.isatty()))


# ---------- offline / uninstall ----------

def cmd_offline(args: argparse.Namespace) -> int:
    if detect().os not in ("linux", "wsl"):
        bad("offline mode runs inside Linux/WSL")
        return 1
    r = Runner(dry_run=args.dry_run)
    if args.state == "status":
        print("offline mode is", "on" if offline.is_on() else "off")
        return 0
    if args.state == "on":
        offline.turn_on(r)
        print("Offline mode on: Ollama can only talk over localhost. 'mentat offline off' to pull models.")
    else:
        offline.turn_off(r)
        print("Offline mode off.")
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    r = Runner(dry_run=args.dry_run)
    if not confirm("Remove mentat's Ollama settings and offline rule" +
                   (" and downloaded tier models" if args.models else "") + "?", args.yes):
        return 1
    offline.turn_off(r)
    ollama.remove_config(r)
    if args.models:
        have = set(ollama.local_models())
        for t in TIERS.values():
            if t.model in have:
                r.run(["ollama", "rm", t.model], check=False)
    print("Done. Ollama and VS Code stay installed; remove them with your package manager if wanted.")
    return 0


# ---------- entry ----------

CHAT = "agent"  # hidden subcommand name of the chat (see main)

def _sampling(kind):
    """--temperature / --seed: a finite number, 0 or more (Ollama gets invalid JSON for nan or inf)."""
    def parse(text: str):
        import math
        try:
            v = kind(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"not a number: {text}") from None
        if not math.isfinite(v) or v < 0:
            raise argparse.ArgumentTypeError(f"must be a finite number, 0 or more: {text}")
        return v
    return parse


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mentat",
                                description="Private local-only AI coding: Ollama + open model + VS Code extension.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")

    s = sub.add_parser("setup", help="install and configure everything")
    s.add_argument("--tier", default="auto", choices=["auto", *ORDER], help="model size (default: auto)")
    s.add_argument("--model", help="use this Ollama model instead of the tier's (e.g. qwen3:4b)")
    s.add_argument("--yes", "-y", action="store_true", help="don't ask before starting")
    s.add_argument("--dry-run", action="store_true", help="show what would run, change nothing")
    s.add_argument("--vision", action="store_true", help="use a model that can also read images")
    s.add_argument("--from-hf", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--models-from", dest="source_models", default="auto", choices=["auto", "ollama", "docker", "hf"],
                   help="where to download the model (default auto: Docker Hub, then ollama.com, then Hugging Face)")
    s.add_argument("--skip-vscode", action="store_true", help="only Ollama and the model")
    s.add_argument("--keep-copilot", action="store_true", help="leave VS Code Copilot / built-in AI features enabled")
    s.add_argument("--update-vscode", action="store_true",
                   help="update VS Code without asking if it's too old for the extensions")
    s.add_argument("--source", help="(Windows) where WSL installs mentat from: git URL or local path")
    s.add_argument("--from-windows", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(func=cmd_setup)

    mo = sub.add_parser("models", help="show the model tiers, which fits, and downloaded models; "
                        "'ensure' installs missing default models")
    mo.add_argument("action", nargs="?", choices=["ensure"])
    mo.add_argument("--check", action="store_true", help="with ensure: only list missing defaults, download nothing")
    mo.add_argument("--json", action="store_true", help="with ensure: print {\"missing\": [...]} as JSON")
    mo.add_argument("--model", help="with ensure: the model in use (default: the tier's)")
    mo.add_argument("--reviewer", help="with ensure: auto (default), off, or a reviewer model")
    mo.add_argument("--dry-run", action="store_true")
    mo.set_defaults(func=cmd_models)
    gq = sub.add_parser("gpu", help="show the GPU queue: running job, waiting jobs, loaded model, VRAM")
    gq.add_argument("--json", action="store_true", help="print JSON instead of text")
    gq.set_defaults(func=lambda a: gpuqueue.main(["--json"] if a.json else []))

    lp = sub.add_parser("loops", help="show open loops: launched jobs and promises not yet collected")
    lp.add_argument("what", nargs="*", metavar="done TARGET",
                    help="`done <thread-or-PR>`: exit 0 only if its PRs are merged and its loops are closed")
    lp.add_argument("--collect", metavar="ID", help="mark a finished loop as read")
    lp.add_argument("--dismiss", metavar="ID", help="give up on a loop")
    lp.set_defaults(func=cmd_loops)

    us = sub.add_parser("use", help="download an Ollama model if needed")
    us.add_argument("model", help="Ollama model name, e.g. qwen3:4b (see ollama.com/library)")
    us.add_argument("--from-hf", action="store_true", help=argparse.SUPPRESS)
    us.add_argument("--models-from", dest="source_models", default="auto", choices=["auto", "ollama", "docker", "hf"],
                    help="where to download tier models from (default auto)")
    us.add_argument("--dry-run", action="store_true")
    us.set_defaults(func=cmd_use)

    so = sub.add_parser("sources", help="show or turn on/off where models download from (docker, ollama, hf)")
    so.add_argument("action", nargs="?", choices=["on", "off"])
    so.add_argument("source", nargs="?", choices=list(sources.SOURCES))
    so.set_defaults(func=cmd_sources)

    de = sub.add_parser("demo", help="open a small project with bugs to try the agent on")
    de.add_argument("--reset", action="store_true", help="put the demo files back to the start")
    de.add_argument("--no-open", action="store_true", help="don't open VS Code")
    de.set_defaults(func=cmd_demo)

    d = sub.add_parser("doctor", help="check that everything works")
    d.add_argument("--speed", action="store_true", help="also load the model and measure speed")
    d.add_argument("--fix", action="store_true", help="reinstall the mentat extension if it is missing")
    d.set_defaults(func=cmd_doctor)

    up = sub.add_parser("update", help="update mentat CLI and reinstall the bundled VS Code extension")
    up.add_argument("--ext-only", action="store_true", help="only reinstall the bundled VS Code extension")
    up.add_argument("--dry-run", action="store_true")
    up.set_defaults(func=cmd_update)

    tr = sub.add_parser("try", help="try an open PR (or main) in the 'mentat dev' VS Code profile")
    tr.add_argument("ref", nargs="?", help="PR number, or main to go back to main")
    tr.add_argument("--list", action="store_true", help="list open PRs with green CI")
    tr.add_argument("--all", action="store_true", help="with --list, include PRs whose CI isn't green")
    tr.add_argument("--status", action="store_true", help="show what the dev profile runs")
    tr.add_argument("--open", metavar="DIR", help="open a 'mentat dev' window on DIR afterwards")
    tr.add_argument("--json", action="store_true", help="one JSON line (for the VS Code panel)")
    tr.set_defaults(func=cmd_try)

    # The chat: plain `mentat [options] [TASK]`. main() routes it here; "agent" is its old name, kept hidden
    # so extensions and scripts from before Dec 18 2026 still start.
    ag = sub.add_parser(CHAT, prog="mentat", usage="mentat [options] [TASK]", help=argparse.SUPPRESS,
                        description="Chat with the local-only coding agent in this folder (talks only to Ollama on 127.0.0.1).")
    p.chat = ag
    ag.add_argument("task", nargs="?", help="optional first task to run")
    ag.add_argument("--dir", "-C", default=".", help="project folder (default: current directory)")
    ag.add_argument("--model", "-m", help="Ollama model name (default: tier default)")
    ag.add_argument("--context", type=int, help="context window in tokens (default: Ollama drop-in or 32768)")
    ag.add_argument("--plan", action="store_true", help="start in PLAN mode (read-only)")
    ag.add_argument("--profile", default="coder", choices=list(agent.PROFILES),
                    help="specialist profile: coder, sysops, ux, stats (default: coder)")
    ag.add_argument("--sysops", action="store_true", help="shorthand for --profile sysops (PLAN mode + read-only Linux allowlist)")
    ag.add_argument("--incognito", action="store_true", help="do not save session or history")
    ag.add_argument("--history-days", type=int, default=0, metavar="N",
                    help="auto-delete past chats older than N days (0 keeps them)")
    ag.add_argument("--allow", help="comma-separated command prefixes allowed without asking (empty to ask for all)")
    ag.add_argument("--allow-add", metavar="PREFIXES",
                    help="comma-separated command prefixes added to the default allowlist (the panel's mentat.allowCommands)")
    ag.add_argument("--read-dir", action="append", default=[], metavar="PATH",
                    help="extra folder mentat may read without asking (repeatable), e.g. a sibling ETL repo")
    ag.add_argument("--auto-edit", action="store_true", help="apply file edits without asking")
    ag.add_argument("--no-attribution", dest="attribution", action="store_false",
                    help="don't add the mentat Co-Authored-By trailer to commits or the PR footer")
    # On by default since Dec 18 (the person's choice, to try it while stage two of the eval runs): auto picks
    # nemotron-3-nano:4b, which caught 13 of 22 planted bugs and flagged 2 of 15 good diffs. It only advises:
    # its points go to the worker for one fix-up run. Small-GPU and CPU tiers still run without a reviewer.
    ag.add_argument("--reviewer", default="auto", metavar="MODEL",
                    help="model from another family that reviews the diff once per task: auto (default), off, or a name")
    ag.add_argument("--worktrees", action="store_true",
                    help="workers change files in their own git worktree and branch, with a checkpoint per step")
    ag.add_argument("--working-memory", action="store_true",
                    help="experimental: distil old tool output into facts and rebuild the prompt instead of trimming it "
                         "(same as MENTAT_WORKING_MEMORY=1)")
    ag.add_argument("--code-map", action="store_true",
                    help="experimental: give the worker a find_symbol tool backed by a symbol index (same as MENTAT_CODE_MAP=1)")
    ag.add_argument("--no-checks", dest="checks", action="store_false",
                    help="don't run the project's checks (tests, syntax) after edits or repair failures")
    ag.add_argument("--once", action="store_true", help="exit after finishing the first task")
    ag.add_argument("--temperature", type=_sampling(float), metavar="T",
                    help="sampling temperature for every model call, e.g. 0 for repeatable scripted runs "
                         "(same as MENTAT_TEMPERATURE=T)")
    ag.add_argument("--seed", type=_sampling(int), metavar="N", help="fixed sampling seed (same as MENTAT_SEED=N)")
    ag.add_argument("--resume", action="store_true", help="resume the last saved conversation for this folder")
    ag.add_argument("--orchestrator", action="store_true",
                    help="run in orchestrator + disposable worker mode (same model, two contexts)")
    ag.add_argument("--hardware", default="auto", choices=["auto", "full", "small", "cpu"],
                    help="hardware tier: model, reviewer and limits for this machine (default: auto, from VRAM; "
                         "MENTAT_VRAM_GB=N simulates a smaller GPU)")
    ag.add_argument("--json", action="store_true", help="line-delimited JSON protocol on stdin/stdout (for the VS Code panel)")
    ag.set_defaults(func=cmd_agent)

    o = sub.add_parser("offline", help="block Ollama from the internet (on/off/status)")
    o.add_argument("state", choices=["on", "off", "status"])
    o.add_argument("--dry-run", action="store_true")
    o.set_defaults(func=cmd_offline)

    u = sub.add_parser("uninstall", help="remove mentat's settings")
    u.add_argument("--models", action="store_true", help="also delete the tier models")
    u.add_argument("--yes", "-y", action="store_true")
    u.add_argument("--dry-run", action="store_true")
    u.set_defaults(func=cmd_uninstall)
    return p


def cmd_loops(args) -> int:
    from . import donegate, loops
    root = Path.cwd()
    if args.what:
        if len(args.what) < 2 or args.what[0] != "done":
            print("usage: mentat loops done <thread-or-PR>")
            return 2
        ok, lines = donegate.check(root, " ".join(args.what[1:]))
        print("\n".join(lines))
        return 0 if ok else 1
    for lid, fn in ((args.collect, loops.collect), (args.dismiss, loops.dismiss)):
        if lid and not fn(root, lid):
            print(f"no such loop to update: {lid}")
            return 1
    loops.poll(root)
    print(loops.block(root) or "No open loops.")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    p = build_parser()
    sub = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
    if argv[:1] in (["-h"], ["--help"]):  # the chat's options, then the other commands
        print(p.chat.format_help().replace("[TASK]\n", "[TASK]\n       mentat COMMAND ... (mentat COMMAND -h for its options)\n", 1))
        print("commands:")
        for c in sub._choices_actions:
            if c.help != argparse.SUPPRESS:
                print(f"  {c.dest:<10}  {c.help}")
        return 0
    commands = sub.choices
    if not argv or (argv[0] not in commands and argv[0] != "--version"):
        argv = [CHAT, *argv]  # bare `mentat`, `mentat "fix the test"`, `mentat --json ...` open the chat
    args = p.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
