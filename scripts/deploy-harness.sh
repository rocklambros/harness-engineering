#!/usr/bin/env bash
# Deploy the harness from the checked-out repo to the live host.
#
# Copies hook scripts byte-for-byte into ~/.claude/hooks/. Renders the
# platform settings template (substituting {{REPO_ROOT}}) and diffs the
# hooks block against the deployed ~/.claude/settings.json so the operator
# can apply the change manually. Gates already registered in root-owned
# managed settings are left out of that diff, since the user file must not
# carry them a second time. Records the checkout path in
# ~/.claude/harness-repo-root so the deployed session-start.sh can find
# scripts/drift-check.sh. Does NOT overwrite settings.json: the
# deployed copy typically carries operator personalizations (model
# selection, plugins, MCP servers, custom permission allows) that a
# wholesale overwrite would destroy.
#
# Usage:
#   scripts/deploy-harness.sh --platform jetson|mac|windows [--dry-run]
#
# Exit codes:
#   0  deploy completed cleanly (or dry-run succeeded)
#   1  deploy detected a problem the operator must resolve
#   2  script error (bad args, missing files, fail-closed per AP.8)
#
# Owner: harness-engineering, post-Phase 3 follow-up (May 20, 2026)

set -euo pipefail

PLATFORM=""
DRY_RUN=0

while (( $# > 0 )); do
  case "$1" in
    --platform)
      PLATFORM="${2:-}"
      shift 2
      ;;
    --platform=*)
      PLATFORM="${1#--platform=}"
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      sed -n '2,17p' "$0"
      exit 0
      ;;
    *)
      echo "ERROR: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

case "$PLATFORM" in
  jetson|mac|windows) ;;
  "")
    echo "ERROR: --platform is required (jetson|mac|windows)" >&2
    exit 2
    ;;
  *)
    echo "ERROR: --platform must be jetson, mac, or windows (got: $PLATFORM)" >&2
    exit 2
    ;;
esac

# Resolve repo root from the script's own location so the script works
# regardless of the operator's cwd at invocation time.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

SRC_HOOKS="$REPO_ROOT/$PLATFORM/harness/hooks"
SRC_TEMPLATE_CANDIDATES=(
  "$REPO_ROOT/$PLATFORM/harness/settings.json"
  "$REPO_ROOT/$PLATFORM/harness/settings.json.template"
)

# Pick the first settings source that exists. Mac uses settings.json, the
# reference build's source of truth; jetson and windows have only the
# .template. Until October 30, 2026 the order was reversed and the mac
# dry run compared the live hooks block against a stale template.
SRC_TEMPLATE=""
for candidate in "${SRC_TEMPLATE_CANDIDATES[@]}"; do
  if [[ -f "$candidate" ]]; then
    SRC_TEMPLATE="$candidate"
    break
  fi
done

DST_HOOKS="$HOME/.claude/hooks"
DEPLOYED_SETTINGS="$HOME/.claude/settings.json"

if [[ ! -d "$SRC_HOOKS" ]]; then
  echo "ERROR: source hooks dir not found: $SRC_HOOKS" >&2
  exit 2
fi
if [[ -z "$SRC_TEMPLATE" ]]; then
  echo "ERROR: no settings.json or settings.json.template found under $REPO_ROOT/$PLATFORM/harness/" >&2
  exit 2
fi

mkdir -p "$DST_HOOKS"

prefix="[deploy-harness:$PLATFORM]"
(( DRY_RUN )) && prefix="$prefix(dry-run)"
echo "$prefix repo: $REPO_ROOT"
echo "$prefix source hooks: $SRC_HOOKS"
echo "$prefix source settings: $SRC_TEMPLATE"
echo "$prefix deployed hooks: $DST_HOOKS"
echo "$prefix deployed settings: $DEPLOYED_SETTINGS"
echo ""

# --- Hook files: byte-for-byte deploy --------------------------------------

