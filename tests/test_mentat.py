import json
from pathlib import Path

import pytest

from mentat import cli, models, system, vscode, windows, ollama, offline
from mentat.system import Runner


# ---------- tiers ----------

@pytest.mark.parametrize("vram,expected", [
    (None, "small"), (4, "small"), (8, "small"), (12, "medium"),
    (14, "medium"), (16, "medium"), (21.9, "medium"), (22, "large"), (80, "large"),
])
def test_pick_tier(vram, expected):
    assert models.pick_tier(vram).name == expected


def test_get_tier_override_and_auto():
    assert models.get_tier("large", 4).name == "large"
    assert models.get_tier("auto", 16).name == "medium"
    with pytest.raises(ValueError):
        models.get_tier("huge", 16)


def test_tiers_ordered_by_size():
    sizes = [models.TIERS[n].min_vram_gb for n in models.ORDER]
    assert sizes == sorted(sizes)


# ---------- hardware parsing ----------

def test_parse_nvidia_smi_single_and_multi():
    assert system.parse_nvidia_smi("NVIDIA GeForce RTX 4060 Ti, 16380\n") == ("NVIDIA GeForce RTX 4060 Ti", 16.0)
    multi = "GPU A, 8192\nGPU B, 24576\n"
    assert system.parse_nvidia_smi(multi) == ("GPU B", 24.0)
    assert system.parse_nvidia_smi("") is None
    assert system.parse_nvidia_smi("No devices were found") is None


def test_parse_meminfo():
    assert system.parse_meminfo("MemTotal:       31751260 kB\nMemFree: 1 kB\n") == 30.3


# ---------- JSONC settings ----------

def test_strip_jsonc_keeps_urls_in_strings():
    text = '{\n // comment\n "a": "http://x//y", /* block */ "b": [1,2,],\n}'
    assert json.loads(vscode.strip_jsonc(text)) == {"a": "http://x//y", "b": [1, 2]}


def test_merge_json_file_creates_and_merges(tmp_path):
    p = tmp_path / "settings.json"
    r = Runner()
    assert vscode.merge_json_file(p, {"x": 1}, r)
    p.write_text('// mine\n{"keep": true, "x": 0,}')
    assert vscode.merge_json_file(p, {"x": 1}, r)
    assert json.loads(p.read_text()) == {"keep": True, "x": 1}
    assert (tmp_path / "settings.json.bak").exists()


