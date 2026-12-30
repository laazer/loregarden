# User-facing surfaces

The rules for any change a person will see: a page, a panel, a dialog, a list.
`ui-design-decision` decides them before the work, the frontend implementer builds
them, and `visual_qa` checks them after. A gate can only see shape. This file is
about whether a surface answers a question anyone has.

## 1. What it is for: decide this before the states

Shape is not enough. A surface can render all five states below and still be useless,
because shape says nothing about whether a person can act on what they see. So three
decisions come first, each written as an acceptance criterion:

1. **The question it answers.** One sentence from the operator's side of the screen:
   "which tickets need me right now, and why?", not "displays monitor findings". If you
   cannot write the sentence, the surface has no reason to exist in this form. Say so
   rather than decorate it.
2. **The action it leads to.** What the operator does next, as a named element with a
   target: a link to the ticket, a button that does the thing, a filter that narrows to
   what matters. A surface that ends in text ends there.
3. **Real data, at real volume.** Look at what production holds before you design, not
   at a fixture (see section 2). State the typical count, the largest realistic one, and
   how much of it is stale, finished or duplicated. Then decide what the surface does at
   that size: the default filter, the grouping, what is collapsed, what is hidden until
   asked. A design that only works with three rows, or with rows that relate when the
   data shows they do not, is not finished.

The same three answers go in the PR. A PR touching `client/src/pages` or
`client/src/components` needs a `## User-facing surfaces` section with **Question:**,
**Action:** and **Real data:** (with a measured number), or **No user-visible change:**
with a reason. The "PR UX section" CI check and a `PreToolUse` hook both refuse a PR
without it.

## 2. Real data, or its shape

- **Where the live database exists, look at it**, read-only: `sqlite3
  "file:<path>?mode=ro"`, or the `loregarden_*` read tools. `task sandbox` runs a
  checkout on a copy of the database and memory graphs.
- **Where it does not** (CI, cloud sessions, other workspaces), use its shape: `task
  sandbox -- --seeded`, which is `loregarden.testing.prod_shape`. It is deterministic,
  built from the integration-test factories, and calibrated from the live database in
  `CALIBRATION`. When the live shape drifts, re-measure `CALIBRATION` rather than let
  the scenario turn into a fixture. A scenario that disagrees with production is worse
  than none.
- **Frontend tests render at that volume.** `server/tests/test_prod_shape_fixtures.py`
  records API responses to `client/src/test/fixtures/prod-shape/` (re-record with
  `LOREGARDEN_RECORD_FIXTURES=1`). Jest renders data-heavy surfaces over them and runs
  `findUsabilityProblems` (`client/src/lib/usabilityCheck.ts`). A new data-heavy surface
  gets a prod-shape test, and a new kind of data gets a place in the scenario.

### The visual-qa script

From `client/`, with a dev server or sandbox client running:

```
npm run visual-qa                       # defaults to http://localhost:5173
npm run visual-qa -- --base-url <url>   # against another origin
```

It visits every surface, screenshots each to `.visual-qa/`, and writes `summary.json`.
It exits 1 if any surface failed or was never reached. It exits 3 (INCONCLUSIVE) when
nothing failed but a surface never settled within its budget, even on one retry at
double it: that surface went unchecked because the machine is slow, not because it is
unusable. Rerun with a larger `--settle-timeout`, or when the box is quieter; never read
exit 3 as a pass or as a usability failure. If playwright is missing: `npm install &&
npx playwright install chromium`.

### Capturing a surface against real data, in a sandbox

Never start a second server on the live database yourself. The sandbox is the only
safe copy.

1. Launch a branch server on a snapshot: `loregarden_launch_instance` with `template:
   "loregarden/server"` and `params: {"worktree": "<the ticket's worktree>", "database":
   "snapshot"}`. It copies main's database through SQLite's backup API and boots with
   `LOREGARDEN_SANDBOX=1`, so recovery, the reconcile timer and GitHub sync are off.
2. Launch a client pointed at it: `template: "loregarden/client"`, `params: {"worktree":
   "<same>", "target": "<the server instance id>"}`.
3. Capture from `client/` with `npm run visual-qa -- --base-url <the client's url>`.
   After a server edit, `loregarden_restart_instance` on the server picks it up and keeps
   its id and URL. Touching `server/.self-improve-restart` does nothing in a sandbox.
4. Stop both with `loregarden_stop_instance`. An instance left running holds its port
   and its snapshot.

Memory is not copied into a sandbox; its vault and graph settings are blanked on
purpose. A memory surface checked there is checked empty, so say that in your evidence
rather than passing it.

