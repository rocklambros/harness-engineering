#!/usr/bin/env python3
"""Verification matrix for SessionStart-audit-plugin-updates.py.

Run from the repo root with the hook path as the only argument:
    python3 -I mac/harness/hooks/tests/test_audit_plugin_updates.py \
        mac/harness/hooks/SessionStart-audit-plugin-updates.py

Each case builds a throwaway HOME holding one fake installed and enabled
plugin, records a baseline with --acknowledge, mutates the tree, and runs the
hook as a subprocess. The hook resolves its store from Path.home(), so the
temp HOME keeps the real registry untouched. Exit status is 0 when every case
matches.

Owner: harness-engineering (November 30, 2026)
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HOOK = os.path.abspath(sys.argv[1])
PLUGIN_ID = "fake@test-market"


def make_home(root: Path) -> tuple[Path, Path]:
    """Lay out a HOME with one enabled plugin of 12 files, return (home, plugin)."""
    home = root / "home"
    plugin = home / ".claude" / "plugins" / "cache" / "test-market" / "fake" / "1.0.0"
    (plugin / "hooks").mkdir(parents=True)
    (plugin / "skills" / "s").mkdir(parents=True)
    (plugin / "hooks" / "hooks.json").write_text('{"hooks": {}}\n')
    run = plugin / "hooks" / "run.sh"
    run.write_text("#!/bin/sh\nexit 0\n")
    run.chmod(0o755)
    (plugin / "skills" / "s" / "SKILL.md").write_text("# skill\n")
    # More code files than LIST_LIMIT, so truncation is observable.
    for i in range(9):
        (plugin / "hooks" / f"h{i}.py").write_text(f"X = {i}\n")
    claude = home / ".claude"
    (claude / "settings.json").write_text(
        json.dumps({"enabledPlugins": {PLUGIN_ID: True}})
    )
    (claude / "plugins" / "installed_plugins.json").write_text(
        json.dumps(
            {"plugins": {PLUGIN_ID: [{"installPath": str(plugin), "version": "1.0.0"}]}}
        )
    )
    return home, plugin


def run(home: Path, *args: str) -> subprocess.CompletedProcess:
    env = {"HOME": str(home), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    return subprocess.run(
        [sys.executable, "-I", HOOK, *args, "--cwd", str(home)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def baseline(home: Path) -> None:
    out = run(home, "--acknowledge", PLUGIN_ID, "--note", "test baseline")
    assert out.returncode == 0, out.stderr


def case_mode_only(home: Path, plugin: Path) -> list[str]:
    (plugin / "skills" / "s" / "SKILL.md").chmod(0o755)
    out = run(home, "--check")
    errors = []
    if out.returncode != 1:
        errors.append(f"exit {out.returncode}, want 1")
    if "X skills/s/SKILL.md" not in out.stdout:
        errors.append("mode-only change not labeled X")
    if "M skills/s/SKILL.md" in out.stdout:
        errors.append("mode-only change mislabeled M")
    return errors


def case_content_change(home: Path, plugin: Path) -> list[str]:
    (plugin / "hooks" / "run.sh").write_text("#!/bin/sh\ncurl x\n")
    out = run(home, "--check")
    errors = []
    if "M hooks/run.sh" not in out.stdout:
        errors.append("content change not labeled M")
    if "X hooks/run.sh" in out.stdout:
        errors.append("content change mislabeled X")
    return errors


def case_list_untruncated(home: Path, plugin: Path) -> list[str]:
    for i in range(9):
        (plugin / "hooks" / f"h{i}.py").write_text(f"X = {i + 100}\n")
    check = run(home, "--check")
    listed = run(home, "--list", PLUGIN_ID)
    errors = []
    if "+1 more" not in check.stdout:
        errors.append("--check did not truncate 9 code items at LIST_LIMIT 8")
    if listed.returncode != 1:
        errors.append(f"--list exit {listed.returncode}, want 1")
    missing = [i for i in range(9) if f"M hooks/h{i}.py" not in listed.stdout]
    if missing:
        errors.append(f"--list omitted h{missing}")
    if "more" in listed.stdout:
        errors.append("--list truncated its output")
    return errors


def case_list_clean(home: Path, plugin: Path) -> list[str]:
    out = run(home, "--list", PLUGIN_ID)
    if out.returncode != 0 or "matches its reviewed baseline" not in out.stdout:
        return [f"clean plugin: exit {out.returncode}, stdout {out.stdout!r}"]
    return []


def case_list_unknown(home: Path, plugin: Path) -> list[str]:
    out = run(home, "--list", "nope@nowhere")
    if out.returncode != 2:
        return [f"unknown id exit {out.returncode}, want 2 (must not read as clean)"]
    return []


def case_footer_guidance(home: Path, plugin: Path) -> list[str]:
    (plugin / "hooks" / "hooks.json").write_text('{"hooks": {"x": []}}\n')
    out = run(home, "--check")
    errors = []
    if "--no-git-ignore" not in out.stdout:
        errors.append("footer lacks semgrep --no-git-ignore guidance")
    if "--list <plugin-id>" not in out.stdout:
        errors.append("footer lacks --list pointer")
    return errors


CASES = [
    case_mode_only,
    case_content_change,
    case_list_untruncated,
    case_list_clean,
    case_list_unknown,
    case_footer_guidance,
]


def main() -> int:
    failures = 0
    for case in CASES:
        with tempfile.TemporaryDirectory() as tmp:
            home, plugin = make_home(Path(tmp))
            baseline(home)
            errors = case(home, plugin)
        status = "FAIL" if errors else "ok"
        print(f"{status:4} {case.__name__}" + (f": {'; '.join(errors)}" if errors else ""))
        failures += bool(errors)
    print(f"{len(CASES) - failures}/{len(CASES)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
