"""Windows side: get WSL + VS Code ready, then run the Linux setup inside WSL."""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

from . import vscode
from .system import Runner

DISTRO = "Ubuntu"
DEFAULT_SOURCE = os.environ.get("MENTAT_SOURCE", "git+https://github.com/mentat-hq/mentat")


# uv installs mentat from a git URL, so a fresh distro without git fails before setup starts.
GIT_INSTALL = (
    "command -v git >/dev/null || { echo 'mentat needs git to download itself, and git is not installed in Linux.'; "
    "if [ \"$MENTAT_YES\" != 1 ]; then read -r -p 'Install git now with apt? [Y/n] ' a; "
    "case \"$a\" in n|N|no) echo 'OK, not installing. Run: sudo apt-get install -y git  then run setup again.'; exit 1;; esac; fi; "
    "sudo apt-get update -qq && sudo apt-get install -y -qq git "
    "|| { echo 'Could not install git. Run: sudo apt-get install -y git  and run setup again.'; exit 1; }; }; "
)


def _wsl(*args: str, user: str | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    cmd = ["wsl.exe", "-d", DISTRO]
    if user:
        cmd += ["-u", user]
    cmd += list(args)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "WSL_UTF8": "1"})


def distros() -> list[str]:
    try:
        out = subprocess.run(["wsl.exe", "-l", "-q"], capture_output=True, timeout=60,
                             env={**os.environ, "WSL_UTF8": "1"})
    except (OSError, subprocess.TimeoutExpired):
        return []
    raw = out.stdout
    text = raw.decode("utf-16-le") if b"\x00" in raw else raw.decode("utf-8", "replace")
    return [line.strip().strip("\x00") for line in text.splitlines() if line.strip().strip("\x00")]


def has_user(distro_users_out: str) -> bool:
    """True if `id -un` in the distro returns a normal user (Ubuntu's first-run setup is done)."""
    name = distro_users_out.strip()
    return bool(name) and name != "root"


# Not networkingMode=mirrored: it changes how localhost services reach WSL and broke a working setup. Try the light keys first.
WSL_NET_KEYS = {"dnsTunneling": "true"}  # same as the known-working setup; no mirrored, no autoProxy
NET_TEST = ("getent hosts github.com >/dev/null && "
            "curl -fsS -m 15 -o /dev/null https://github.com && curl -fsS -m 15 -o /dev/null https://registry.ollama.ai/v2/")
NET_HINTS = (
    "  Still no internet inside WSL. Things to try:\n"
    "  - Behind a proxy: set HTTPS_PROXY (and HTTP_PROXY) inside WSL, e.g. in ~/.bashrc.\n"
    "  - Company network that inspects traffic: install its root certificate in Ubuntu\n"
    "    (copy to /usr/local/share/ca-certificates/, then sudo update-ca-certificates).\n"
    "  - DNS fails: put 'nameserver 1.1.1.1' in /etc/resolv.conf and set generateResolvConf=false under [network] in /etc/wsl.conf.\n"
    "  - Pages hang on a VPN: lower the MTU (sudo ip link set dev eth0 mtu 1350).\n"
)
WSL_BLOCKED = (
    "\n  Windows would not install WSL. That is usually a company policy or a Windows feature that is switched off.\n"
    "  Ask your IT team to allow WSL 2 (the 'Windows Subsystem for Linux' and 'Virtual Machine Platform' features),\n"
    "  or run mentat on a Linux machine. Details: https://learn.microsoft.com/windows/wsl/install\n"
)


def merged_wslconfig(text: str) -> str:
    """Add the networking keys to the [wsl2] section, keeping every other line and key as it is."""
    lines = text.splitlines()
    want = dict(WSL_NET_KEYS)
    out: list[str] = []
    in_wsl2 = False
    seen_section = False
    def flush() -> None:
        for k, v in want.items():
            out.append(f"{k}={v}")
        want.clear()
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_wsl2:
                flush()
            in_wsl2 = stripped.lower() == "[wsl2]"
            seen_section = seen_section or in_wsl2
        elif in_wsl2 and "=" in stripped and not stripped.startswith(("#", ";")):
            key = stripped.split("=", 1)[0].strip()
            if key in want:
                out.append(f"{key}={want.pop(key)}")
                continue
        out.append(line)
    if in_wsl2:
        flush()
    elif not seen_section:
        out += ([""] if out else []) + ["[wsl2]"]
        flush()
    return "\n".join(out) + "\n"