## 3. Layout follows the question

| The operator is asking | Use | Not when |
|---|---|---|
| "How do these compare?" (reading values across rows, sorting) | **Table**: one row per record, a header per field; name the default sort | Items do not share fields, or there is one record |
| "Which one do I open?" | **List**: a name plus up to three short tags; the item is a link or button | Each item has a name and four or more attributes (that is a table) |
| "What are this one record's details?" | **`<dl>`** of label/value pairs | Never a two-column "Field / Value" table |
| "What stage is each item in?" (moving items between stages) | **Board**: one column per state | Items never change state |
| "When, in what order, how long?" | **Timeline** | Nothing has a date or a duration |
| "What belongs under what?" | **Tree** or nested list | Only one level deep (use a grouped list) |
| "What connects to what?" | **Graph** | There are no edges (a list shows the same) |
| A few summaries of equal weight | **Cards**, about 12 at most (`CARDS_AT_MOST`) | They are records (use a table or list) |

Whatever the layout:

- **A table is a `<table>`.** Use `<th scope>`, sort controls that set `aria-sort`,
  numbers right-aligned in `tabular-nums`, and a list again at phone width. A CSS grid of
  `<div>`s styled as rows is one blob to a screen reader and to an agent. If it must stay
  a grid, it carries `role=table`/`row`/`columnheader`/`cell` throughout.
- **One primary action per row or item**, on its name.
- **A panel has a bounded height; its list scrolls inside it.** On a page of several
  panels, give each list a `max-height` (or `min-height: 0` in a bounded flex column) and
  `overflow-y: auto`, and keep the heading, counts and "Show more" outside the scroll. A
  panel that grows with its data pushes every other panel away: Home's capacity panel
  reached 2,277px of a 3,587px page. A page that is one list scrolls as the page.
- **Machine text is never the interface.** A log, a stderr or a recorded reason is not
  printed on the page: say what happened in a few words, name only the parts that need a
  look, and put the full text in a `WhyDialog` or a fold (`ts_ux_states_check.cjs` refuses it).
  The merge queue printed "check(s) failed on <commit>: …" over three red lines per
  entry, and the action was the last thing found.
- **A queue is drawn before it is listed.** Show the whole line as a picture whose parts
  carry the state, and read out one item at a time. Reuse `components/garden`,
  `MergeQueueScene` and the vine; each drawn part means something, and each has a name.
- **Another page's full view is not a panel.** Embedding one puts its cards in a column
  they were not drawn for; summarise it in rows and link to it.
- **Volume decides the rest.** Over about 12 near-identical rows (`REPEATED`), group them
  with a count. Over about 50 (`LONG_LIST`), add a filter beside the list.

`findUsabilityProblems` flags two mix-ups a static gate cannot see: `tabular-list` (8 or
more list items sharing one shape of five or more text fields) and `key-value-table`
(two-cell rows with no column header). Read each hit against the design criteria; never
pass one unread, and never fail one the criteria justify.

### Forms and imports open in a modal

A form that creates or changes something, and every import flow, opens in a modal
(`ModalShell`), never laid out inline. The page keeps answering its question with
records and holds the button that opens the form (with `aria-expanded` where it
toggles). The result lands back on the page: a toast, the new row, or the record it
opened.

- **Inline is for one field.** A search or filter box, a chat composer, or a rename in
  place stays where it is. Two or more fields is a form.
- **An import is a flow,** whatever its field count: choosing the file, previewing what it
  will do, and confirming all happen in the modal.
