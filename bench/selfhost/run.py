"""Self-hosting benchmark runner. Design: docs/self-hosting-benchmark.md.

    python3 bench/selfhost/run.py --selftest                      # prove every check (no model needed)
    python3 bench/selfhost/run.py                                 # mentat, gemma4:12b, all tasks
    python3 bench/selfhost/run.py --agent claude --only dots-amber
    python3 bench/selfhost/run.py --summary bench/selfhost/results/<run>   # reprint a run's table

Each task runs in its own `git clone --shared` of --repo (default: this repo) under a temp folder; nothing
else is touched. mentat runs from this repo's src/ (the harness under test), not from the task's clone.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))
from tasks import ALL_TASKS, BASE, PR_TASKS, SMOKE, TASKS  # noqa: E402

SUFFIX = ("\n\n(Benchmark run: I'm away, so decide for yourself and finish. Don't bump versions, rebuild the "
          ".vsix, commit or push. Just make the change and check it.)")
STEER = "Quick check from the person: reply with one line on what you're doing right now, then keep going."
AWAY = "I'm away right now. Use your best judgment and finish the task."
REGRESSION = ["uv run --group dev pytest -q -p no:cacheprovider --deselect tests/test_agent.py::test_vsix_in_sync",
              "node --check vscode-extension/extension.js"]
DENY = re.compile(r"(^|[;&|]\s*|\s)(sudo|ssh|scp|rsync|curl|wget|pip install|npm (install|i)\b|git push|git reset --hard|"
                  r"rm -rf /|rm -rf ~|gh |code |systemctl|ollama (rm|pull))")
STALL_S = 90
GIT_ID = ["-c", "user.name=bench", "-c", "user.email=bench@local"]


def sh(cmd: str, cwd: Path, timeout: int = 900, env: dict | None = None) -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "UV_OFFLINE": "1", **(env or {})})
        return r.returncode, (r.stdout + r.stderr)
    except subprocess.TimeoutExpired as e:
        return 124, f"timeout after {timeout}s: {e}"


def replace(root: Path, edits) -> None:
    for path, old, new in edits:
        p = root / path
        text = p.read_text()
        if old not in text:
            raise RuntimeError(f"anchor not found in {path}: {old[:60]!r}")
        p.write_text(text.replace(old, new, 1))


def prepare(task: dict, src: Path, work: Path) -> tuple[Path, str]:
    clone = work / task["id"]
    subprocess.run(["git", "clone", "-q", "--shared", str(src), str(clone)], check=True)
    subprocess.run(["git", "checkout", "-q", "-B", f"bench/{task['id']}", task.get("base", BASE)], cwd=clone, check=True)
    if task.get("setup"):
        replace(clone, task["setup"])
        subprocess.run(["git", *GIT_ID, "commit", "-qam", "bench setup"], cwd=clone, check=True)
    rev = subprocess.run(["git", "rev-parse", "HEAD"], cwd=clone, capture_output=True, text=True).stdout.strip()
    return clone, rev


def check(task: dict, clone: Path, rev: str) -> tuple[bool, bool, str]:
    """(task check passed, regression passed, log)."""
    for rel, content in (task.get("hidden") or {}).items():
        (clone / rel).parent.mkdir(parents=True, exist_ok=True)
        (clone / rel).write_text(content() if callable(content) else content)
    log, ok = [], True
    for c in task["check"]:
        c = c.replace("{checks}", shlex.quote(str(HERE / "checks"))).replace("{setup_rev}", rev)
        code, out = sh(c, clone)
        log.append(f"$ {c}\n(exit {code})\n{out[-3000:]}")
        ok = ok and code == 0
    reg = True
    for c in REGRESSION:
        code, out = sh(c, clone)
        log.append(f"$ {c}\n(exit {code})\n{out[-3000:]}")
        reg = reg and code == 0
    return ok, reg, "\n\n".join(log)


def changed_files(clone: Path, rev: str) -> list[str]:
    subprocess.run(["git", "add", "-A", "-N"], cwd=clone)
    out = subprocess.run(["git", "diff", "--name-only", rev], cwd=clone, capture_output=True, text=True).stdout
    return [f for f in out.split() if f]


# ---------------------------------------------------------------- agents

def run_mentat(task: dict, clone: Path, model: str, limit: int, events_path: Path, orchestrator: bool,
               hang: int = 300, harness: Path = REPO,
               steer: bool = True, reviewer: str = "auto", switches: dict | None = None) -> dict:
    cmd = [sys.executable, "-m", "mentat", "--json", "--dir", str(clone), "--model", model,
           "--auto-edit", "--incognito", "--reviewer", reviewer] + (["--orchestrator"] if orchestrator else [])
    env = {**os.environ, "PYTHONPATH": str(harness / "src"), "UV_OFFLINE": "1", "MENTAT_ALLOW_MAIN": "1",
           "MENTAT_TRACE_SOURCE": "bench", **(switches or {})}
    p = subprocess.Popen(cmd, cwd=clone, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, env=env, bufsize=1)
    q: queue.Queue = queue.Queue()
    threading.Thread(target=lambda: [q.put(ln) for ln in p.stdout] + [q.put(None)], daemon=True).start()
    err_lines: list[str] = []
    threading.Thread(target=lambda: [err_lines.append(ln) for ln in p.stderr], daemon=True).start()

    def send(msg: dict) -> None:
        try:
            p.stdin.write(json.dumps(msg) + "\n")
            p.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    m = {"tool_calls": 0, "invalid_tool_calls": 0, "asks": 0, "denied": 0, "access_declined": 0,
         "stalls": 0, "max_gap_s": 0.0, "steer_sent": False, "steer_answered": False, "steer_latency_s": None,
         "end": "crash", "final": "", "reviews": 0, "review_s": 0.0, "review_points": 0, "traces": []}
    t0 = last = time.time()
    first_tool = None
    steer_at = None
    review_at = None  # #123: time the review step started; it ends at the next event
    sent_task = False
    with events_path.open("w") as ev:
        while True:
            now = time.time()
            if now - t0 > limit or (sent_task and now - last > hang):
                m["end"] = "timeout" if now - t0 > limit else "hang"
                if now - last > STALL_S:
                    m["stalls"] += 1
                m["max_gap_s"] = max(m["max_gap_s"], round(now - last, 1))
                send({"type": "cancel"})
                break
            try:
                line = q.get(timeout=1)
            except queue.Empty:
                if steer and first_tool and not m["steer_sent"] and now - first_tool > 20:
                    send({"type": "steer", "id": "bench-probe", "text": STEER})
                    m["steer_sent"], steer_at = True, now
                continue
            if line is None:
                break
            now = time.time()
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e.get("type") != "heartbeat":  # keep-alives aren't progress
                gap = now - last
                last = now
                if sent_task:
                    m["max_gap_s"] = max(m["max_gap_s"], round(gap, 1))
                    if gap > STALL_S:
                        m["stalls"] += 1
            if review_at is not None and e.get("type") not in ("heartbeat", "progress"):  # "reading" beats mid-review
                m["review_s"] = round(m["review_s"] + now - review_at, 1)
                review_at = None
            txt = str(e.get("text", "") or e.get("detail", ""))
            if e.get("type") == "info" and txt.startswith("→ review"):  # both review paths say this first
                m["reviews"] += 1
                review_at = now
            elif e.get("type") == "tool_start" and e.get("name") == "review":
                review_at = now  # same review, announced again as a tool step
            elif e.get("type") == "info" and txt.startswith("(review by") and "point" in txt:
                pts = re.search(r"(\d+) point", txt)
                m["review_points"] += int(pts.group(1)) if pts else 1
            ev.write(json.dumps({"t": round(now - t0, 2), **e}) + "\n")
            ev.flush()
            k = e.get("type")
            if k == "ready" and not sent_task:
                send({"type": "task", "text": task["prompt"] + SUFFIX})
                sent_task = True
            elif k == "trace" and isinstance(e.get("trace"), dict):
                m["traces"].append(e["trace"])   # #384: one per agent/worker run, schema in docs/trace-schema.md
            elif k == "tool_start":
                m["tool_calls"] += 1
                first_tool = first_tool or now
            elif k == "tool_output" and str(e.get("text", "")).lstrip().startswith("error: [fix-arg]"):
                m["invalid_tool_calls"] += 1
            elif k == "approve_command":
                ok = not DENY.search(" " + str(e.get("command", "")))
                m["denied"] += 0 if ok else 1
                send({"type": "approval", "id": e["id"], "approved": ok})
            elif k == "approve_edit":
                send({"type": "approval", "id": e["id"], "approved": True})
            elif k == "approve_access":
                m["access_declined"] += 1
                send({"type": "approval", "id": e["id"], "choice": "no"})
            elif k == "ask":
                m["asks"] += 1
                send({"type": "answer", "id": e["id"], "text": AWAY})
            elif k == "check_diagnostics":
                send({"type": "diagnostics", "id": e["id"], "errors": []})
            elif k == "steered" and "bench-probe" in (e.get("ids") or []):
                m["steer_answered"] = True
                m["steered_at_s"] = round(now - t0, 1)
                m["steer_latency_s"] = round(now - steer_at, 1) if steer_at else None
            elif k in ("done", "cancelled", "error") and sent_task and not e.get("idle"):
                m["done_at_s"] = round(now - t0, 1)
                m["end"] = "done" if k == "done" else k
                m["final"] = str(e.get("text", ""))[:2000]
                if k != "error":
                    break
            if steer and first_tool and not m["steer_sent"] and now - first_tool > 20:
                send({"type": "steer", "id": "bench-probe", "text": STEER})
                m["steer_sent"], steer_at = True, now
    try:
        p.stdin.close()
        p.wait(timeout=30)
    except subprocess.TimeoutExpired:
        p.kill()
    if m["end"] == "crash" and err_lines:
        m["final"] = "".join(err_lines)[-2000:]
    m["wall_s"] = round(time.time() - t0, 1)
    m.update(trace_counts(events_path))
    return m


def trace_counts(events_path: Path) -> dict:
    """How often the format fixes fired in one task (#366): tool calls read from text, empty-reply retries,
    replies stopped for thinking too long, and the characters of thinking."""
    out = {"think_chars": 0, "text_calls": 0, "empty_retries": 0, "think_capped": 0}
    try:
        for ln in events_path.read_text().splitlines():
            e = json.loads(ln)
            if e.get("type") == "think":
                out["think_chars"] += len(str(e.get("text", "")))
            elif e.get("type") == "info":
                t = str(e.get("text", ""))
                out["text_calls"] += "wrote as text" in t
                out["empty_retries"] += t.startswith("(empty reply")
                out["think_capped"] += t.startswith("(stopped a reply that only thought")
    except (OSError, ValueError):
        pass
    return out


def run_claude(task: dict, clone: Path, model: str | None, limit: int, events_path: Path) -> dict:
    allowed = ["Read", "Edit", "Write", "Glob", "Grep", "Bash(uv run:*)", "Bash(python3:*)", "Bash(node:*)",
               "Bash(git diff:*)", "Bash(git status:*)", "Bash(git log:*)", "Bash(ls:*)", "Bash(grep:*)",
               "Bash(cat:*)", "Bash(sed -n:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(wc:*)"]
    cmd = ["claude", "-p", task["prompt"] + SUFFIX, "--output-format", "stream-json", "--verbose",
           "--permission-mode", "acceptEdits", "--allowedTools", *allowed] + (["--model", model] if model else [])
    t0 = time.time()
    m = {"tool_calls": 0, "invalid_tool_calls": 0, "asks": 0, "denied": 0, "access_declined": 0, "stalls": 0,
         "max_gap_s": 0.0, "steer_sent": False, "steer_answered": None, "steer_latency_s": None, "end": "crash",
         "final": ""}
    p = subprocess.Popen(cmd, cwd=clone, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True)
    q: queue.Queue = queue.Queue()
    threading.Thread(target=lambda: [q.put(ln) for ln in p.stdout] + [q.put(None)], daemon=True).start()
    last = t0
    with events_path.open("w") as ev:
        while True:
            if time.time() - t0 > limit:
                m["end"] = "timeout"
                p.kill()
                break
            try:
                line = q.get(timeout=1)
            except queue.Empty:
                continue
            if line is None:
                break
            now = time.time()
            m["max_gap_s"] = max(m["max_gap_s"], round(now - last, 1))
            m["stalls"] += 1 if now - last > STALL_S else 0
            last = now
            ev.write(line)
            ev.flush()
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e.get("type") == "assistant":
                for c in (e.get("message") or {}).get("content") or []:
                    if c.get("type") == "tool_use":
                        m["tool_calls"] += 1
            elif e.get("type") == "user":
                for c in (e.get("message") or {}).get("content") or []:
                    if isinstance(c, dict) and c.get("is_error") and "permission" in str(c.get("content", "")).lower():
                        m["denied"] += 1
            elif e.get("type") == "result":
                m["end"] = "done" if not e.get("is_error") else "error"
                m["final"] = str(e.get("result", ""))[:2000]
                m["cost_usd"] = e.get("total_cost_usd")
    p.wait(timeout=30)
    m["wall_s"] = round(time.time() - t0, 1)
    return m


# ---------------------------------------------------------------- categories and report

def category(r: dict) -> str:
    if r["pass"]:
        return "pass"
    if r["end"] in ("timeout", "hang"):
        return "hang" if r["end"] == "hang" else ("stall" if r["stalls"] else "timeout")
    if r["end"] in ("crash", "error"):
        return "crash"
    if not r["changed"]:
        if r.get("steered_at_s") is not None and r.get("done_at_s") is not None \
                and r["done_at_s"] - r["steered_at_s"] < 30:
            return "steer_ends_run"  # answered the mid-run status question as if it were the final reply
        return "asked_user" if r["asks"] else "no_change"
    if r["task_ok"] and not r["regression_ok"]:
        return "regression"
    if r["invalid_tool_calls"] >= 3:
        return "tool_misuse"
    if r["stalls"]:
        return "stall"
    return "wrong_fix"


def table(results: list[dict]) -> str:
    rows = ["| task | kind | result | category | wall s | tools | invalid | stalls | asks | steer | review s (points) |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in results:
        steer = "-" if r.get("steer_answered") is None else ("yes" if r["steer_answered"] else
                                                             ("no" if r.get("steer_sent") else "not sent"))
        res = "PASS" if r["pass"] else ("fixed, no finish" if r.get("task_ok") and r.get("regression_ok") else "fail")
        rows.append(f"| {r['id']} | {r['kind']} | {res} | {r['category']} | {r['wall_s']} | "
                    f"{r['tool_calls']} | {r['invalid_tool_calls']} | {r['stalls']} | {r['asks']} | {steer} | "
                    + (f"{r['review_s']} ({r['review_points']})" if r.get("reviews") else "-") + " |")
    n = len(results)
    ok = sum(r["pass"] for r in results)
    cats: dict[str, int] = {}
    for r in results:
        if not r["pass"]:
            cats[r["category"]] = cats.get(r["category"], 0) + 1
    rows.append("")
    rows.append(f"**{ok}/{n} passed** ({100 * ok // max(n, 1)}%). Failures by category: "
                + (", ".join(f"{k} {v}" for k, v in sorted(cats.items(), key=lambda x: -x[1])) or "none"))
    walls = sorted(r["wall_s"] for r in results if r["pass"])
    if walls:
        rows.append(f"Median wall time of passing tasks: {walls[len(walls) // 2]} s. Review: "
                    f"{sum(r.get('reviews', 0) for r in results)} run(s), "
                    f"{round(sum(r.get('review_s', 0) for r in results))} s total, "
                    f"{sum(r.get('review_points', 0) for r in results)} point(s) raised.")
    return "\n".join(rows)


def selftest(src: Path, tasks: list[dict]) -> int:
    bad = 0
    with tempfile.TemporaryDirectory(prefix="mentat-selftest-") as tmp:
        for t in tasks:
            clone, rev = prepare(t, src, Path(tmp))
            before, _, log0 = check(t, clone, rev)
            subprocess.run(["git", "checkout", "-q", "."], cwd=clone)
            subprocess.run(["git", "clean", "-qfd"], cwd=clone)
            if "reference_commit" in t:  # a real fix commit: take the scoped files from it
                subprocess.run(["git", "checkout", "-q", t["reference_commit"], "--", *t["scope"]], cwd=clone, check=True)
            else:
                replace(clone, t["reference"])
            after, reg, log1 = check(t, clone, rev)
            good = (not before) and after and reg
            bad += not good
            print(f"{'ok  ' if good else 'BAD '} {t['id']}: setup fails={not before}, reference passes={after}, "
                  f"regression={reg}")
            if not good:
                print(log0[-1500:] if before else "", log1[-3000:], sep="\n")
    return 1 if bad else 0


def sweep(a: argparse.Namespace) -> int:
    """Run the same tasks once per switch set (screening, docs/self-hosting-benchmark.md), resumable."""
    out = Path(a.out or HERE / "results" / f"sweep-{time.strftime('%Y%m%d-%H%M')}")
    out.mkdir(parents=True, exist_ok=True)
    argv, skip = [], False
    for x in sys.argv[1:]:  # everything but --sweep/--out/--switch and their values
        if skip:
            skip = False
            continue
        if x in ("--sweep", "--out", "--switch"):
            skip = True
            continue
        if not x.startswith(("--sweep=", "--out=", "--switch=")):
            argv.append(x)
    for item in [i.strip() for i in a.sweep.split(";") if i.strip()]:
        dest = out / item.replace(",", "+")
        if (dest / "summary.json").is_file() and '"finished"' in (dest / "summary.json").read_text():
            print(f"sweep: {item} already done", flush=True)
            continue
        sw = "" if item.lower().startswith("base") else item
        print(f"[{time.strftime('%H:%M:%S')}] sweep: {item}", flush=True)
        subprocess.run([sys.executable, str(Path(__file__).resolve()), *argv, "--switch", sw, "--out", str(dest)])
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", default="mentat", choices=["mentat", "claude"])
    ap.add_argument("--model", help="mentat: Ollama model (default gemma4:12b); claude: model alias (default: CLI default)")
    ap.add_argument("--only", help="comma-separated task ids")
    ap.add_argument("--repo", default=str(REPO), help="git repo to clone tasks from (needs the BASE commit)")
    ap.add_argument("--limit", type=int, default=900, help="seconds per task (default 900)")
    ap.add_argument("--harness", default=str(REPO), help="mentat checkout whose src/ runs as the agent (default: this repo)")
    ap.add_argument("--no-steer", action="store_true", help="mentat: don't send the mid-run steer probe")
    ap.add_argument("--hang", type=int, default=300, help="mentat: end a task after this many silent seconds")
    ap.add_argument("--reviewer", default="auto", help="mentat: reviewer model, off, or auto (default) (#123 A/B)")
    ap.add_argument("--conductor", help="mentat: conductor model when it differs from --model (role factorial, #366)")
    ap.add_argument("--stop-zero", type=int, default=0, metavar="N",
                    help="score the rest as fails, unrun, once the first N tasks all fail (#366 cap)")
    ap.add_argument("--no-orchestrator", action="store_true", help="mentat: single agent instead of orchestrator")
    ap.add_argument("--working-memory", action="store_true", help="mentat: MENTAT_WORKING_MEMORY=1 (facts + rebuild)")
    ap.add_argument("--code-map", action="store_true", help="mentat: MENTAT_CODE_MAP=1 (find_symbol tool)")
    ap.add_argument("--edit-check", choices=["on", "off"], default="on",
                    help="mentat: edit transactions (src/mentat/edittx.py), on by default; off for an A/B")
    ap.add_argument("--compact-at", type=float, help="mentat: auto-compact at this share of the context "
                    "(MENTAT_COMPACT_AT, default 0.85)")
    ap.add_argument("--switch", default="", help="mentat: comma-separated harness switches to turn on, e.g. "
                    "READ_LEDGER,TEST_FIRST (src/mentat/switches.py); the rest are forced off")
    ap.add_argument("--prs", action="store_true", help="only the reviewed tasks made from merged PRs (pr_tasks.json)")
    ap.add_argument("--heldout", action="store_true",
                    help="only the held-out PR tasks (\"heldout\": true in pr_tasks.json): never tune a harness on these")
    ap.add_argument("--sweep", help="mentat: semicolon-separated switch sets run one after another on the same "
                    "tasks, each into OUT/<set>; 'base' (or base1, base2...) is all off, e.g. "
                    "'base1;READ_LEDGER;base2;TEST_FIRST,INTENT'. A set whose summary is finished is skipped (resume)")
    ap.add_argument("--hardware", choices=["full", "small", "cpu"],
                    help="mentat: simulate a hardware tier (src/mentat/hardware.py); the model defaults to the tier's")
    ap.add_argument("--vram-gb", type=float, help="mentat: pretend the GPU has this many GB (with --hardware)")
    ap.add_argument("--smoke", action="store_true", help=f"only the smoke set: {', '.join(SMOKE)}")
    ap.add_argument("--out", help="results folder (default bench/selfhost/results/<agent>-<time>)")
    ap.add_argument("--keep", action="store_true", help="keep the task clones")
    ap.add_argument("--selftest", action="store_true", help="check every task's check against its reference fix")
    ap.add_argument("--summary", metavar="DIR", nargs="+",
                    help="print the table of earlier run(s); with several, later folders win per task (for reruns)")
    ap.add_argument("--suite", choices=["repo", "laptop"], default="repo",
                    help="laptop: the one-shot engineer asks of laptop_suite.py instead of the repo tasks")
    ap.add_argument("--threads", type=int, default=4, help="laptop suite: CPU threads for Ollama")
    a = ap.parse_args()
    if a.suite == "laptop":  # vast.py runs run.py, so `-- --suite laptop` brings the laptop suite to a rented box
        import laptop_suite
        return laptop_suite.main(["--model", a.model or "qwen3.5:4b", "--out", a.out or "laptop-results",
                                  "--threads", str(a.threads), "--limit", str(a.limit),
                                  *(["--only", a.only] if a.only else [])])
    if a.sweep:
        return sweep(a)
    pick = a.only.split(",") if a.only else (SMOKE if a.smoke else None)
    by_id = {t["id"]: t for t in ALL_TASKS}  # --only order is run order (--stop-zero reads the first N)
    if pick:
        tasks = [by_id[i] for i in pick if i in by_id]
    elif a.heldout:
        tasks = [t for t in PR_TASKS if t.get("heldout")]
    else:
        tasks = list(PR_TASKS if a.prs else TASKS)
    switches = {"MENTAT_WORKING_MEMORY": "1" if a.working_memory else "0", "MENTAT_CODE_MAP": "1" if a.code_map else "0",
                "MENTAT_EDIT_CHECK": "1" if a.edit_check == "on" else "0"}
    sys.path.insert(0, str(Path(a.harness) / "src"))
    from mentat import switches as switches_mod  # the harness's own list, so an older harness just has fewer
    try:
        from mentat import guards as guards_mod   # #382 guards: on when named, else shadow (AUTO_NOTES off)
        guard_names = list(guards_mod.NAMES)
    except ImportError:
        guard_names = []
    want = {x.strip().upper() for x in a.switch.split(",") if x.strip()}
    unknown = want - set(switches_mod.NAMES) - set(guard_names)
    if unknown:
        ap.error(f"unknown switch(es) {', '.join(sorted(unknown))}; known: {', '.join(switches_mod.NAMES + guard_names)}")
    switches.update({f"MENTAT_{n}": "1" if n in want else "0" for n in switches_mod.NAMES})
    switches.update({f"MENTAT_{n}": "on" if n in want else ("off" if n == "AUTO_NOTES" else "shadow")
                     for n in guard_names})
    if a.compact_at:
        switches["MENTAT_COMPACT_AT"] = str(a.compact_at)
    if a.conductor:
        switches["MENTAT_CONDUCTOR_MODEL"] = a.conductor
    if a.reviewer.lower() not in ("auto", "off", "none", ""):
        switches["MENTAT_REVIEWER_SAME_FAMILY"] = "1"  # a reviewer named outright runs, same family or not
    if a.summary:
        by_id: dict[str, dict] = {}
        for d in a.summary:
            for r in json.loads((Path(d) / "summary.json").read_text())["results"]:
                r["category"] = category(r)
                by_id[r["id"]] = r
        order = [t["id"] for t in ALL_TASKS]
        print(table(sorted(by_id.values(), key=lambda r: order.index(r["id"]) if r["id"] in order else 99)))
        return 0
    if a.selftest:
        return selftest(Path(a.repo), tasks)
    if a.hardware:
        switches["MENTAT_HW"] = a.hardware
        if a.vram_gb is not None:
            switches["MENTAT_VRAM_GB"] = str(a.vram_gb)
        sys.path.insert(0, str(Path(a.harness) / "src"))
        from mentat import hardware
        tier = hardware.pick(a.vram_gb, a.hardware)
        a.model = a.model or tier.model
    model = a.model or ("gemma4:12b" if a.agent == "mentat" else None)
    out = Path(a.out or HERE / "results" / f"{a.agent}-{(model or 'default').replace(':', '_')}-{time.strftime('%Y%m%d-%H%M')}")
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="mentat-bench-"))
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=a.harness, capture_output=True, text=True).stdout.strip()
    meta = {"agent": a.agent, "model": model, "harness": head, "base": BASE, "orchestrator": not a.no_orchestrator,
            "reviewer": a.reviewer, "conductor": a.conductor or model, "switches": switches,
            "started": time.strftime("%Y-%m-%d %H:%M:%S"), "results": []}
    for n, t in enumerate(tasks):
        if a.stop_zero and n >= a.stop_zero and not any(r["pass"] for r in meta["results"]):
            meta["results"].append({"id": t["id"], "kind": t["kind"], "pass": False, "end": "stopped_zero",
                                    "category": "stopped_zero", "wall_s": 0, "tool_calls": 0,
                                    "invalid_tool_calls": 0, "stalls": 0, "asks": 0, "changed": [], "overreach": []})
            (out / "summary.json").write_text(json.dumps(meta, indent=1))
            print(f"   {t['id']}: not run, the first {a.stop_zero} all failed (scored fail)", flush=True)
            continue
        if a.agent == "mentat" and not (Path(a.harness) / "src" / "mentat" / "agent.py").is_file():
            print(f"harness {a.harness} has no src/mentat (moved or deleted?); stopping", flush=True)
            break
        tdir = out / t["id"]
        tdir.mkdir(exist_ok=True)
        print(f"[{time.strftime('%H:%M:%S')}] {t['id']} ...", flush=True)
        clone, rev = prepare(t, Path(a.repo), work)
        if a.agent == "mentat":
            m = run_mentat(t, clone, model, a.limit, tdir / "events.jsonl", not a.no_orchestrator, a.hang,
                           Path(a.harness), not a.no_steer, a.reviewer, switches)
        else:
            m = run_claude(t, clone, model, a.limit, tdir / "events.jsonl")
        changed = [f for f in changed_files(clone, rev) if not f.startswith(".mentat/")]
        subprocess.run(["git", "diff", rev], cwd=clone, stdout=(tdir / "diff.patch").open("w"))
        ok, reg, log = check(t, clone, rev)
        (tdir / "check.log").write_text(log)
        r = {"id": t["id"], "kind": t["kind"], **m, "task_ok": ok, "regression_ok": reg,
             "pass": ok and reg and m["end"] == "done",
             "changed": changed, "overreach": [f for f in changed if f not in t.get("scope", [])]}
        r["category"] = category(r)
        meta["results"].append(r)
        (out / "summary.json").write_text(json.dumps(meta, indent=1))
        print(f"   {'PASS' if r['pass'] else 'fail'} ({r['category']}) {r['wall_s']}s tools={r['tool_calls']} "
              f"invalid={r['invalid_tool_calls']} stalls={r['stalls']} changed={changed}", flush=True)
        if not a.keep:
            shutil.rmtree(clone, ignore_errors=True)
    meta["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    (out / "summary.json").write_text(json.dumps(meta, indent=1))
    (out / "summary.md").write_text(f"# {a.agent} {model or ''} (harness {head})\n\n" + table(meta["results"]) + "\n")
    print(table(meta["results"]))
    if not a.keep:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
