# GitHub merge queue (not on yet)

The workflows "CI" (job `checks`) and "real-vscode" (job `real-vscode`) already run on the `merge_group` event, so
the required checks report on the queue's temporary branch (`gh-readonly-queue/main/...`). Without that trigger a
queue would wait forever. Nothing changes today: the queue is a branch-protection setting that is still off.

## What the queue needs (GitHub docs, checked Dec 19)
- Only **public repos owned by an organization** (or private ones on Enterprise Cloud). `reshdesu/mentat` is
  user-owned, so the setting does not exist there. Moving it to a free GitHub organization is the one-time step
  and only the owner can do it: Settings, General, Danger zone, "Transfer ownership" to a new org.
- After the transfer: re-check that branch protection (required checks `checks`, `real-vscode`, auto-merge, delete on
  merge) survived, update clone URLs (GitHub redirects the old ones), `gh` calls using `reshdesu/mentat`
  (scripts, workflows read `GITHUB_REPOSITORY`; `OWNER` in scripts/pr_size.py and tools/pr-stall-check.sh name the
  repo), the Vast/odin timers, and the Claude project's repo setting.
- Then Settings, Branches (or Rulesets), main: tick "Require merge queue", method squash, build concurrency 1-3,
  and set the status check timeout above the real-vscode time (about 15 min).

## What it replaces
Auto-merge plus "merge main in, re-run CI" by hand. The queue tests each PR on top of main plus the PRs ahead of it,
so a PR that would conflict or break with its neighbours fails in the queue, not on main. It does not stop textual
conflicts before queueing (see the conflict poller), and a queue run costs one CI + real-vscode per PR.