- **The modal says what it changes,** names its submit by the action ("Propose 3 for
  review", not "Submit"), and keeps its fields on failure with the reason inline.

## 4. The five states

A user-facing change is not specified until all five are decided. A ticket that names
none of them will ship the default, and the default is a blank pane.

1. **Loading**: what is on screen between the action and the data. A skeleton where the
   shape is known; nothing at all where the wait is under ~200ms (`SKELETON_WAIT_MS`). A
   spinner is a last resort, not a reflex.
2. **Empty**: zero rows, legitimately. It must not look like the error state. Say what
   would be here and how to get one.
3. **Error**: `describeError(error, fallback)` → `pushToast`, in words naming what failed
   and what to do next. Never a bare `console.error`.
4. **Slow or in flight**: what is disabled, what is shown, and what stops a second click
   from firing the action twice.
5. **Keyboard and focus**: how the surface is reached, operated and left without a mouse.
   Where focus goes when it opens, where it returns when it closes, and what Escape does.
   `useDialogFocusTrap` holds focus and `useDialogDismiss` closes on Escape. Every control
   needs a name a screen reader can read.

## 5. Visual hierarchy

No gate measures this: the static gates see structure, and `findUsabilityProblems` runs
without CSS. Design for these, and fail a screenshot that breaks one, naming the element:

- **Helper text is never louder than the controls beside it.** A hint, caption or note is
  the same size as the buttons in its row or smaller, and muted.
- **Actions sit together, in one place.** In a dialog they are in the footer: the primary
  on the right, named by what it does, with `Cancel` beside it as a secondary button (never
  a bare text link), both the same size. A form's actions never trail a sentence of prose.
- **One primary action per form, dialog or row.** Two filled buttons competing means
  neither is primary.
- **Sizes come from the type scale.** If a row mixes three sizes, or a caption reads bigger
  than the body, it is wrong. Muted text still meets WCAG AA against its background.
- **A badge or tag is legible.** Its text contrasts with its own tint.
- **Controls line up with their labels.** A checkbox or radio sits beside its label on one
  line; a field's label is above it or beside it, the same way throughout the form.
- **Nothing is clipped or floating.** A dialog is centred and fully visible; a popover is
  not cut off by the panel that opened it.

## 6. What the gates enforce, and what they cannot

`ts_ux_states_check.cjs` runs at pre-commit, every stage transition and
`loregarden_check_organization`. It is diff-scoped and waived with `ux-ok:` plus a
substantive reason, which is a claim a reviewer checks. It reports:

- a `<button>`/`<a>` with no text, `aria-label` or `title`;
- `onClick` on a non-interactive element with no `role`, `tabIndex` or key handler;
- a dismiss backdrop in a file that never handles Escape;
- a fetched list rendered with `.map()` where nothing handles the empty case;
- a field with no label (a placeholder, or a sibling `<div>` styled as a label, is not
  one), and a `contentEditable` with no `role`;
- a widget role without its state (`tab`/`option` → `aria-selected`;
  `switch`/`checkbox`/`radio` → `aria-checked`; `combobox`/`aria-haspopup` →
  `aria-expanded`), or a button whose `onClick` flips a boolean and exposes none of
  `aria-expanded`/`aria-pressed`;
- `onMouseEnter` with no `onFocus`, a drag source with no key handler, a drop zone with no
  `<input type="file">` in the file;
- a form of two or more fields, or an import component's file picker, laid out inline
  (check 9);
- an empty or failed read worded in bare markup ("Could not load …", "No … yet",
  "No … matches") instead of `LoadFailed`, `NothingYet` or `NoMatches` from
  `client/src/components/garden/GardenState.tsx`;
- a `<canvas>` that takes input; waive it by naming the DOM controls that do the same
  thing.

Those make a surface readable by an agent, which finds controls by role and name and
cannot reliably hover or drag. To let an agent act on a surface directly, register the
action where the control lives: `useAgentAction("ticket.set_state", handler)`
(`client/src/lib/agentActions/`), with a catalog entry on both sides
(`services/ui_action_catalog.py`; `test_ui_actions.py` fails when they drift). Agents
reach it through `loregarden_list_ui_actions` / `loregarden_invoke_ui_action`, and each
action's effect decides its approval: `view` auto-approves, `write` is gated, and
`human_only` is refused to every agent.

A gate cannot tell you the empty state says the right thing, the loading state matches
the wait, or the surface answers a question anyone has. That judgment belongs to the
design stage, to `visual_qa`, and to whoever builds it.

## Thresholds

<!-- loregarden:thresholds:begin -->
Thresholds this document quotes, from the registry (`python scripts/generate_threshold_docs.py` rewrites this; `server/tests/test_threshold_docs.py::test_generated_block_is_current` fails while it is stale):

| Key | Quoted | Where it lives | Provenance |
|---|---|---|---|
| `LONG_LIST` | 50 items | `client/src/lib/usabilityCheck.ts:LONG_LIST` | reasoned — a list this long with no way to narrow it cannot be used, measured on the prod-shape scenario |
| `REPEATED` | 12 rows | `client/src/lib/usabilityCheck.ts:REPEATED` | reasoned — the same sentence this many times is a wall, whatever varies inside it |
| `SKELETON_WAIT_MS` | 200 (no constant enforces it) | `nowhere in code: the UX surfaces asset states it as a judgement` | not evaluated |
| `CARDS_AT_MOST` | 12 (no constant enforces it) | `nowhere in code: the UX surfaces asset states it as a layout rule` | reasoned — past a dozen summaries of equal weight the operator is reading a table |
<!-- loregarden:thresholds:end -->
