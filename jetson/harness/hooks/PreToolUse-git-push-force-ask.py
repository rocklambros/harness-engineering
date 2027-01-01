#!/usr/bin/env python3
"""
Hook: PreToolUse-git-push-force-ask
Event: PreToolUse
Purpose: Ask for confirmation on git push --force, -f, and --force-with-lease.

Threat: foundation/02-architectural-principles.md Principle 3 (reversibility-
        weighted risk). A force-push overwrites remote history. Local branch
        protection can roll it back if reflog or backups exist, but the
        operation crosses a trust boundary into the shared GitHub remote,
        which the harness treats as out-of-band reversibility.

        Also foundation/01-threat-model.md Asset #1 (source code integrity).
        The most common harness-fault scenario for source-code integrity is
        an automated push of stale or wrong history.

Decision: Operationally, the operator (Rock) is the sole contributor on
          several public repos with branch protection that requires PRs to
          merge to main. The legitimate workflow includes admin-bypass
          pushes (git push --force, git push --force-with-lease) directly
          to main when there is no reviewer. The original posture was deny
          (post-launch revision 2026-05-12 converts deny to ask). The
          conversion preserves the deterministic floor through hook-
          mediated ask: every force-push invocation by the model fires
          this hook and gets an interactive prompt. The operator confirms
          per invocation rather than removing the rule for the session.

          Covered, anywhere in the command line and after any git global
          option (widened December 31, 2026, when anchored patterns were
          found to miss most of these):
          - git push --force, and --force-with-lease with or without =<ref>
          - git push -f, alone or bundled (-uf)
          - git push origin +<refspec>
          - git push --mirror
          - any of these after && ; | or a newline, inside $(...) or
            backticks, and as the script of bash -c or eval

          Not covered: a push built from a variable, a git alias, a script
          file, or a forced refspec in git config.

          --force-with-lease is included because the lease check protects
          only against losing intermediate commits. An unauthorized push
          of new history still happens, and the asymmetry between local
          intent and remote outcome is the same. The operator still gets
          asked.

Out of scope: Operator-initiated force-push from the terminal (outside
              Claude Code) is not governed by this hook. The hook fires
              on tool calls the model proposes during a session. Terminal-
              direct invocations pass through normally.

Verify (allow):
    echo '{"tool_name":"Bash","tool_input":{"command":"git push origin main"}}' | \\
        python3 PreToolUse-git-push-force-ask.py
    # exit 0, empty stdout

Verify (ask, --force):
    echo '{"tool_name":"Bash","tool_input":{"command":"git push --force origin main"}}' | \\
        python3 PreToolUse-git-push-force-ask.py
    # exit 0, stdout: permissionDecision=ask

Verify (ask, -f):
    echo '{"tool_name":"Bash","tool_input":{"command":"git push -f origin main"}}' | \\
        python3 PreToolUse-git-push-force-ask.py
    # exit 0, stdout: permissionDecision=ask

Verify (ask, --force-with-lease):
    echo '{"tool_name":"Bash","tool_input":{"command":"git push --force-with-lease origin main"}}' | \\
        python3 PreToolUse-git-push-force-ask.py
    # exit 0, stdout: permissionDecision=ask

Owner: harness-engineering (Post-launch revision, 2026-05-12. Originally
       bash-deny-git-push-force deny rule from Phase 3, 2026-05-11.)
"""
import json
import re
import shlex
import sys

SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
# git accepts global options before the subcommand; these take a value.
GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
# -f alone or bundled (-uf). The class before f leaves out o, because the
# rest of an -o bundle is a push-option value.
SHORT_FORCE = re.compile(r"^-[a-np-zA-Z]*f")
HEREDOC = re.compile(
    r"<<-?[ \t]*(['\"]?)([A-Za-z_]\w*)\1([^\n]*)\n(.*?)(?:\n[ \t]*\2[ \t]*(?=\n|$)|\Z)",
    re.DOTALL,
)
SHELL_WORD = re.compile(r"(?:^|[\s/|;&])(?:sh|bash|zsh|dash|ksh|ssh)(?:\s|$)")
MAX_DEPTH = 5


