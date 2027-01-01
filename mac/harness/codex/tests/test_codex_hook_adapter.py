#!/usr/bin/env python3
"""Verification matrix for codex-hook-adapter.py.

Run from the repo root:
    python3 -I mac/harness/codex/tests/test_codex_hook_adapter.py

Uses stub hooks for the adapter's own contract and the real supply-chain and
force-push hooks for the two decisions that matter. No command in a payload
is ever run. Exit status is 0 when every case matches.

Owner: harness-engineering (December 31, 2026)
"""

import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ADAPTER = os.path.join(ROOT, "codex", "codex-hook-adapter.py")
PUSH = os.path.join(ROOT, "hooks", "PreToolUse-git-push-force-ask.py")
SUPPLY = os.path.join(ROOT, "hooks", "PreToolUse-supply-chain-bash-checks.py")

# Reports every payload it receives and blocks, so the test can read them.
ECHO = "import sys\nsys.stderr.write(sys.stdin.read())\nsys.exit(2)\n"
CRASH = "raise SystemExit(1)\n"
ALLOW = (
    "import json\n"
    "print(json.dumps({'hookSpecificOutput': {'permissionDecision': 'allow'}}))\n"
)
PATCH = """*** Begin Patch
*** Add File: src/new.py
+import os
+*** Add File: not-a-section
*** Update File: old.py
*** Move to: moved.py
@@
-gone = 1
+kept = 2
*** Delete File: dead.py
*** Update File: /abs/x.sh
@@
+echo hi
*** End Patch
"""


def run(hook: str, payload, autonomous: str = "0") -> subprocess.CompletedProcess:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        [sys.executable, "-I", ADAPTER, hook],
        input=text,
        capture_output=True,
        text=True,
        env={**os.environ, "HARNESS_AUTONOMOUS_MODE": autonomous},
        check=False,
    )


def bash(cmd: str) -> dict:
    return {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": "/w"}


def patch(text: str) -> dict:
    return {"tool_name": "apply_patch", "tool_input": {"command": text}, "cwd": "/w"}


def main() -> int:
    results = []

    def check(name: str, ok: bool) -> None:
        results.append(ok)
        if not ok:
            print(f"FAIL {name}")

    with tempfile.TemporaryDirectory() as tmp:
        stubs = {}
        for name, body in (("echo", ECHO), ("crash", CRASH), ("allow", ALLOW)):
            stubs[name] = os.path.join(tmp, f"{name}.py")
            with open(stubs[name], "w", encoding="utf-8") as f:
                f.write(body)

        p = run(stubs["echo"], patch(PATCH))
        seen = [json.loads(line) for line in p.stderr.split("\n\n")]
        check("patch blocks", p.returncode == 2)
        check(
            "patch is split per file, with deletions and both ends of a move",
            [(s["tool_name"], s["tool_input"]) for s in seen]
            == [
                (
                    "Write",
                    {
                        "file_path": "/w/src/new.py",
                        "content": "import os\n*** Add File: not-a-section",
                    },
                ),
                ("Edit", {"file_path": "/w/old.py", "new_string": ""}),
                ("Edit", {"file_path": "/w/moved.py", "new_string": "kept = 2"}),
                ("Edit", {"file_path": "/w/dead.py", "new_string": ""}),
                ("Edit", {"file_path": "/abs/x.sh", "new_string": "echo hi"}),
            ],
        )
        only_delete = "*** Begin Patch\n*** Delete File: a\n*** End Patch"
        check("deletion is judged", run(stubs["echo"], patch(only_delete)).returncode == 2)
        check("unreadable patch blocks", run(stubs["allow"], patch("junk")).returncode == 2)
        check("crashing hook blocks", run(stubs["crash"], bash("ls")).returncode == 2)
        check("bad payload blocks", run(stubs["allow"], "not json").returncode == 2)
        check("missing hook blocks", run("/nonexistent", bash("ls")).returncode == 2)
        p = run(stubs["allow"], bash("ls"))
        check("allow is a silent pass", (p.returncode, p.stdout) == (0, ""))

    p = run(PUSH, bash("git push -u origin x --force"))
    check("forced push blocks", p.returncode == 2 and "terminal" in p.stderr)
    check("plain push passes", run(PUSH, bash("git push origin main")).returncode == 0)
    check("unpinned install blocks", run(SUPPLY, bash("pip install x")).returncode == 2)
    check("pinned install passes", run(SUPPLY, bash("pip install x==1")).returncode == 0)

    print(f"{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
