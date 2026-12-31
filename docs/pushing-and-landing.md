# Pushing and landing

How pushes are tested, how a PR lands, and what the dev server does after. CLAUDE.md keeps the rules; this is the detail.

- **Pushing from a worktree no longer breaks the pre-push suite.** Git exports an absolute
  `GIT_DIR` into hooks when you push from a worktree; tests that build throwaway repos in
  `tmp_path` inherited it (`GIT_DIR` beats `cwd`) and died with `git add .` exit-128.
  `.lefthook/scripts/hook-noninteractive.sh` now unsets `GIT_DIR`/`GIT_WORK_TREE`, so the
  `env -u GIT_DIR -u GIT_WORK_TREE` workaround is no longer needed. Still scrub the env if you
  invoke pytest yourself from a context that already has `GIT_DIR` set (e.g. nested in a hook),
  because the server's own git helpers pass the ambient environment through.
- **Pre-push runs only the tests nearest your commits, closest first.** `select_pytest_targets.py`
  walks the import graph (string constants included, so `import_module("loregarden.x")` counts)
  and pytest runs the tests within two imports of a changed module, plus those that read the
  package's source or name a changed file; jest runs `--changedSince`. A landing
  (`LOREGARDEN_TESTS_BASE`) runs the same nearest tests, capped at `LOREGARDEN_LAND_TEST_FILES`
  (default 300), since its tree's PR still runs CI's full suite in the merge queue. A hook or repo script (`.lefthook/scripts/`,
  `scripts/`) selects the tests that name it, or name a script that runs or imports it. A push
  never runs the full server suite: it runs at most `LOREGARDEN_PUSH_TEST_FILES` (default 40)
  files, closest first, and a change it cannot map (`conftest.py`, `pyproject.toml`, anything
  outside `server/`/`client/`) or that reaches nothing runs what the rest of the diff reaches, or
  an even sample, and a landing does the same within its own cap. CI and the merge queue run
  everything before anything lands, so a green push *predicts* CI rather than proving it. Each
  push prints its time against `LOREGARDEN_PUSH_BUDGET_SECONDS` (default 300) and logs it, with
  any full-suite reason; `.lefthook/scripts/push_run_log.py report --repo .` gives the 7-day
  median and fallback count. A hook pytest run, push or landing, that passes
  `LOREGARDEN_TEST_WALL_LIMIT_SECONDS` (default 1800) goes on while its tests keep finishing, and
  the app says the limit was extended; once none has finished for `LOREGARDEN_TEST_STALL_SECONDS`
  (default 600) it is stopped and fails, naming the slowest files and the tests still running
  (`wall_limit.py`). Test files that passed on the same committed tree in the last day,
  by hand or in an earlier push, are not run again (`pass_receipt.py`), so commit before the run
  you want to count. `LOREGARDEN_FULL_TESTS=1` on a push of server code is refused, because the full suite does
  not fit that limit; to test more, run the area's files under `capacity-run.sh`, then push.
  `LOREGARDEN_TESTS_BASE=<ref>` asks what a given range would run.

- **Land a PR through the merge queue, not `gh pr merge`.** `loregarden_enqueue_merge
  pr_number=<n> workspace_slug=loregarden` merges it onto main's tip, waits for the required
  checks on that result, refuses it if any other check fails there, and lands it, so nobody
  updates a stale branch by hand. A `PreToolUse` hook
  (`.claude/hooks/pr_merge_queue_precheck.py`) refuses `gh pr merge` and names the call.
  The queue pushes its staged commit onto the PR's branch, and adopts any push you make there.
  To wait for it, run `./scripts/loregarden-cli.sh merge-queue wait <entry-id>` in the
  background: exit 0 merged, 1 stopped (reason printed), 75 no verdict (its deadline passed, or
  the server that runs the queue stopped answering). Do not write a polling loop.
  A repository that commits `.loregarden/merge-checks.yaml` is judged by those checks, run on
  this machine, instead of GitHub's: see *Landing without GitHub Actions* in `docs/workspaces.md`.
  What lands, the dev server then runs: on each CI poll tick it fast-forwards its own checkout
  onto main and reloads when `server/` changed, once no agent work is in flight
  (`services/follow_main.py`). A checkout on another branch, with local commits on main, or
  with uncommitted changes to a landed file is left alone and reported by `loregarden_doctor`
  (`server_follows_main`). `LOREGARDEN_FOLLOW_MAIN=0` pins the server to what you checked out.
