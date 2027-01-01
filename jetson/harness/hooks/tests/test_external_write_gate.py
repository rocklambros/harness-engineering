#!/usr/bin/env python3
"""Verification matrix for PreToolUse-external-write-gate.py.

Run from the repo root with the hook path as the only argument:
    python3 -I mac/harness/hooks/tests/test_external_write_gate.py \
        mac/harness/hooks/PreToolUse-external-write-gate.py

Each case pipes a PreToolUse payload through the hook as a subprocess. The
"allow" expectation means exit 0 with empty stdout (the hook stays silent
and the permission mode decides). The "ask" expectation means exit 0 with a
permissionDecision of ask on stdout. Cases are built from the running
account's home and, on macOS, the per-user temp directory from getconf, so
the same file passes on Mac and Jetson. Exit status is 0 when every case
matches.

Owner: harness-engineering (October 30, 2026)
"""

import json
import os
import re
import subprocess
import sys
import tempfile

HOOK = sys.argv[1]
HOME = os.path.abspath(os.path.expanduser("~"))
# A cwd with an underscore and a hyphen in it, because Claude Code rewrites
# both to hyphens when it names the project directory. The October 30, 2026
# regression was invisible to a test whose cwd was a single plain word.
CWD = os.path.join(HOME, "github_projects", "agent-control-standard")