def test_merge_json_file_leaves_unparseable_alone(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text("{ not json")
    assert not vscode.merge_json_file(p, {"x": 1}, Runner())
    assert p.read_text() == "{ not json"


def test_merge_dry_run_writes_nothing(tmp_path):
    p = tmp_path / "s.json"
    vscode.merge_json_file(p, {"x": 1}, Runner(dry_run=True))
    assert not p.exists()


# ---------- VS Code config ----------

def test_code_cmd_windows_shim():
    assert vscode.code_cmd("C:/x/code.cmd", "--list-extensions")[:2] == ["cmd", "/c"]
    assert vscode.code_cmd("/usr/bin/code", "-v") == ["/usr/bin/code", "-v"]


# ---------- Ollama / offline text ----------

def test_dropin_has_tier_context_and_localhost():
    text = ollama.dropin_content(models.TIERS["small"])
    assert "OLLAMA_CONTEXT_LENGTH=16384" in text and "127.0.0.1:11434" in text
    assert text.splitlines()[1] == "[Service]"


def test_offline_rules_block_ollama_user_off_loopback():
    rules = offline.rules()
    assert 'meta skuid "ollama" oifname != "lo"' in rules and "drop" in rules


# ---------- Windows helpers ----------

def test_has_user():
    assert windows.has_user("alice\n")
    assert not windows.has_user("root\n")
    assert not windows.has_user("")


# ---------- CLI ----------

def fake_machine(os_name="linux", vram=16.0):
    return system.Machine(os_name, "GPU" if vram else None, vram, 32.0)


def test_setup_dry_run_linux(monkeypatch, capsys):
    monkeypatch.setattr(cli, "detect", lambda: fake_machine())
    monkeypatch.setattr(ollama, "installed", lambda: False)
    monkeypatch.setattr(vscode, "find_code", lambda *a: "/usr/bin/code")
    monkeypatch.setattr(vscode, "user_settings_path", lambda os_name: None)
    assert cli.main(["setup", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "gemma4:12b from docker: ai/gemma4:12b-q4_K_M" in out and "ollama create gemma4:12b" in out
    assert "ollama create nemotron-3-nano:4b" in out  # the reviewer model comes with setup on 12 GB or more
    assert "qwen3.5:4b" not in out  # the swap is downloaded only when someone switches to it
    assert "mentat-agent.vsix" in out


def test_use_sets_the_extensions_model(monkeypatch, tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text('{"editor.fontSize": 14}')
    monkeypatch.setattr(cli, "detect", lambda: fake_machine())
    monkeypatch.setattr(ollama, "running", lambda: True)
    monkeypatch.setattr(ollama, "has_model", lambda m: True)
    monkeypatch.setattr(vscode, "user_settings_path", lambda os_name: settings)
    assert cli.main(["use", "qwen3:4b"]) == 0
    assert json.loads(settings.read_text()) == {"editor.fontSize": 14, "mentat.model": "qwen3:4b"}


def test_setup_tier_override(monkeypatch, capsys):
    monkeypatch.setattr(cli, "detect", lambda: fake_machine(vram=8.0))
    monkeypatch.setattr(ollama, "installed", lambda: True)
    assert cli.main(["setup", "--dry-run", "--tier", "large", "--skip-vscode"]) == 0
    out = capsys.readouterr().out
    assert "qwen3-coder:30b" in out and "partly on the CPU" in out


def test_wsl_script_installs_git_when_missing(monkeypatch, capsys):
    monkeypatch.setattr(cli, "detect", lambda: fake_machine("windows", 8.0))
    monkeypatch.setattr(windows, "distros", lambda: ["Ubuntu"])
    monkeypatch.setattr(vscode, "find_code", lambda *a: "C:/code.cmd")
    monkeypatch.setattr(vscode, "user_settings_path", lambda os_name: None)
    assert cli.main(["setup", "--dry-run", "--source", "git+https://example.invalid/x"]) == 0
    out = capsys.readouterr().out
    assert "command -v git" in out and "apt-get install" in out
    assert out.index("command -v git") < out.index("uvx --refresh")


def test_setup_windows_dry_run_forwards_tier(monkeypatch, capsys):
    monkeypatch.setattr(cli, "detect", lambda: fake_machine("windows", 8.0))
    monkeypatch.setattr(windows, "distros", lambda: ["Ubuntu"])
    monkeypatch.setattr(vscode, "find_code", lambda *a: "C:/code.cmd")
    monkeypatch.setattr(vscode, "user_settings_path", lambda os_name: None)
    assert cli.main(["setup", "--dry-run", "--source", "git+https://example.invalid/x"]) == 0
    out = capsys.readouterr().out
    assert "ms-vscode-remote.remote-wsl" in out
    assert "mentat setup --from-windows --tier small --yes" in out


def test_setup_rejects_macos(monkeypatch):
    monkeypatch.setattr(cli, "detect", lambda: fake_machine("macos"))
    assert cli.main(["setup", "--dry-run"]) == 1


def test_models_command(monkeypatch, capsys):
    monkeypatch.setattr(cli, "detect", lambda: fake_machine(vram=24.0))
    assert cli.main(["models"]) == 0
    out = capsys.readouterr().out
    assert "qwen3-coder:30b" in out and "<- fits" in out.split("qwen3-coder:30b")[1].splitlines()[0]


# ---------- VS Code version check and WSL fallback ----------

def test_parse_version():
    assert vscode.parse_version("1.151.0\nabc123\nx64\n") == (1, 151, 0)
    assert vscode.parse_version("") is None
    assert vscode.parse_version("garbage") is None


def _check(monkeypatch, version, os_name, answer):
    calls, asked = [], []
    monkeypatch.setattr(vscode, "code_version", lambda code: version)
    monkeypatch.setattr(vscode, "install_linux", lambda r: calls.append("install_linux"))
    r = Runner()
    monkeypatch.setattr(r, "run", lambda cmd, **kw: calls.append(cmd))
    vscode.check_version(r, "code", os_name, lambda q: asked.append(q) or answer)
    return calls, asked


def test_check_version_new_enough_does_nothing(monkeypatch):
    calls, asked = _check(monkeypatch, (1, 151, 0), "windows", True)
    assert calls == [] and asked == []


def test_check_version_old_asks_and_respects_no(monkeypatch):
    calls, asked = _check(monkeypatch, (1, 90, 0), "windows", False)
    assert len(asked) == 1 and calls == []


def test_check_version_old_windows_yes_runs_winget(monkeypatch):
    calls, _ = _check(monkeypatch, (1, 90, 0), "windows", True)
    assert calls == [vscode.WINGET_UPGRADE]


def test_check_version_old_linux_yes_reinstalls(monkeypatch):
    calls, _ = _check(monkeypatch, (1, 90, 0), "linux", True)
    assert calls == ["install_linux"]


def test_check_version_old_wsl_only_advises(monkeypatch, capsys):
    calls, asked = _check(monkeypatch, (1, 90, 0), "wsl", True)
    assert calls == [] and asked == []
    assert "winget upgrade" in capsys.readouterr().out


def test_wsl_code_candidates(tmp_path):
    mnt = tmp_path / "c"
    alice = mnt / "Users/alice/AppData/Local/Programs/Microsoft VS Code/bin"
    alice.mkdir(parents=True)
    (alice / "code").write_text("#!/bin/sh\n")
    local = mnt / "Users/alice/AppData/Local"
    cands = vscode.wsl_code_candidates(local, mnt)
    assert cands[0] == alice / "code"
    assert cands.count(alice / "code") == 1  # no duplicates
    assert cands[-1] == mnt / "Program Files/Microsoft VS Code/bin/code"
    assert vscode.wsl_code_candidates(None, mnt)[0] == alice / "code"


def test_find_code_wsl_fallback(monkeypatch, tmp_path):
    target = tmp_path / "code"
    target.write_text("#!/bin/sh\n")
    monkeypatch.setattr(vscode.shutil, "which", lambda name: None)
    monkeypatch.setattr(vscode, "_windows_localappdata_from_wsl", lambda: None)
    monkeypatch.setattr(vscode, "wsl_code_candidates", lambda local: [tmp_path / "missing", target])
    monkeypatch.setattr(vscode.os, "name", "posix")
    assert vscode.find_code("wsl") == str(target)


def test_ask_needs_flag_without_terminal(monkeypatch):
    import argparse
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    assert cli.make_ask(argparse.Namespace(update_vscode=False))("q") is False
    assert cli.make_ask(argparse.Namespace(update_vscode=True))("q") is True


# ---------- CLI ----------

# ---------- Ollama / offline text ----------



def test_privacy_hides_copilot():
    assert vscode.COPILOT_DISABLE_SETTINGS["chat.disableAIFeatures"] is True


def test_vision_tiers():
    assert models.get_tier("medium", 16, vision=True).model == "gemma4:12b"
    assert models.get_tier("auto", 8, vision=True).model == "qwen3.5:9b"
    assert models.get_tier("large", 8, vision=True).context == models.TIERS["large"].context


# ---------- Ollama installer prerequisites ----------

def _which(present):
    return lambda name: f"/usr/bin/{name}" if name in present else None


def test_prereqs_installs_zstd_with_apt(monkeypatch):
    monkeypatch.setattr(ollama.shutil, "which", _which({"curl", "apt-get"}))
    calls = []
    r = Runner()
    monkeypatch.setattr(r, "run", lambda cmd, **kw: calls.append(cmd))
    ollama.install_prereqs(r)
    assert calls[0][-2:] == ["update", "-q"]
    assert calls[1][-1] == "zstd" and "apt-get" in calls[1]


def test_prereqs_nothing_missing(monkeypatch):
    monkeypatch.setattr(ollama.shutil, "which", _which({"curl", "zstd", "apt-get"}))
    r = Runner()
    monkeypatch.setattr(r, "run", lambda cmd, **kw: pytest.fail("should not run"))
    ollama.install_prereqs(r)


def test_prereqs_dnf_and_unknown(monkeypatch):
    monkeypatch.setattr(ollama.shutil, "which", _which({"dnf"}))
    calls = []
    r = Runner()
    monkeypatch.setattr(r, "run", lambda cmd, **kw: calls.append(cmd))
    ollama.install_prereqs(r)
    assert calls == [[*ollama.sudo_prefix(), "dnf", "install", "-y", "curl", "zstd"]]
    monkeypatch.setattr(ollama.shutil, "which", _which(set()))
    with pytest.raises(RuntimeError, match="zstd"):
        ollama.install_prereqs(r)


# ---------- demo project ----------

from mentat import demo
import subprocess, sys


def test_demo_create_keep_and_reset(tmp_path):
    p = tmp_path / "d"
    assert demo.create(p)
    (p / "calc.py").write_text("changed")
    assert not demo.create(p)  # leaves the person's work alone
    assert (p / "calc.py").read_text() == "changed"
    assert demo.create(p, reset=True)
    assert "return a - b" in (p / "calc.py").read_text()


def _run_tests(p):
    return subprocess.run([sys.executable, "-m", "unittest", "-q"], cwd=p, capture_output=True, text=True)


def test_demo_tests_fail_then_are_fixable(tmp_path):
    demo.create(tmp_path)
    assert _run_tests(tmp_path).returncode != 0  # the bugs are real
    (tmp_path / "calc.py").write_text(
        "def add(a, b):\n    return a + b\n\n\n"
        "def average(numbers):\n    return sum(numbers) / len(numbers) if numbers else 0\n\n\n"
        "def is_even(n):\n    return n % 2 == 0\n")
    res = _run_tests(tmp_path)
    assert res.returncode == 0, res.stderr


def test_demo_command_no_open(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(demo, "DEFAULT_PATH", tmp_path / "demo")
    assert cli.main(["demo", "--no-open"]) == 0
    assert (tmp_path / "demo" / "TRY.md").exists()
    assert "created" in capsys.readouterr().out


# Model downloads: tests/test_sources.py


def test_install_self(monkeypatch):
    import shutil
    calls = []
    r = Runner()
    monkeypatch.setattr(r, "run", lambda cmd, **kw: calls.append(cmd))
    monkeypatch.setattr(shutil, "which", lambda n: "/usr/bin/uv" if n == "uv" else None)
    cli.install_self(r)
    assert calls[0][:3] == ["uv", "tool", "install"] and calls[0][-1] == demo.SOURCE
    calls.clear()
    monkeypatch.setattr(shutil, "which", lambda n: "/x/" + n)  # already installed
    cli.install_self(r)
    assert calls == []


def test_setup_waits_when_vscode_open(monkeypatch):
    import argparse
    monkeypatch.setattr(vscode, "vscode_running", lambda os_name: True)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    assert cli.wait_for_vscode_closed(Runner(), "linux", argparse.Namespace(yes=True)) is False
    monkeypatch.setattr(vscode, "vscode_running", lambda os_name: False)
    assert cli.wait_for_vscode_closed(Runner(), "linux", argparse.Namespace(yes=True)) is True


def test_cli_imports_without_unix_only_os_calls():
    """Native Windows has no os.sysconf/geteuid/uname; importing the CLI must not need them."""
    import os, subprocess, sys
    src = Path(__file__).parent.parent / "src"
    code = (
        "import os, sys\n"
        f"sys.path.insert(0, {str(src)!r})\n"
        "for n in ('sysconf', 'geteuid', 'uname', 'killpg', 'getpgid'):\n"
        "    if hasattr(os, n): delattr(os, n)\n"
        "from mentat import cli\n"
        "print('ok')\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.stdout.strip() == "ok", out.stderr


def test_merged_wslconfig_keeps_other_keys():
    new = windows.merged_wslconfig("[wsl2]\nmemory=4GB\nautoProxy=false\n[experimental]\nsparseVhd=true\n")
    assert "memory=4GB" in new and "sparseVhd=true" in new
    assert "autoProxy=false" in new  # keys we do not manage are left alone
    assert new.index("dnsTunneling=true") < new.index("[experimental]")
    assert windows.merged_wslconfig("").splitlines()[0] == "[wsl2]"
    assert windows.merged_wslconfig("[user]\ndefault=Ubuntu\n").count("[wsl2]") == 1


def test_resolv_conf_from_windows_dns():
    assert windows.resolv_conf(["10.1.2.3", "8.8.8.8"], "corp.example") == (
        "search corp.example\nnameserver 10.1.2.3\nnameserver 8.8.8.8\n")  # no duplicate fallback
    assert windows.resolv_conf(["1.1.1.1"], "") == "nameserver 1.1.1.1\nnameserver 8.8.8.8\n"
