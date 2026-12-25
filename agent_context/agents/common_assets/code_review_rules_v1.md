# Code review rules

What a reviewer enforces beyond the automated gates, and what an implementer should
write so the review has nothing to find. The gates run on staged lines at pre-commit
and on the worktree at every stage transition. Each explains itself when it trips, so
this file covers judgment and the reasons behind the rules.

## Order and severity

Review in a fixed order: **organization first** (boundaries, cohesion, DRY, does this
belong here at all), **then best practices** (correctness, readability, naming, error
handling, testability). Flag tests that assert prose or logging text no spec requires,
and require their removal.

Four tiers, and what each is reported as. The right-hand columns are
`stage_report.Finding`'s own fields; there is no separate severity field to set.

| Tier | Reported as | Rule |
|---|---|---|
| Critical | `blocking: true` with `trigger`, `path`, `impact`, and `test` or `judgment` | rejects the stage; name the unmet criterion |
| High | `blocking: true`, the same parts | rejects the stage |
| Medium | `blocking: false` with a `disposition` | recorded; never rejects |
| Low | **not reported at all** | skip the whole item. Do not downgrade it, and do not report it under another wording |

The bottom row is the one that is read wrong: a Low re-framed as a Medium is a Low that
cost a real finding and rejected nothing. Each review lane's prompt carries this table
again, with that lane's finding budget and the gates whose coverage it must not re-report.

A reject needs a named unmet acceptance criterion. A genuine defect no criterion covers
is a new ticket, filed and named in a passing report.

## Waivers are claims

The gates can only check that a waiver has a substantive reason, not that the reason is
true. Verify every waiver on a changed line:

- **`silent-ok:`** (and its older spelling `py-silent: allow`): the failure must really be
  transient or retryable, or there must really be an alternate path *and* the user really
  told. A waiver whose reason is false or unverifiable is **Critical**: it is the swallow
  it hides, plus a comment asserting someone thought about it.
- **`ux-ok:`**: a waiver asserting a control is decorative, or that a parent renders the
  empty state, is **High** when it is not true.
- **`theme-ok:`, `motion-ok:`, `type-ok:`, `py-org: allow…`**: the same; the reason is
  the claim to check.
- **`# ceiling: <quantity> — upgrade: <path>`** is not a waiver. It says the code is
  knowingly insufficient and names the quantity at which it stops holding. Check the
  quantity is real. `py_ceiling_marker_check.py` refuses a waiver offered as a ceiling,
  and `loregarden_open_claims` enumerates marked sites.

## Python (`server/**/*.py`)

- Module-level imports. No function-local imports to dodge a cycle; fix the cycle.
- Pydantic **v2** idioms (`model_validate`, `model_dump`); a v1 pattern is a bug.
- No defensive normalization (`str(x).strip().lower()` on a value already normalized at
  its source). Gate: `detect-defensive-normalization`.
- No stringly-typed vocabularies. A closed set is an enum (`models/domain/enums.py`,
  `mcp/tool_ids.py`): no `run.status == "failed"` beside `RunStatus`, no `status: str` /
  `kind: str` parameters, no inline `x in {"a", …}` sets. Gate: `py-organization`;
  `# py-org: allow-string` is for vocabularies we do not own.
- One home per shared mechanism: status groups from `models/domain/status_groups.py`, a
  background timer is `core/periodic.run_every`, a background turn or run is
  `core/background.start_in_background`, and a run failed outside `complete_run` goes
  through `services/runs/run_failure.fail_run_in_place`. Gate: `py-one-home`; `# py-org:
  allow-own-copy - <reason>` waives one that genuinely differs.
- No `isinstance`. `isinstance(payload, dict)` is a hand-written schema check: model the
  payload with Pydantic at the boundary. `isinstance(x, SomeClass)` is a type switch:
  dispatch polymorphically or through a `typing.Protocol`. `# py-org: allow-isinstance`
  is for genuinely foreign objects (`__eq__`, a `TypeDecorator`, an unmodeled third-party
  payload).
- No silently caught exceptions. A broad `except Exception` (or bare `except:`, or
  `contextlib.suppress(Exception)`) whose body is inert reports success the code never
  had: log it, re-raise it, record it on the result, or narrow the catch. Gate:
  `py-silent-except`.
- Shell out to git (and `gh`) only through `loregarden.services.git.git_subprocess.run_git`:
  `GIT_DIR` overrides `cwd`, so an unscrubbed call can act on the wrong repository. Gate:
  `py-git-subprocess`.
- Migrations are append-only, each guarding its own changes; never rewrite an applied id.
- Test isolation via `unittest.mock` over `monkeypatch`, unless mocking handles the case
  poorly.
- No ticket ids in filenames.
- New code in a 1000-line service usually belongs in a new module (see `AGENTS.md` →
  *Notes* for the hotspots).

## Frontend (`client/**/*.{ts,tsx}`)

oxlint runs on staged files. Beyond it: no `as any` or `@ts-ignore`, no empty catch
blocks, and no assertions on copy no spec pins. No inline `err instanceof Error ?
err.message : "…"`: that narrowing is `describeError(error, fallback)` in
`state/toastStore`, which also keeps the `ApiError` status line (gate: `ts-organization`;
`// ts-org: allow-instanceof` waives one).

User-facing rules are in `agent_context/agents/common_assets/ux_surfaces_v1.md`; the
`ts-ux-states` gate enforces the parts it can see. Review what it cannot: does the empty
state say something useful, does the error name what failed, does the loading state match
the wait.

Loregarden-only client gates:

- **`ts-unreachable`**: a module the app does not reach from `client/index.html` is wired
  in, deleted with its tests, or marked `// kept-for: <open ticket id> - <reason>`
  (`used-by: <repo path> - <reason>` for one only a script or registry test loads). Before
  deleting code as unused, look for its marker, then search open tickets for its name.
- **`ts-theme`**: no raw `<button>`/`<input>`/`<select>`/`<textarea>` (use
  `components/ui`), no color literals outside a `:root`/`[data-theme]` block (use
  `var(--…)` or `color-mix(in srgb, var(--ac) 30%, transparent)`), no
  `prefers-color-scheme`. Waive with `theme-ok:`.
- **`ts-motion`**: animate `transform` and `opacity`, never layout properties or
  `transition: all`; a UI duration comes from `--t-fast`/`--t-med`/`--t-slow`/
  `--t-stagger` with `--ease-out`, and the gate prints its own ceiling above which a
  duration is an ambient loop rather than a UI transition. Motion in JS must check
  `prefers-reduced-motion` itself. Waive with `motion-ok:`.
- **`ts-text-overflow`**: data (`{ticket.title}`, a template, a call) never sits in a box
  that cannot shrink (`flex: none` in a row) or wrap (`nowrap`) unless it clips with
  `overflow: hidden` + `text-overflow: ellipsis` (and a `title`), scrolls, or has a width
  cap; an ellipsis needs `overflow: hidden`; nowrap + overflow hidden needs the ellipsis.
  Waive with `overflow-ok:`.
- **`ts-type`**: font sizes come from six tokens (`--fs-micro` 11, `--fs-small` 12,
  `--fs-body` 13, `--fs-lead` 15, `--fs-title` 19, `--fs-display` 24), never absolute
  lengths. The display face `var(--dp)` is only for the wordmark, Baxter's name, the
  greetings and one-letter marks; titles are `var(--ui)` at 600, and `--mono` is for data.
  Waive with `type-ok:`.

## GDScript

Not applicable in loregarden, which has no `.gd` files. The `gdscript_reviewer` agent
serves workspaces that supply their own role file and rules; a loregarden ticket routed
there is a routing bug.
