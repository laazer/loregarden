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

Both bake absolute paths back into this checkout, so both render against the **primary**
checkout even when run from a worktree, and say so. The hooks installer also refuses to write
a block naming a dispatcher the primary checkout does not have yet, so merge first.

**Changing a gate needs no reinstall.** The hook block and every orchestration profile call
one dispatcher, `.lefthook/scripts/workspace-gates.sh`, which holds the only list of
workspace gates. Add, remove or re-flag a gate there and every workspace runs the change on
its next commit and its next stage transition. Re-run the installer only when the block itself
changes or this checkout moves.

**When it does, land it as PRs, not in place.** `task workspace:hooks:pr [-- --gh-user
<account>]` refreshes every workspace's block on its own branch and opens one PR per repo,
in a throwaway worktree cut from the remote's default branch. The workspace's checkout is
never touched, since workspaces usually sit on `main` with unrelated uncommitted work. The
general form is `loregarden git change-pr (--repo <path>… | --all-workspaces) --branch B
--title T -- <command> {worktree}`; a failure keeps the worktree and names it.
