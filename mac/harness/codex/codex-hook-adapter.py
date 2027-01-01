#!/usr/bin/env python3
"""
codex-hook-adapter: run a harness hook, written for Claude Code, under Codex.

Version 1.1.0, owner Rock Lambros. January 1, 2027.

Usage, as a Codex hook command:
    codex-hook-adapter.py <path to the harness hook>

Why it exists. Two differences made registered hooks do nothing in Codex
(checked against 0.180.0 and https://developers.openai.com/codex/hooks):
  1. Codex does not support permissionDecision "ask". It records a failed
     hook and runs the command.
  2. A file edit arrives as tool_name "apply_patch" with the whole patch in
     tool_input.command. The harness hooks look for Write or Edit and a
     file_path, so they skip it.

What it does:
  - apply_patch: runs the hook once per file, as a Write or Edit payload with
    an absolute file_path and the added lines as content. A deletion, and the
    old path of a move, arrive as an Edit with no new text, so a hook that
    protects a path sees every path the patch touches.
  - Anything else: passes the payload through unchanged.
  - "ask" and "deny" both become exit 2 with the reason on stderr, which
    blocks the call before the tool runs and is feedback after it. Codex has
    no prompt to offer here, so an ask has to fail closed.
  - "allow" and silence become a silent exit 0.

Any failure to read the payload or run the hook exits 2.
"""

import json
import os
import re
import subprocess
import sys

SECTION = re.compile(r"^\*\*\* (Add|Update|Delete) File: (.+?)\s*$")
MOVE = re.compile(r"^\*\*\* Move to: (.+?)\s*$")
# Above the 45 second bound the semgrep hook sets on its own scan.
HOOK_TIMEOUT_SEC = 60


def patch_files(patch: str) -> list:
    """Return [kind, path, added text] for each file section of a patch."""
    files = []
    for line in patch.splitlines():
        section = SECTION.match(line)
        move = MOVE.match(line)
        if section:
            files.append([section.group(1), section.group(2), []])
        elif move and files:
            files.insert(-1, ["Delete", files[-1][1], []])
            files[-1][1] = move.group(1)
        elif line.startswith("+") and files:
            files[-1][2].append(line[1:])
    return [[kind, path, "\n".join(added)] for kind, path, added in files]


def payloads(data: dict) -> list:
    if data.get("tool_name") != "apply_patch":
        return [data]
    patch = (data.get("tool_input") or {}).get("command", "")
    files = patch_files(patch)
    if not files:
        raise ValueError("apply_patch payload names no file")
    cwd = data.get("cwd") or os.getcwd()
    out = []
    for kind, path, added in files:
        tool, key = ("Write", "content") if kind == "Add" else ("Edit", "new_string")
        tool_input = {"file_path": os.path.abspath(os.path.join(cwd, path)), key: added}
        out.append({**data, "tool_name": tool, "tool_input": tool_input})
    return out


def run_hook(hook: str, payload: dict) -> str:
    """Run the hook once. Return the reason to block, or an empty string."""
    runner = ["/bin/bash"] if hook.endswith(".sh") else [sys.executable, "-I"]
    p = subprocess.run(
        [*runner, hook],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=HOOK_TIMEOUT_SEC,
        check=False,
    )
    name = os.path.basename(hook)
    if p.returncode:
        return p.stderr.strip() or f"{name} exited {p.returncode} with no reason."
    if not p.stdout.strip():
        return ""
    result = json.loads(p.stdout).get("hookSpecificOutput", {})
    if result.get("permissionDecision") not in ("ask", "deny"):
        return ""
    reason = result.get("permissionDecisionReason") or f"{name} blocked this call."
    if result["permissionDecision"] == "ask":
        reason += " Codex cannot ask here, so this is blocked. Rock can run it in a terminal."
    return reason


def main() -> int:
    if len(sys.argv) != 2 or not os.path.isfile(sys.argv[1]):
        raise ValueError("expected the path of one harness hook")
    reasons = [run_hook(sys.argv[1], p) for p in payloads(json.load(sys.stdin))]
    reasons = [r for r in reasons if r]
    if not reasons:
        return 0
    sys.stderr.write("\n\n".join(reasons) + "\n")
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001  fail closed per AP.8
        sys.stderr.write(f"codex-hook-adapter failed: {exc!r}. Blocked per AP.8.\n")
        sys.exit(2)