def project_dir(path: str) -> str:
    """Claude Code's project-directory name for a working directory."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


DARWIN = sys.platform == "darwin"
TMPDIR = (
    (os.environ.get("TMPDIR", "").rstrip("/") + "/") if os.environ.get("TMPDIR") else ""
)
USER_TEMP = ""
if DARWIN:
    USER_TEMP = subprocess.run(
        ["getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True, check=False
    ).stdout.strip()

ALLOW = "allow"
ASK = "ask"

# (path, expectation, env overrides, platform-only or None)
CASES = [
    # inside cwd and managed stores
    (f"{CWD}/src/x.py", ALLOW, {}, None),
    (f"{HOME}/.claude/plans/foo.md", ALLOW, {}, None),
    (f"{HOME}/.claude/projects/{project_dir(CWD)}/memory/MEMORY.md", ALLOW, {}, None),
    (
        f"{HOME}/.claude/projects/{project_dir(CWD)}/memory/acs-intake-gate.md",
        ALLOW,
        {},
        None,
    ),
    # Operator decision, October 31, 2026: any project's memory, for cross-repo work.
    (
        f"{HOME}/.claude/projects/-Users-klambros-github-projects-cxbom/memory/MEMORY.md",
        ALLOW,
        {},
        None,
    ),
    (
        f"{HOME}/.claude/projects/-Some-other-project/memory/notes/deep.md",
        ALLOW,
        {},
        None,
    ),
    (
        f"{HOME}/.claude/projects/{CWD.replace(chr(47), chr(45))}/memory/MEMORY.md",
        ALLOW,
        {},
        None,
    ),
    # Markdown only, and memory/ only: a script or a stray file still asks.
    (f"{HOME}/.claude/projects/-Some-other-project/memory/run.sh", ASK, {}, None),
    (f"{HOME}/.claude/projects/-Some-other-project/memory/payload.py", ASK, {}, None),
    (f"{HOME}/.claude/projects/{project_dir(CWD)}/notes.txt", ASK, {}, None),
    (f"{HOME}/.claude/projects/{project_dir(CWD)}/memory", ASK, {}, None),
    (f"{HOME}/.claude/projects/-Some-other-project/transcript.jsonl", ASK, {}, None),
    # scratch roots, every spelling, with and without $TMPDIR
    ("/tmp/x.txt", ALLOW, {}, None),
    ("/tmp/claude-501/foo/scratchpad/x.txt", ALLOW, {}, None),
    ("/private/tmp/x.txt", ALLOW, {}, "darwin"),
    (f"{TMPDIR}x.txt" if TMPDIR else "/tmp/x2.txt", ALLOW, {}, "darwin"),
    (f"{TMPDIR}x.txt" if TMPDIR else "/tmp/x3.txt", ALLOW, {"TMPDIR": None}, "darwin"),
    (f"{USER_TEMP}x.txt", ALLOW, {"TMPDIR": None}, "darwin"),
    (f"/private{USER_TEMP}x.txt", ALLOW, {"TMPDIR": None}, "darwin"),
    # Executable-tree NAMES under a scratch root are ordinary directories and
    # must not gate. Regression for 2026-11-01: is_scratch_root called
    # _loads_or_runs_later with the full absolute realpath, so any ancestor
    # named scripts, hooks, rules, agents or skills asked, while the same path
    # without that segment passed silently. Nothing here deploys or CI-runs
    # out of a scratch root, and the standing requirement is that it never
    # prompts. The .github/workflows pair is included because that carve-out
    # is positional and must stay inert outside a repository.
    ("/tmp/s/scratchpad/rr/sec349/attack/scripts/x.py", ALLOW, {}, None),
    ("/tmp/s/scratchpad/hooks/f.py", ALLOW, {}, None),
    ("/tmp/s/scratchpad/rules/f.md", ALLOW, {}, None),
    ("/tmp/s/scratchpad/agents/f.md", ALLOW, {}, None),
    ("/tmp/s/scratchpad/skills/f.md", ALLOW, {}, None),
    ("/tmp/s/scratchpad/workflows/f.yml", ALLOW, {}, None),
    ("/tmp/s/.github/workflows/ci.yml", ALLOW, {}, None),
    ("/private/tmp/s/attack/scripts/x.py", ALLOW, {}, "darwin"),
    # pre-trust names and executable trees under a scratch root pass
    # (operator decision, December 16, 2026), the config root still asks
    ("/tmp/clone/.claude/settings.json", ALLOW, {}, None),
    ("/tmp/clone/.mcp.json", ALLOW, {}, None),
    ("/tmp/clone/CLAUDE.md", ALLOW, {}, None),
    ("/tmp/clone/claude.local.md", ALLOW, {}, None),
    ("/tmp/clone/.git/hooks/pre-commit", ALLOW, {}, None),
    ("/tmp/clone/scripts/run.py", ALLOW, {}, None),
    ("/tmp/cfg/hooks/x.py", ASK, {"CLAUDE_CONFIG_DIR": "/tmp/cfg"}, None),
    # all of /private is a scratch root except /private/etc, which /etc
    # resolves to on macOS
    ("/private/var/db/x.txt", ALLOW, {}, None),
    ("/private/var/log/x.txt", ALLOW, {}, None),
    ("/private/var/folders/zz/abc/0/com.example/x.txt", ALLOW, {}, None),
    ("/private/var/folders/zz/abc/C/x.txt", ALLOW, {}, None),
    ("/private/x.txt", ALLOW, {}, None),
    ("/private/var/tmp/x.txt", ALLOW, {}, None),
    ("/var/tmp/x.txt", ALLOW, {}, "darwin"),
    ("/var/tmp/x.txt", ASK, {}, "linux"),
    ("/private/etc/hosts", ASK, {}, None),
    ("/private/etc/sudoers.d/x", ASK, {}, None),
    ("/etc/hosts", ASK, {}, None),
    # unrelated locations and the user-level config
    (f"{HOME}/Documents/foo.txt", ASK, {}, None),
    (f"{HOME}/.claude/hooks/x.py", ASK, {}, None),
    (f"{HOME}/.claude/settings.json", ASK, {}, None),
    ("/usr/local/x.txt", ASK, {}, None),
    # a bad $TMPDIR must not widen the exemption
    ("/usr/local/x.txt", ASK, {"TMPDIR": "/"}, None),
    (f"{HOME}/Documents/foo.txt", ASK, {"TMPDIR": HOME}, None),
]


REPO = subprocess.run(
    ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True
).stdout.strip()


def _declared_in_scope(path: str) -> bool:
    # permissions.additionalDirectories declares a directory in scope, and the
    # gate honours that from 2026-11-01, so this repo's executable trees stop
    # asking once the operator lists the checkout. The Class 4 cases below
    # assert the opposite, so their premise is "a repo the operator has NOT
    # declared". Skip them when it has been declared, rather than assert a
    # verdict that depends on the host's settings.
    #
    # This is the third fixture on this branch family to read host state: row
    # 401 of the rm matrix encoded the operator's username, the registration
    # suite encoded the managed-gates install path, and this encoded the
    # in-scope list. A fixture naming an absolute path outside the repo, or
    # deriving one from the environment, is reading host state.
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")
    try:
        with open(os.path.join(config_dir, "settings.json"), encoding="utf-8") as handle:
            entries = (json.load(handle).get("permissions") or {}).get(
                "additionalDirectories"
            ) or []
    except (OSError, ValueError, AttributeError):
        return False
    real = os.path.realpath(path)
    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            continue
        root = os.path.realpath(os.path.expanduser(os.path.expandvars(entry.strip())))
        if real == root or real.startswith(root.rstrip(os.sep) + os.sep):
            return True
    return False


if REPO and not REPO.startswith(CWD) and not _declared_in_scope(REPO):
    CASES += [
        # Class 4: ordinary source in another repo passes, its executable trees ask
        (f"{REPO}/README.md", ALLOW, {}, None),
        (f"{REPO}/mac/harness/hooks/PreToolUse-external-write-gate.py", ASK, {}, None),
        (f"{REPO}/mac/harness/rules/bash-deny-rm-rf-root.md", ASK, {}, None),
        (f"{REPO}/scripts/deploy-harness.sh", ASK, {}, None),
        (f"{REPO}/.github/workflows/ci.yml", ASK, {}, None),
        (f"{REPO}/mac/harness/settings.json", ALLOW, {}, None),
    ]


def run_case(path, env_overrides, cwd=None):
    env = dict(os.environ)
    for k, v in env_overrides.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    payload = json.dumps(
        {"tool_name": "Write", "tool_input": {"file_path": path}, "cwd": cwd or CWD}
    )
    r = subprocess.run(
        [sys.executable, "-I", HOOK],
        input=payload,
        capture_output=True,
        text=True,
        env=env,
    )
    return r.returncode, r.stdout, r.stderr


def main() -> int:
    fails = 0
    skipped = 0
    for path, expect, env_overrides, platform in CASES:
        if platform and sys.platform != platform:
            skipped += 1
            continue
        code, out, err = run_case(path, env_overrides)
        if expect == ALLOW:
            ok = code == 0 and out == "" and err == ""
        else:
            ok = code == 0 and '"permissionDecision": "ask"' in out
        if not ok:
            fails += 1
        verdict = (
            "allow"
            if out == "" and code == 0
            else ("ask  " if "ask" in out else f"exit={code}")
        )
        print(
            f"{'ok  ' if ok else 'FAIL'} {verdict} {path.replace(HOME, '~')} {env_overrides or ''}"
        )
    # symlink spoof: a link under /tmp that points at /etc must still ask
    link = "/tmp/claude-gate-symlink-probe"
    try:
        if os.path.lexists(link):
            os.remove(link)
        os.symlink("/etc", link)
        code, out, _ = run_case(f"{link}/hosts", {})
        ok = code == 0 and '"permissionDecision": "ask"' in out
    finally:
        if os.path.lexists(link):
            os.remove(link)
    print(f"{'ok  ' if ok else 'FAIL'} symlink under /tmp pointing at /etc asks")
    fails += 0 if ok else 1
    # symlink inside the working directory pointing outside it must not carry the inside-cwd pass
    with tempfile.TemporaryDirectory() as td:
        os.symlink("/etc", os.path.join(td, "sshlink"))
        code, out, _ = run_case(f"{td}/sshlink/hosts", {}, cwd=td)
        ok = code == 0 and '"permissionDecision": "ask"' in out
        print(f"{'ok  ' if ok else 'FAIL'} in-cwd symlink to /etc asks")
        fails += 0 if ok else 1
        code, out, _ = run_case(f"{td}/plain.txt", {}, cwd=td)
        ok = code == 0 and out == ""
        print(f"{'ok  ' if ok else 'FAIL'} plain file in cwd allows")
        fails += 0 if ok else 1
    r = subprocess.run(
        [sys.executable, "-I", HOOK], input="not json", capture_output=True, text=True
    )
    ok = r.returncode == 2 and "Blocked per AP.8" in r.stderr
    print(f"{'ok  ' if ok else 'FAIL'} non-JSON payload exits 2")
    fails += 0 if ok else 1
    total = len(CASES) - skipped + 4
    print(
        f"\n{total - fails}/{total} cases as expected ({skipped} platform-specific cases skipped)"
    )
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
