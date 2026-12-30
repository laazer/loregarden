#!/usr/bin/env node
/**
 * Keep the app usable by the person in front of it.
 *
 * The silent-failure gate covers the failure path: an error the user never
 * sees. This one covers the three states next to it that are just as invisible
 * in review and just as loud in use — a control nothing can name, a control a
 * keyboard cannot reach, and a list that renders nothing and explains nothing.
 *
 * None of these are caught by anything already running here. oxlint's config
 * enables no jsx-a11y rules (they are a separate plugin and are not on), tsc
 * has no opinion about an accessible name, and a screenshot review sees an icon
 * button and reads it as fine because the reviewer already knows what it does.
 *
 * Checks (diff-scoped, on .ts/.tsx under the detected TypeScript root):
 *   1. <button>/<a> whose only children are icons — no text, no aria-label,
 *      no title. Nothing announces it, and nothing explains it on hover.
 *   2. onClick on a non-interactive element without role + tabIndex + a key
 *      handler. Reachable with a mouse, unreachable without one.
 *   3. A dismiss backdrop — role="presentation" with onClick — in a file that
 *      never handles Escape. The mouse can close it and the keyboard cannot,
 *      and the focus trap deliberately left this one open (useDialogFocusTrap:
 *      "the twenty-one that do not close on Escape are a separate decision").
 *   4. A fetched list rendered with .map() in a file that never handles the
 *      empty case. Zero rows and a blank pane are the same picture, and the
 *      user cannot tell "none yet" from "it broke".
 *
 * 5–8 make a surface drivable by an agent granted permission to operate it,
 * which reads the accessibility tree, acts by role and name, and reads state
 * back to confirm the action landed:
 *   5. A field (input, select, textarea, contentEditable, field role) with no
 *      label, and a contentEditable with no role.
 *   6. A widget role without its state attribute, aria-haspopup without
 *      aria-expanded, or a click handler flipping a boolean that exposes none.
 *   7. Hover with no focus equivalent; a drag source with no key handler; a drop
 *      zone with no other way in.
 *   8. A <canvas> that takes input — its targets exist only as pixels.
 *
 * 9. A form or an import flow laid inline on a page. A <form> with two or more
 *    fields, or a file picker in an import component (a file named *Import*; an
 *    attachment picker in a composer is not an import), belongs in a modal
 *    (ModalShell): the page keeps
 *    showing records, the form gets one place with one focus trap, one Escape and
 *    one footer, and the operator can tell "editing" from "reading". Checked per
 *    file: the file that renders the form also renders the dialog it opens in.
 *    A single-field form (search, a composer, a rename in place) stays inline,
 *    as does role="search".
 *
 * 10. Machine text printed on the page: a log tail, a stderr, a traceback or a
 *    recorded failure reason (`{entry.detail}`, `{row.failure_reason}`) as a
 *    child of page markup. Three lines of red prose per row bury the one fact
 *    and the one action (the merge queue rows, 2026-12-28). Word the state in a
 *    headline, draw or name the parts that need a look, and put the full text
 *    in a `WhyDialog` or behind a <details>, where asking for it is a choice.
 *
 * 11. An empty or failed read worded in bare markup ("Could not load …", "No …
 *    yet", "No … matches") where the app has shared states. 200 screens each
 *    wrote their own, and five of them showed a failed read as an empty list
 *    (#1666); `LoadFailed` cannot be drawn without its retry.
 *
 * The rules live in `ux_rules_controls.cjs` (1-3), `ux_rules_drivable.cjs` (5-8)
 * and `ux_rules_content.cjs` (4, 9-11). A new rule goes in the module whose
 * question it answers, and into RULES below; this file only runs them.
 *
 * A case that is genuinely fine says so on the line, with a reason:
 *
 *     <div onClick={close} /> {/* ux-ok: backdrop; Esc closes and the dialog traps focus *\/}
 *
 * The marker alone is not enough — the reason must be substantive, the same
 * contract `silent-ok:` carries.
 */

const fs = require("fs");

const { EX_UNAVAILABLE } = require("./gate_client_modules.cjs");
const { parseFile } = require("./gate_jsx.cjs");
const { waiversFor, shortWaiverErrors } = require("./gate_waivers.cjs");
const { isTestFile, parseArgv, resolveGateScope, runGate } = require("./ts_gate_scope.cjs");
const contentRules = require("./ux_rules_content.cjs");
const controls = require("./ux_rules_controls.cjs");
const drivable = require("./ux_rules_drivable.cjs");

const ALLOW_MARKER = "ux-ok:";

/** Every rule, in the order the header numbers them. Each takes one file and returns its findings. */
const RULES = [
  controls.unnamedControlErrors,
  controls.keyboardUnreachableErrors,
  controls.backdropWithoutEscapeErrors,
  contentRules.missingEmptyStateErrors,
  drivable.unlabelledFieldErrors,
  drivable.widgetStateErrors,
  drivable.pointerOnlyErrors,
  drivable.interactiveCanvasErrors,
  contentRules.inlineFormErrors,
  contentRules.machineTextErrors,
  contentRules.oneOffStateErrors,
];

const invocation = parseArgv(process.argv.slice(2));
const { label } = invocation;

async function run() {
  const { files: args, touched } = await resolveGateScope(invocation);
  if (args.length === 0) {
    return 0;
  }

  const errors = [];
  for (const filePath of args) {
    if (isTestFile(filePath)) continue;
    const content = fs.readFileSync(filePath, "utf8");
    const ast = parseFile(content);
    if (!ast) continue;
    const lines = content.split("\n");
    const waivers = waiversFor(ALLOW_MARKER, lines);
    // The touched-line set comes from the scope that was RESOLVED, never from a
    // fresh diff of this file against HEAD: on a clean tree that yields an empty
    // added set, filters every finding out, and reproduces this bug behind a
    // plausible file count (lg-carry-product-3279). `--all` answers `null`,
    // which `spanTouched` reads as "every line counts".
    const { added } = touched(filePath, lines.length);
    const file = { filePath, ast, content, added, waivers };
    for (const rule of RULES) errors.push(...rule(file));
    errors.push(
      ...shortWaiverErrors(
        ALLOW_MARKER,
        filePath,
        lines,
        added,
        waivers,
        "say why this is right for the person using it",
      ),
    );
  }

  if (errors.length > 0) {
    console.error(`${label}: user-experience check failed:`);
    for (const err of errors) {
      console.error(` - ${err}`);
    }
    return 1;
  }

  console.log(`${label}: user-experience checks passed.`);
  return 0;
}

runGate(label, run, EX_UNAVAILABLE);
