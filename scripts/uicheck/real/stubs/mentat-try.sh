#!/usr/bin/env bash
# Stand-in for `mentat try ... --json` in the real VS Code check (MENTAT_TRY_CLI): answers from a fixed PR list
# and never installs anything. `try --list` -> two green PRs, the dev profile on main; `try REF` -> now on REF.
case "$2" in
  --list) echo '{"prs": [{"number": 482, "title": "Install git in WSL when missing; document git requirement", "ci": "pass"}, {"number": 479, "title": "Show workers as one compact line, with a step popover and a split-view transcript that wraps when long", "ci": "pass"}], "current": {"label": "main"}}' ;;
  main) echo '{"current": {"label": "main"}}' ;;
  *) echo "{\"current\": {\"label\": \"PR $2\", \"pr\": $2}}" ;;
esac