def wsl_online() -> bool:
    return _wsl("--", "sh", "-c", NET_TEST, timeout=90).returncode == 0


def windows_dns() -> tuple[list[str], str]:
    """DNS servers and search suffix of the Windows adapters that are up (what a company network hands out)."""
    ps = ("$a = Get-NetIPConfiguration | Where-Object { $_.NetAdapter.Status -eq 'Up' -and $_.IPv4DefaultGateway }; "
          "($a.DNSServer | Where-Object { $_.AddressFamily -eq 2 }).ServerAddresses -join ' '; "
          "(Get-DnsClientGlobalSetting).SuffixSearchList -join ' '")
    try:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                             timeout=30).stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return [], ""
    servers = out[0].split() if out else []
    suffix = out[1].split()[0] if len(out) > 1 and out[1].split() else ""
    return servers, suffix


FALLBACK_DNS = ["8.8.8.8"]  # last in the list, used only if the Windows DNS servers fail


def resolv_conf(servers: list[str], suffix: str) -> str:
    servers = servers + [s for s in FALLBACK_DNS if s not in servers]
    lines = ([f"search {suffix}"] if suffix else []) + [f"nameserver {s}" for s in servers]
    return "\n".join(lines) + "\n"


def prompt_dns() -> tuple[list[str], str]:
    """Windows would not tell us the DNS servers: ask the person (blank = skip). Nothing is stored anywhere but resolv.conf."""
    import sys
    if not sys.stdin.isatty():
        return [], ""
    print("  Could not read your DNS servers from Windows. If your network needs its own DNS for WSL, enter it (blank to skip).")
    ips = input("  DNS server IP(s), space separated, e.g. <company-dns-ip>: ").split()
    if not ips:
        return [], ""
    domain = input("  Search domain, e.g. <company.domain> (blank for none): ").strip()
    return ips, domain


def fix_resolv(r: Runner, ask) -> bool:
    """Write WSL's resolv.conf from Windows' own DNS servers and stop WSL regenerating it."""
    servers, suffix = windows_dns()
    if not servers:
        servers, suffix = prompt_dns()
    if not servers:
        return False
    if not ask("Point WSL's DNS at the same servers Windows uses (" + ", ".join(servers) +
               ") plus 8.8.8.8 as a last-resort fallback, by writing /etc/resolv.conf and setting generateResolvConf=false in /etc/wsl.conf?"):
        return False
    body = resolv_conf(servers, suffix)
    script = ("grep -qs '^generateResolvConf' /etc/wsl.conf || printf '\\n[network]\\ngenerateResolvConf=false\\n' >> /etc/wsl.conf; "
              "rm -f /etc/resolv.conf; cat > /etc/resolv.conf")
    subprocess.run(["wsl.exe", "-d", DISTRO, "-u", "root", "--", "sh", "-c", script], input=body, text=True,
                   env={**os.environ, "WSL_UTF8": "1"})
    return wsl_online()


def ensure_network(r: Runner, ask) -> bool:
    """True when WSL can reach the internet (github.com and the model registry)."""
    if r.dry_run:
        return True
    print("\n  Checking internet access inside WSL")
    if wsl_online():
        return True
    print("  ! WSL cannot reach github.com or the model registry (often a VPN or proxy).")
    cfg = Path.home() / ".wslconfig"
    if ask(f"Add dnsTunneling=true to {cfg} (Windows 11) and restart WSL?"):
        old = cfg.read_text() if cfg.exists() else ""
        if old:
            cfg.with_name(".wslconfig.mentat-backup").write_text(old)
        cfg.write_text(merged_wslconfig(old))
        r.run(["wsl.exe", "--shutdown"], check=False)
        if wsl_online():
            print("  WSL can reach the internet now.")
            return True
    if fix_resolv(r, ask):
        print("  WSL can reach the internet now.")
        return True
    print(NET_HINTS)
    return False


