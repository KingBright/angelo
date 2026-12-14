#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# One-step upstream sync, rebase, test, and status helper for KingBright/angelo fork.
# Usage:
#   /Users/jinliang/workspace/angelo/scripts/angelo/sync_upstream.sh [sync|test|status|push]
set -euo pipefail

REPO="/Users/jinliang/workspace/angelo"
BRANCH="feat/external-mcp-pro"
ANGELO_PY="/Applications/Angelo.app/Contents/Resources/5.3/python/bin/python3.13"
CMD="${1:-sync}"

enable_proxy_if_available() {
  if nc -z 127.0.0.1 8228 2>/dev/null; then
    export http_proxy="http://127.0.0.1:8228"
    export https_proxy="http://127.0.0.1:8228"
    echo "[proxy] Using local proxy 127.0.0.1:8228"
  fi
}

run_tests() {
  echo "[test] Running fork MCP Pro unit tests..."
  "$ANGELO_PY" -I "$REPO/tests/python/angelo_agent/test_fork_mcp_pro.py" -v
  echo "[test] Verifying stdio MCP initialize + tools/list (--allow-standalone --profile compact)..."
  ANGELO_ALLOW_CONFINED_EXTERNAL_PYTHON=1 "$ANGELO_PY" -I -c "
import json, subprocess, sys
p = subprocess.Popen(
    ['$ANGELO_PY', '-I', '$REPO/scripts/angelo/angelo_mcp.py',
     '--client', 'smoke-check', '--allow-standalone', '--profile', 'compact'],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
)
def rpc(obj):
    p.stdin.write(json.dumps(obj) + '\n'); p.stdin.flush()
    return json.loads(p.stdout.readline())
r1 = rpc({'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'smoke','version':'1.0'}}})
r2 = rpc({'jsonrpc':'2.0','id':2,'method':'tools/list','params':{}})
p.terminate()
assert r1['result']['capabilities']['tools']['listChanged'] is True
tools = r2['result']['tools']
print(f'[test] MCP smoke OK: listChanged=True, tools={len(tools)}')
assert len(tools) >= 20
"
}

cd "$REPO"

case "$CMD" in
  sync)
    enable_proxy_if_available
    if [ -n "$(git status --porcelain)" ]; then
      echo "[error] Working tree is dirty. Commit or stash changes before syncing." >&2
      exit 1
    fi
    echo "[sync] Fetching upstream/main..."
    git fetch upstream main --depth 20 --no-tags
    echo "[sync] Updating local main -> upstream/main..."
    git checkout main
    git merge --ff-only upstream/main || git reset --hard upstream/main
    echo "[sync] Rebasing $BRANCH onto main..."
    git checkout "$BRANCH"
    git rebase main
    run_tests
    echo "[sync] Pushing synced main & $BRANCH to origin..."
    git push origin main
    git push --force-with-lease origin "$BRANCH"
    echo "[done] Synced cleanly with upstream and pushed to origin/$BRANCH!"
    ;;
  test)
    run_tests
    ;;
  push)
    enable_proxy_if_available
    run_tests
    git push -u origin "$BRANCH"
    ;;
  status)
    echo "=== Git Branch & Remotes ==="
    git status -sb
    git remote -v
    echo "=== Recent Commits on $BRANCH ==="
    git log --oneline -n 6
    echo "=== Angelo App Binary ==="
    /Applications/Angelo.app/Contents/MacOS/Angelo --version | head -n 3
    ;;
  *)
    echo "Usage: $0 [sync|test|push|status]" >&2
    exit 2
    ;;
esac
