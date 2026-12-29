# Setting up another workspace

**Registering one, and making its repository runnable, are two MCP tools.**
`loregarden_create_workspace` records the slug, name and `repo_path` and writes
nothing on disk; `loregarden_bootstrap_workspace` then creates the repository at
that path on `main` with its first commit, installs both blocks below, and
activates the hooks — reporting each step as done now, already done, skipped or
failed, so running it twice changes nothing and says so. Add
`create_github=true github_account=<account>` to also create the private GitHub
repository as that account (its own token, never whichever `gh` account is
active), set `origin` and push `main`; that argument is refused to orchestrated
agent runs, so it comes from you, from `./scripts/loregarden-cli.sh mcp call`.
Neither the add-workspace modal nor the Workspaces table's *Create repository*
button can reach GitHub.

There are two installers, `scripts/install-workspace-hooks.sh` and
`scripts/install-workspace-docs.sh`, wrapped by these tasks. Both are idempotent and
marker-delimited, and both take `--check` for a read-only report:

    task workspace:hooks -- [--check] (--all | <workspace-root>)
    task workspace:docs  -- [--check] (--all | [--slug <slug>] <workspace-root>)
    task workspace:check -- (--all | <workspace-root>)   # both blocks, writes nothing

The first carries loregarden's rules into that repo's pre-commit, and wraps each of its
pre-push commands in `capacity-run.sh --push-command <name>`, which reserves the footprint
recorded for that command (`loregarden_set_push_footprint`) at push time. The second carries the
*tools*, the half that was missing, into that repo's `AGENTS.md`. Everything above is true in
blobert and lore-eden too, but an agent working there reads their AGENTS.md and not this file,
so it has no way to learn that the ticket it was handed lives in a database rather than a file
it can grep for. `--all` reads the workspace list from the database (read-only), skipping
loregarden itself and archived workspaces.

Both blocks are committed, so neither names a path on this machine. They run
`.lefthook/scripts/loregarden.sh`, a launcher the installers write into the workspace, which
looks for loregarden in this order and uses the first one set:

1. the `LOREGARDEN_ROOT` environment variable;
2. `git config loregarden.root`, which installing records in the clone: this machine only,
   shared by its worktrees, never committed;
3. a folder named `loregarden` beside the workspace's primary checkout.

| On the machine | A commit | A push |
|---|---|---|
| loregarden is found | the gates run | each command queues for capacity |
| nothing is set and there is no folder beside it | allowed; says the gates were skipped | each command runs, without the queue or its time limit |
| a location is set but wrong, or the folder is not loregarden | refused, naming the location | refused |

Everyone who has loregarden registers the workspace under the same slug: the pre-push commands name
it, and a push from a loregarden that does not know it is refused with that reason.

What someone without loregarden skips is still checked when it lands, if the repository's
`.loregarden/merge-checks.yaml` runs the gates.

Installing records the **primary** checkout even when run from a worktree, and says so. The
hooks installer also refuses to run when the primary checkout does not have the dispatcher yet,
so merge first. `--check` reports a clone whose launcher would not reach this loregarden as
outdated.

**Changing a gate needs no reinstall.** The hook block and every orchestration profile call
one dispatcher, `.lefthook/scripts/workspace-gates.sh`, which holds the only list of
workspace gates. Add, remove or re-flag a gate there and every workspace runs the change on
its next commit and its next stage transition. Re-run the installer only when the block itself
changes or this checkout moves; a move changes nothing that is committed.

**When it does, land it as PRs, not in place.** `task workspace:hooks:pr [-- --gh-user
<account>]` refreshes every workspace's block on its own branch and opens one PR per repo,
in a throwaway worktree cut from the remote's default branch. The workspace's checkout is
never touched, since workspaces usually sit on `main` with unrelated uncommitted work. The
general form is `loregarden git change-pr (--repo <path>… | --all-workspaces) --branch B
--title T -- <command> {worktree}`; a failure keeps the worktree and names it.

## Landing without GitHub Actions

GitHub bills a private repository for Actions minutes, and once they run out it starts no job
and reports every check as failed. A repository that commits `.loregarden/merge-checks.yaml`
does not depend on them: the merge queue runs the checks that file names on this machine, on the
exact commit it is about to land, and merges on their result.

    checks:
      - name: Backend
        command: ["bash", "scripts/test.sh"]
      - name: Game
        command: ["bash", "scripts/game-tests.sh"]
        ignore_paths: ["docs/*", "*.md"]

| Key | Default | Meaning |
|---|---|---|
| `name` | required | what the board and the failure say |
| `command` | required | an argv list; exit 0 passes |
| `cwd` | the root | where it runs, inside the repository |
| `paths` | every change | run it only when a changed file matches |
| `ignore_paths` | none | skip it when every changed file matches |
| `footprint` | `stack` | `light`, `service`, `stack` or `heavy` on the capacity ledger; size workers from `$LOREGARDEN_CAPACITY_WORKERS` |
| `timeout_minutes` | 30 | counted from when it starts, so time in line for capacity is free |

`{base}` is the commit it was staged on, `{worktree}` the checkout and `{loregarden}` this
repository's checkout, so another workspace can run the gates as a check:
`["bash", "{loregarden}/.lefthook/scripts/workspace-gates.sh", "--repo", "{worktree}", "--scope", "branch", "--base", "{base}"]`.

- **The checkout is ready.** Dependencies are installed from the lockfiles before the first
  check, as for a ticket's tree, so no check needs an install step.
- **Checks run in file order and stop at the first failure.** Put the quick ones first.
- **GitHub's checks are not read** for a commit that declares its own. If the base branch
  *requires* checks on GitHub, GitHub still refuses the merge, and the entry says so.
- **The file is read from the staged commit,** so it must be committed. Where a repository ignores
  `.loregarden/*`, add `!.loregarden/merge-checks.yaml`.
- **Enqueueing a pull request runs its code on this machine,** as you, exactly as checking it out
  and running its tests would.
- **A run that judged nothing is not a failed check.** An install that fails or a capacity line that
  stalls is retried, then stops the entry as timed out, with the reason.
- Logs are in `data/merge-checks/<workspace>/<sha>/` for a week.

### Several people on one repository

Each person runs their own loregarden, with its own queue, database and clone. The queues do not
know about each other; GitHub is what they share.

- **Write commands that work from any machine.** The file is shared, so use `{loregarden}` and
  `{worktree}`, never a path under someone's home directory.
- **Two queues, two pull requests.** Each queue re-reads the base branch just before it merges, and
  the one that lost the race restages and tests again. A merge that lands in the second or so
  between that read and the merge call cannot be refused without GitHub's "require branches to be up
  to date" rule, which a private repository on the free plan does not have. The queue compares
  what landed with what it tested, and raises `landed_different_tree` when they differ.
- **Two queues, one pull request.** The second tests the commit the first one staged. Whichever
  finishes first lands it, and the other records it as merged.
- **Someone whose loregarden predates this** cannot land the repository's pull requests: GitHub
  reports no checks, and the queue refuses to land unverified. They update loregarden first.
- **A pull request from a fork is never run or landed.** The queue runs only a commit it can put on
  the pull request's own branch, so whoever can have code run here already has write access.
- **GitHub's own merge button checks nothing.** Results stay on the machine that ran them.