echo "=== Hook file deployment ==="
hooks_changed=0
shopt -s nullglob
for src in "$SRC_HOOKS"/*.sh "$SRC_HOOKS"/*.py; do
  base="$(basename "$src")"
  dst="$DST_HOOKS/$base"
  if [[ ! -f "$dst" ]] || ! cmp -s "$src" "$dst"; then
    if (( DRY_RUN )); then
      echo "  WOULD UPDATE: $base"
    else
      cp -p "$src" "$dst"
      chmod +x "$dst"
      echo "  updated: $base"
    fi
    hooks_changed=$((hooks_changed + 1))
  else
    echo "  unchanged: $base"
  fi
done
shopt -u nullglob
echo "Hook files changed: $hooks_changed"

# --- Repo root marker: lets deployed hooks find this checkout --------------

# session-start.sh runs from ~/.claude/hooks/, where its own location says
# nothing about the checkout. Without this marker it looked for
# scripts/drift-check.sh under $HOME and skipped the drift check on every
# session from May 20, 2026 on. The hook reads the same path.
echo ""
echo "=== Repo root marker ==="
REPO_ROOT_FILE="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/harness-repo-root"
if (( DRY_RUN )); then
  echo "  WOULD RECORD: $REPO_ROOT in $REPO_ROOT_FILE"
else
  mkdir -p "$(dirname "$REPO_ROOT_FILE")"
  printf '%s\n' "$REPO_ROOT" > "$REPO_ROOT_FILE"
  echo "  recorded: $REPO_ROOT in $REPO_ROOT_FILE"
fi

# --- Orphan check: deployed hooks not in source ----------------------------

echo ""
echo "=== Orphan hooks in $DST_HOOKS (deployed but not in $PLATFORM source) ==="
orphans=0
# The registration checker owns the list of hooks a host may carry on its own.
# Advising rm on one of those would remove a guard the operator chose to keep.
live_only="$(python3 -I - "$REPO_ROOT/scripts/check-hook-registrations.py" "$PLATFORM" <<'PY'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("chr", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
print("\n".join(sorted(mod.LIVE_ONLY_BY_PLATFORM.get(sys.argv[2], ()))))
PY
)"
shopt -s nullglob
for dst in "$DST_HOOKS"/*.sh "$DST_HOOKS"/*.py; do
  base="$(basename "$dst")"
  if [[ -f "$SRC_HOOKS/$base" ]]; then
    continue
  elif grep -Fxq -- "$base" <<< "$live_only"; then
    echo "  host-only, keep: $base"
  else
    echo "  ORPHAN: $base"
    orphans=$((orphans + 1))
  fi
done
shopt -u nullglob
if (( orphans == 0 )); then
  echo "  (no orphans)"
else
  echo ""
  echo "  Orphans are deployed hooks the $PLATFORM source no longer carries."
  echo "  Common cause: a prior install of a hook that was later removed"
  echo "  (e.g., MemPalace hooks on Jetson per the Memory layer divergence"
  echo "  in jetson/ARCHITECTURE.md). This script does NOT delete them."
  echo "  Review each one and remove manually if confirmed stale:"
  echo "    rm $DST_HOOKS/<filename>"
fi

# --- settings.json: diff-only (deliberately no auto-merge) -----------------

echo ""
echo "=== settings.json diff (template-substituted vs deployed) ==="

substituted="$(mktemp)"
# Trap cleanup of the tempfile on any exit path.
trap 'rm -f "$substituted"' EXIT

# The template references hooks at {{REPO_ROOT}}/harness/hooks/<name>, a path
# layout that fits adopting projects (where the harness is copied in at root)
# but not this build repo (where it lives at <platform>/harness/). Since the
# Hook file deployment step above already copies hook scripts into
# ~/.claude/hooks/, rewrite the placeholder to that deployed location so the
# substituted settings.json references files that actually exist on the host.
# The Mac reference settings.json uses ${CLAUDE_PROJECT_DIR}/<platform>/harness/hooks
# for the same files, so both placeholder families are rewritten. Leaving
# either one in place would register a path that exists only inside this
# checkout, and the four fail-closed hooks would then block every call.
sed -e "s|{{REPO_ROOT}}/harness/hooks|$HOME/.claude/hooks|g" \
    -e "s|\${CLAUDE_PROJECT_DIR}/$PLATFORM/harness/hooks|$HOME/.claude/hooks|g" \
    "$SRC_TEMPLATE" > "$substituted"

# Any remaining {{REPO_ROOT}} placeholder is unrelated to hook paths and
# probably an unhandled case in this script. Surface it loudly so the
# operator does not silently end up with a literal {{REPO_ROOT}} in their
# deployed settings. Documentation-only references inside _comment_*
# template keys are inert (the comments do not affect runtime) so we
# filter those out.
# Only a placeholder that sits in a hook path matters; prose in _comment_*
# and _documentation values is inert.
remaining="$(grep -nE '(\{\{REPO_ROOT\}\}|\$\{CLAUDE_PROJECT_DIR\})/[^"]*harness/hooks' "$substituted" || true)"
if [[ -n "$remaining" ]]; then
  echo "ERROR: placeholders remain in a command path after substitution:" >&2
  printf '%s\n' "$remaining" >&2
  echo "ERROR: a registration with a placeholder path cannot start, and the fail-closed hooks would block every call. Extend this script before deploying." >&2
  exit 2
fi

# Validate the substituted result is valid JSON before going further.
if ! python3 -c "import json,sys; json.load(open('$substituted'))" 2>/dev/null; then
  echo "ERROR: substituted template is not valid JSON: $SRC_TEMPLATE" >&2
  exit 2
fi

if [[ ! -f "$DEPLOYED_SETTINGS" ]]; then
  echo "  $DEPLOYED_SETTINGS does not exist yet."
  if (( DRY_RUN )); then
    echo "  WOULD INSTALL: cp $substituted $DEPLOYED_SETTINGS"
  else
    cp "$substituted" "$DEPLOYED_SETTINGS"
    echo "  installed fresh: $DEPLOYED_SETTINGS"
  fi
else
  # Compare only the hooks block since the template owns hook registrations.
  # Other top-level keys (permissions, model, env, plugins, mcpServers) may
  # carry operator personalizations the template should not touch.
  python3 -I - <<PY
import importlib.util, json, sys, difflib
with open("$substituted") as f:
    sub = json.load(f)
with open("$DEPLOYED_SETTINGS") as f:
    dep = json.load(f)
def events(h):
    # _documentation and _comment_* keys inside hooks are prose, not events.
    return {k: v for k, v in h.items() if not k.startswith("_")}

# A gate that root-owned managed settings already register belongs out of
# the user file, where it would run twice (operator decision, October 31,
# 2026). Strip those from the template side so the diff stops asking the
# operator to add them back. The registration checker owns the managed-file
# lookup, so load it rather than keep a second copy of that logic.
spec = importlib.util.spec_from_file_location(
    "chr", "$REPO_ROOT/scripts/check-hook-registrations.py")
chr_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chr_mod)
try:
    managed = chr_mod.managed_registrations()
except (OSError, json.JSONDecodeError) as exc:
    print(f"  ERROR: cannot read managed settings: {exc}", file=sys.stderr)
    sys.exit(2)
skipped = []
for event, groups in events(sub.get("hooks", {})).items():
    for group in groups:
        matcher = group.get("matcher") or "*"
        kept = []
        for entry in group.get("hooks", []):
            name = chr_mod.basename_of(entry)
            if (event, matcher, name) in managed:
                skipped.append(f"{name} on {event} ({matcher})")
            else:
                kept.append(entry)
        group["hooks"] = kept
    sub["hooks"][event] = [g for g in groups if g.get("hooks")]
    if not sub["hooks"][event]:
        del sub["hooks"][event]
if skipped:
    print(f"  managed settings in {chr_mod.MANAGED_DIR} own {len(skipped)} gate(s),")
    print("  left out of the user hooks block:")
    for s in skipped:
        print(f"    {s}")
# A documented host-only hook is not a difference to apply: pasting the
# template block over it would unregister the guard.
host_only = chr_mod.LIVE_ONLY_BY_PLATFORM.get("$PLATFORM", set())
kept_host_only = []
for event, groups in events(dep.get("hooks", {})).items():
    for group in groups:
        entries = group.get("hooks", [])
        kept = [e for e in entries if chr_mod.basename_of(e) not in host_only]
        if len(kept) != len(entries):
            kept_host_only += [
                f"{chr_mod.basename_of(e)} on {event}" for e in entries if e not in kept
            ]
            group["hooks"] = kept
    dep["hooks"][event] = [g for g in groups if g.get("hooks")]
    if not dep["hooks"][event]:
        del dep["hooks"][event]
if kept_host_only:
    print("  host-only hooks, left out of the diff. Keep them when editing:")
    for s in kept_host_only:
        print(f"    {s}")
sub_hooks = json.dumps(events(sub.get("hooks", {})), indent=2, sort_keys=True)
dep_hooks = json.dumps(events(dep.get("hooks", {})), indent=2, sort_keys=True)
if sub_hooks == dep_hooks:
    print("  hooks block: identical, deployed settings.json is up to date")
    sys.exit(0)
print("  hooks block: DIFFERS")
print("")
for line in difflib.unified_diff(
        dep_hooks.splitlines(),
        sub_hooks.splitlines(),
        fromfile="deployed:hooks",
        tofile="template:hooks (substituted)",
        lineterm=""):
    print("  " + line)
print("")
print("  This script does NOT modify $DEPLOYED_SETTINGS automatically.")
print("  Personal customizations elsewhere in that file (model, plugins,")
print("  MCP servers, custom Bash allows) would be lost in a wholesale")
print("  overwrite. Apply the hooks block change manually:")
print("    1. Open $DEPLOYED_SETTINGS")
print("    2. Replace the value of the top-level \"hooks\" key with the")
print("       block shown above as template:hooks, plus any host-only hooks")
print("    3. Re-run this script to confirm 'hooks block: identical'")
PY
fi

echo ""
if (( DRY_RUN )); then
  echo "=== Dry run complete ==="
else
  echo "=== Deploy complete ==="
fi