def drop_heredoc_bodies(cmd: str) -> str:
    """Remove heredoc text that is data, so a document about git passes."""

    def repl(m: "re.Match") -> str:
        line_start = cmd.rfind("\n", 0, m.start()) + 1
        line = cmd[line_start : m.start()] + " " + m.group(3)
        return m.group(0) if SHELL_WORD.search(line) else " " + m.group(3)

    return HEREDOC.sub(repl, cmd)


def segments(cmd: str) -> list:
    """Split a command line into simple commands, each a list of words."""
    text = cmd.replace("\\\n", " ")
    lex = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        words = list(lex)
    except ValueError:
        # Unbalanced quotes, such as an apostrophe in a comment. Split the
        # raw text instead: a false ask is cheaper than a missed push.
        return [
            [w.strip("'\"") for w in part.split()] for part in re.split(r"[;&|()\n]", text)
        ]
    out, cur = [], []
    for w in words:
        if w and set(w) <= set(";&|()<>\n") and (set(w) & set(";|()\n") or set(w) == {"&"}):
            out.append(cur)
            cur = []
        else:
            cur.append(w)
    out.append(cur)
    return out


def substitutions(cmd: str) -> list:
    """Bodies of $(...) and `...` that the shell would run."""
    bodies, i, n = [], 0, len(cmd)
    single = double = False
    while i < n:
        c = cmd[i]
        if c == "\\" and not single:
            i += 2
            continue
        if c == "'" and not double:
            single = not single
        elif c == '"' and not single:
            double = not double
        elif not single and cmd.startswith("$(", i):
            depth, j = 1, i + 2
            while j < n and depth:
                depth += {"(": 1, ")": -1}.get(cmd[j], 0)
                j += 1
            bodies.append(cmd[i + 2 : j - 1 if not depth else j])
            i = j
            continue
        elif not single and c == "`":
            j = cmd.find("`", i + 1)
            j = n if j < 0 else j
            bodies.append(cmd[i + 1 : j])
            i = j + 1
            continue
        i += 1
    return bodies


def is_forced_push(words: list) -> bool:
    for i, w in enumerate(words):
        if w.rsplit("/", 1)[-1] != "git":
            continue
        j = i + 1
        while j < len(words) and words[j].startswith("-"):
            j += 2 if words[j] in GIT_VALUE_OPTS else 1
        if j >= len(words) or words[j] != "push":
            continue
        for arg in words[j + 1 :]:
            # startswith covers --force-with-lease, its =<ref> form, and the
            # unambiguous abbreviations git accepts. --mirror force-updates
            # every ref. A leading + forces that one refspec.
            if (
                arg.startswith(("--force", "--mirror"))
                or SHORT_FORCE.match(arg)
                or (arg.startswith("+") and len(arg) > 1)
            ):
                return True
    return False


def matches_force_push(cmd: str, depth: int = 0) -> bool:
    if depth > MAX_DEPTH or "push" not in cmd:
        return False
    cmd = drop_heredoc_bodies(cmd)
    for words in segments(cmd):
        if is_forced_push(words):
            return True
        names = [w.rsplit("/", 1)[-1] for w in words]
        for i, w in enumerate(words):
            # bash -c '<script>' and eval '<script>' run their argument.
            runs_script = (
                i > 0
                and re.match(r"^-[a-z]*c$", words[i - 1])
                and SHELLS.intersection(names[:i])
            ) or "eval" in names[:i]
            if runs_script and matches_force_push(w, depth + 1):
                return True
    return any(matches_force_push(body, depth + 1) for body in substitutions(cmd))


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError as exc:
        sys.stderr.write(
            f"PreToolUse-git-push-force-ask: payload is not JSON ({exc}). Blocked per AP.8.\n"
        )
        return 2
    if data.get("tool_name") != "Bash":
        return 0
    cmd = (data.get("tool_input", {}) or {}).get("command", "")
    if not cmd or not matches_force_push(cmd):
        return 0
    out = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": (
                "git push force variant detected. The harness asks for "
                "confirmation on model-proposed force-push to give the "
                "operator a chance to confirm intent (Principle 3 "
                "reversibility, foundation/01 Asset #1 source code "
                "integrity). The operator's terminal-direct invocations "
                "are out of scope. Confirm or deny."
            ),
        }
    }
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001  fail closed per AP.8
        sys.stderr.write(
            f"PreToolUse-git-push-force-ask failed: {exc!r}. Blocked per AP.8.\n"
        )
        sys.exit(2)