def ensure_wsl(r: Runner) -> bool:
    """Returns True when the distro is ready to use; False when the person must finish a step first."""
    if DISTRO not in distros():
        print(f"\n[1/4] Installing WSL with {DISTRO} (Windows may ask for permission)")
        res = r.run(["wsl.exe", "--install", "-d", DISTRO], check=False)
        if res.returncode != 0:
            print(WSL_BLOCKED)
            return False
        print(
            f"\n  {DISTRO} is installed. Windows may need a restart first.\n"
            f"  Then open '{DISTRO}' from the Start menu once to create your Linux username and password,\n"
            "  (Ubuntu may ask once whether to share usage data; either answer is fine, then type 'exit'),\n"
            "  and run the same mentat setup command again.\n"
        )
        return False
    if r.dry_run:
        return True
    if not has_user(_wsl("--", "id", "-un").stdout):
        print(f"\n  Open '{DISTRO}' from the Start menu once to create your Linux user, then run setup again.\n")
        return False
    # Ollama runs as a systemd service, so WSL needs systemd on.
    check = _wsl("--", "sh", "-c", "grep -qs '^systemd=true' /etc/wsl.conf && echo yes", user="root")
    if "yes" not in check.stdout:
        print("\n[1/4] Turning on systemd in WSL")
        r.run(["wsl.exe", "-d", DISTRO, "-u", "root", "--", "sh", "-c",
               "printf '\\n[boot]\\nsystemd=true\\n' >> /etc/wsl.conf"])
        r.run(["wsl.exe", "--terminate", DISTRO])
    return True


def ensure_vscode(r: Runner, ask) -> str | None:
    print("\n[2/4] VS Code")
    code = vscode.find_code("windows")
    if not code:
        r.run(["winget", "install", "-e", "--id", "Microsoft.VisualStudioCode", "--source", "winget", "--silent",
               "--accept-package-agreements", "--accept-source-agreements"])
        code = vscode.find_code("windows")
    elif code:
        vscode.check_version(r, code, "windows", ask)
    if code:
        vscode.install_extension(r, code, vscode.REMOTE_WSL)
        settings = vscode.user_settings_path("windows")
        if settings:
            vscode.merge_json_file(settings, vscode.PRIVACY_SETTINGS, r)
    elif not r.dry_run:
        print("  ! VS Code was not found after install; open a new terminal and run setup again.")
    return code


def inner_source(source: str) -> str:
    """A local Windows path must be turned into a WSL path; other sources pass through."""
    p = Path(source)
    if p.exists():
        out = _wsl("--", "wslpath", "-a", str(p.resolve()).replace("\\", "/"))
        return out.stdout.strip() or source
    return source


def run_inside(r: Runner, source: str, forward: list[str]) -> int:
    print(f"\n[3/4] Running setup inside WSL ({DISTRO}); it may ask for your Linux password")
    src = inner_source(source) if not r.dry_run else source
    yes = "export MENTAT_YES=1; " if "--yes" in forward else ""
    script = (
        yes + "set -e; export PATH=\"$HOME/.local/bin:$PATH\"; "
        f"{GIT_INSTALL} "
        "command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh; "
        f"uvx --refresh --from {shlex.quote(src)} mentat setup --from-windows "
        + " ".join(shlex.quote(a) for a in forward)
    )
    res = r.run(["wsl.exe", "-d", DISTRO, "--cd", "~", "--", "bash", "-lc", script], check=False)
    return res.returncode


def setup(r: Runner, source: str | None, forward: list[str], ask=lambda q: False) -> int:
    if not ensure_wsl(r):
        return 0
    if not ensure_network(r, ask):
        return 1
    code = ensure_vscode(r, ask)
    rc = run_inside(r, source or DEFAULT_SOURCE, forward)
    if rc != 0:
        print("\n  Setup inside WSL failed; see the messages above.")
        return rc
    print("\n[4/4] Done. Try it: open Ubuntu from the Start menu and run")
    print(f"  uvx --from {DEFAULT_SOURCE} mentat demo")
    print("  It opens a small project with bugs in VS Code (connected to WSL).")
    print("  Then open the project and follow TRY.md.")
    return 0
