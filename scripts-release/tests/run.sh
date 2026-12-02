#!/usr/bin/env bash
set -euo pipefail

# Runs every scripts-release test, discovered by glob: the python unittest
# modules test_*.py (stdlib only; the version tests make throwaway git repos
# with git init) and the shell tests test_*.sh (aws and gh stubbed from
# tests/stubs on PATH). No network.
#   scripts-release/tests/run.sh            every test, in parallel (below)
#   scripts-release/tests/run.sh [ARGS]     python only, one process: ARGS go to
#                                           unittest discover (-v, -k PATTERN)
#
# In parallel (ENG-2234, 2026-11-24): every python test class and every shell
# test runs as its own process, DS_TEST_JOBS at a time (default: the CPU count,
# at most 8). Most of the time is the merge-up tests, each of which builds its
# own throwaway repositories and runs merge-up.sh against them on one core;
# nothing they write is shared (each fixture is a temp dir of its own). A
# failing or erroring class prints its whole output after the summary.
#
# DS_SCRIPT_TESTS=skip (pr-checks sets it when a pull request touches nothing
# the release scripts read): the tests that run the scripts against throwaway
# repositories skip, the python ones that build a test_release_git.Fixture and
# every test_*.sh. The unit tests still run.
HERE=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
cd "$HERE"
# The merge-up switches a caller's shell or CI job may carry must not reach the
# tests: each test that wants one sets it itself (ENG-2234, ENG-2235).
unset DS_MERGE_UP_AUTOMATION MERGE_UP_SUMMARY DEFAULT_BRANCH
unset DS_MERGE_UP_AUTO_FINISH AUTO_FINISH_SUMMARY AUTO_FINISH_TRIES AUTO_FINISH_RETRY_SECONDS HINT_PR HINT_HEAD
# The bot finish's wait (ENG-2235, 2c): no test may inherit one; a test that waits sets its own.
unset MERGE_UP_FINISH_WAIT_SECONDS MERGE_UP_FINISH_POLL_SECONDS
tmp_files=()
cleanup() { [ "${#tmp_files[@]}" -eq 0 ] || rm -rf "${tmp_files[@]}"; }
trap cleanup EXIT
# Some tests run git as a person would (a plain merge, the commands a conflict
# PR's body gives), and git 2.53 and later refuse even `git merge --no-commit`
# without a committer identity. A developer machine has one in ~/.gitconfig, a
# CI runner has none. Give the run a fallback identity at the global-config
# level only, so every identity a test or script sets (environment, -c, repo
# config) still wins (ENG-2234, found on ds #631's first CI run, 2026-11-23).
if ! git config --get user.email >/dev/null 2>&1; then
  fallback_gitconfig=$(mktemp)
  tmp_files+=("$fallback_gitconfig")
  printf '[user]\n\tname = release-tests\n\temail = release-tests@example.invalid\n' > "$fallback_gitconfig"
  export GIT_CONFIG_GLOBAL="$fallback_gitconfig"
fi

# With arguments: the python tests in one process, as before, for a focused run.
if [ "$#" -gt 0 ]; then
  rc=0
  python3 -m unittest discover -s "$HERE" -t "$HERE" -p 'test_*.py' "$@" || rc=1
  if [ "$rc" = 0 ]; then echo "scripts-release tests: all passed"; else echo "scripts-release tests: FAILED"; fi
  exit $rc
fi

jobs="${DS_TEST_JOBS:-$(nproc 2>/dev/null || echo 2)}"
[ "$jobs" -le 8 ] || jobs=8
out=$(mktemp -d)
tmp_files+=("$out")

# The units: "py <module>.<Class>" per python test class, most tests first so the
# long classes start early, then "sh <file>" per shell test. A module that fails
# to import, or skips as a whole (test_gate under DS_GATE_TESTS=skip), is one
# "pm <module>" unit, run through discover, which reports that error or skip as
# usual (loading a skipping module by name raises instead).
python3 -I - "$HERE" > "$out/units" <<'PY'
import collections, sys, unittest
sys.path.insert(0, sys.argv[1])
suite = unittest.defaultTestLoader.discover(sys.argv[1], pattern='test_*.py', top_level_dir=sys.argv[1])
count = collections.Counter()

def walk(s):
    for t in s:
        if isinstance(t, unittest.TestSuite):
            yield from walk(t)
        else:
            yield t

for t in walk(suite):
    if type(t).__module__ == 'unittest.loader':
        count[('pm', t.id().rsplit('.', 1)[1])] += 1
    else:
        count[('py', f'{type(t).__module__}.{type(t).__qualname__}')] += 1
for (kind, unit), n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0][1])):
    print(kind, unit)
PY
for t in "$HERE"/test_*.sh; do
  [ -f "$t" ] && echo "sh $(basename "$t")" >> "$out/units"
done

# One unit: its output to $out/<unit>.log, its exit status to $out/<unit>.rc.
export HERE out
run_unit() {
  local kind="$1" unit="$2" rc=0
  if [ "$kind" = py ]; then
    python3 -m unittest "$unit" > "$out/$unit.log" 2>&1 || rc=$?
  elif [ "$kind" = pm ]; then
    python3 -m unittest discover -s "$HERE" -t "$HERE" -p "$unit.py" > "$out/$unit.log" 2>&1 || rc=$?
  elif [ "${DS_SCRIPT_TESTS:-}" = skip ]; then
    echo "skipped: DS_SCRIPT_TESTS=skip" > "$out/$unit.log"
  else
    bash "$HERE/$unit" > "$out/$unit.log" 2>&1 || rc=$?
  fi
  echo "$rc" > "$out/$unit.rc"
}
export -f run_unit
xargs -P "$jobs" -L 1 bash -c 'run_unit "$@"' _ < "$out/units"

# The summary: python counts summed from each unit's unittest footer.
rc=0
python3 -I - "$out" <<'PY' || rc=1
import os, re, sys
out = sys.argv[1]
units = [l.split(' ', 1) for l in open(os.path.join(out, 'units')).read().splitlines() if l]
ran = skipped = 0
failed = []
for kind, unit in units:
    log = open(os.path.join(out, unit + '.log'), errors='replace').read()
    status = open(os.path.join(out, unit + '.rc')).read().strip()
    if kind in ('py', 'pm'):
        m = re.search(r'^Ran (\d+) tests?', log, re.M)
        ran += int(m.group(1)) if m else 0
        s = re.search(r'skipped=(\d+)', log)
        skipped += int(s.group(1)) if s else 0
    if status != '0':
        failed.append((kind, unit, log))
shells = [u for k, u in units if k == 'sh']
print(f'python: {ran} tests in {sum(1 for k, _ in units if k != "sh")} units, {skipped} skipped; shell: {len(shells)} files')
for kind, unit, log in failed:
    print(f'\n======== FAILED: {unit}\n{log}')
if failed:
    print('failed: ' + ', '.join(u for _, u, _ in failed))
    sys.exit(1)
PY
if [ "$rc" = 0 ]; then echo "scripts-release tests: all passed"; else echo "scripts-release tests: FAILED"; fi
exit $rc
