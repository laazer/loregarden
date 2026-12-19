#!/usr/bin/env node
/**
 * Measure, in a real browser, whether anything inside the import confirm
 * panel overflows it — lg-carry-product-3310, criteria R1, R2, R3, R7, R8, R9,
 * R10.
 *
 *   node scripts/probe-import-confirm-overflow.mjs
 *
 * The defect is a box at paint time. `.filter-select` (index.css:2975) declares
 * no `min-width`, so a flex item's `min-width: auto` resolves to the
 * min-content of a non-wrapping `<select>` — which in Chromium and WebKit is its
 * widest `<option>` — and `min-width` wins over `max-width` in the clamp. With
 * the workspace's full-title parent labels that is a select over 1,400 CSS px
 * wide inside a panel under 370. Nothing is persisted and no query can read it
 * back; a browser measurement is the only observer, and jsdom lays nothing out,
 * so this script is where the criterion is settled. Which RULE produced the box
 * is settled in jest, by
 * `src/components/__tests__/importBatchDefaultsWidth.test.ts`. Neither is
 * sufficient alone.
 *
 * This probe refuses to report a pass it cannot trust, and exits non-zero
 * rather than printing a reasonable-looking zero:
 *
 *   (a) it loads `src/index.css` and `src/components/ui/primitives.css`
 *       verbatim from disk, never an inlined copy;
 *   (b) it reproduces the confirm-step subtree with the real class names and
 *       the real inline styles, 56 preview cards expanded (every card needs
 *       attention on arrival, ImportTicketsConfirmModal.tsx:445, so the
 *       per-card rows ARE in the DOM at the first measurement) — and checks
 *       every class name and inline style it uses against the component sources
 *       on disk, so a fixture that drifted from the components cannot vouch for
 *       them;
 *   (c) it populates options at the measured live volume — 2,313 batch-parent
 *       labels, longest `external_id · title` 217 characters, and 84 milestone
 *       labels, longest 135;
 *   (d) it asserts its own fidelity against the panel width the CASCADE
 *       produces, measured this run (see PANEL_WIDTH below — the number R1(d)
 *       states is not the one the browser reports, and the reason is recorded
 *       there); and
 *   (e) it reproduces the defect before it certifies the fix: every measurement
 *       runs twice, once against the stylesheet with the constraint rule
 *       STRIPPED and once as it is on disk. The stripped arm must report the
 *       overflow. A probe that sees nothing either way cannot pass, and before
 *       the rule is written the two arms are identical and this says so.
 *
 * Measured with every select CLOSED. An open `.ui-select-list` is
 * `position: fixed`, popover-promoted and bounded by the viewport rather than
 * the panel (`calc(100vw - 16px)` = 374px against a 366px panel,
 * primitives.css:36), so it can sit outside the panel by design; it is excluded
 * from the sweep rather than chased. R8.
 *
 * Accepted fidelity limit: headless chromium has no IBM Plex Sans, so `var(--ui)`
 * falls back and absolute text widths differ from the shipping app's by a few
 * per cent. Every assertion here is a comparison between two boxes measured in
 * the same page, and the overflow being reproduced is three figures of CSS px,
 * so no font substitution reaches it. OVERFLOW_FLOOR asserts that explicitly.
 */
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const src = resolve(here, "../src");

/** The two viewports R1 and R3 are measured at. */
const VIEWPORTS = [
  { label: "390", width: 390, height: 844 },
  { label: "1440", width: 1440, height: 900 },
];

/**
 * What `.import-confirm-modal` actually measures, per viewport, in CSS px.
 *
 * NOT the `min(720px, 100vw - 32px)` of index.css:3351. `.modal-panel`
 * (index.css:4569) declares `width: min(640px, 94vw)` at the same specificity
 * (0,1,0) and LATER in source order, and ModalShell puts both classes on one
 * element (`["modal-panel", panelClassName]`), so `.modal-panel` wins the
 * cascade and `.import-confirm-modal`'s own width is dead. 390 × 0.94 = 366.594
 * and min(640, 1353.6) = 640.
 *
 * Measured in chromium this run, and corroborated by the ticket's own field
 * report: a 366.594px panel centred in 390px has its right edge at 378.297,
 * which is the `panel right 378` visual_qa recorded. A 358px panel would put it
 * at 374. R1(d) now states these two figures; the 358 and 720 an earlier
 * revision named were the index.css:3351 arithmetic, and a probe asserting
 * those would exit non-zero against a correct fix while R4 forbids touching the
 * panel width — the two criteria could not both be satisfied.
 */
const PANEL_WIDTH = { 390: 366.594, 1440: 640 };

/** `.modal-body`'s horizontal padding (index.css:4681), one side. */
const BODY_PAD = 20;

/** Sub-pixel slack. Chromium reports fractional layout; an edge is "past" only beyond this. */
const EPSILON = 0.5;

/**
 * The overflow the stripped arm must reproduce, in CSS px past the panel edge.
 *
 * Three figures, so the finding cannot be a font this headless browser
 * substituted or a rounding difference. The ticket measured 440–800px past the
 * panel; a 1,427px select against a 366px panel is more.
 */
const OVERFLOW_FLOOR = 200;

/** The live volume R1(c) names. */
const VOLUME = {
  parents: 2313,
  parentLongest: 217,
  milestones: 84,
  milestoneLongest: 135,
};

/** Every card needs attention on arrival, so all 56 are expanded at the first measurement. */
const CARDS = 56;

/** Verbatim copy the states are held to (R9, R10). */
const COPY = {
  loadingMilestone: "Loading milestones…",
  loadingParent: "Loading work items…",
  emptyParent: "Nothing here can be their parent yet — create one",
  emptyMilestone: "Choose milestone…",
  cardEmptyMilestone: "No milestone assigned",
  cardEmptyParent: "No Capability available",
};

class MeasurementUntrustworthy extends Error {}
function fail(message) {
  throw new MeasurementUntrustworthy(message);
}

function log(message) {
  console.log(`probe-import-confirm-overflow: ${message}`);
}

// ---------------------------------------------------------------- stylesheets

/** (a) — the shipping stylesheets, read verbatim. */
function stylesheets() {
  return [
    readFileSync(resolve(src, "index.css"), "utf8"),
    readFileSync(resolve(src, "components/ui/primitives.css"), "utf8"),
  ];
}

/**
 * (e) — index.css with the constraint rule removed, and whether it was there.
 *
 * Comments are stripped before the rule is located, then the located span is
 * cut from the ORIGINAL text, so the two arms differ by the rule alone and not
 * by every comment in the file. The neighbouring `.import-quick-create` rule
 * (index.css:3374) quotes its own selector inside its comment; a match landing
 * in a comment would strip prose and leave the rule in place, reporting a
 * "before" arm that is really the "after" one.
 */
function stripConstraint(indexCss) {
  const blanked = indexCss.replace(/\/\*[\s\S]*?\*\//g, (comment) => " ".repeat(comment.length));
  // Matched WITHOUT requiring the `select` qualifier. A probe that only
  // recognised the correct shape would leave a wrongly-qualified rule in both
  // arms, refuse itself for "the rule is not written yet", and never reach the
  // assertion that names the regression a bare descendant selector actually
  // ships — the end-ellipsis on the quick-create title input. The refusal would
  // be honest and the diagnosis would be wrong.
  const pattern = /[^{}]*\.import-(?:bulk-milestone-row|preview-control-row)[^{}]*\.filter-select[^{}]*\{[^}]*\}/g;
  const hits = [...blanked.matchAll(pattern)];
  if (hits.length === 0) return { css: indexCss, found: false, rule: "", qualified: false };
  if (hits.length > 1) {
    fail(
      `index.css states ${hits.length} rules constraining a select inside those rows; R4 permits ` +
        "one, and stripping an unknown number of them would not isolate the fix",
    );
  }
  const hit = hits[0];
  // Keep the leading whitespace/newlines the selector was matched with, so the
  // stripped arm is byte-identical apart from the rule itself.
  const start = hit.index + hit[0].length - hit[0].trimStart().length;
  const rule = hit[0].trim();
  const selector = rule.slice(0, rule.indexOf("{"));
  return {
    css: indexCss.slice(0, start) + indexCss.slice(hit.index + hit[0].length),
    found: true,
    rule,
    qualified: selector
      .split(",")
      .every((compound) => /select\.filter-select/.test(compound) || !compound.includes(".filter-select")),
  };
}

// ------------------------------------------------------------ fixture honesty

/**
 * (b) — every class name and inline style the fixture uses, checked against the
 * component that renders it.
 *
 * A hand-built subtree is only evidence while it is the subtree that ships.
 * This is the assertion that makes the rest of the probe mean something: the
 * day a class is renamed or an inline `flex: 1` is dropped, the markup below
 * keeps measuring a page nothing renders any more, and every edge would agree.
 */
const FIDELITY = [
  { file: "components/ImportTicketsConfirmModal.tsx", needles: ['panelClassName="import-confirm-modal"'] },
  {
    file: "components/ImportBatchDefaults.tsx",
    needles: [
      'className="import-bulk-milestone-row"',
      'className="btn-secondary filter-select"',
      'style={{ flex: 1, fontSize: "var(--fs-small)" }}',
      "Apply to all",
      ">Assign milestone to all<",
      ">Parent for items with none<",
      COPY.loadingMilestone,
      COPY.loadingParent,
      COPY.emptyParent,
      COPY.emptyMilestone,
    ],
  },
  {
    file: "components/ImportTicketPreviewCard.tsx",
    needles: [
      'className="import-preview-control-row"',
      'className="import-preview-grid"',
      'className="btn-secondary filter-select"',
      'style={{ flex: 1, fontSize: "var(--fs-small)" }}',
      'style={{ width: "100%", fontSize: "var(--fs-small)" }}',
      COPY.cardEmptyMilestone,
    ],
  },
  {
    file: "components/ImportQuickCreate.tsx",
    needles: [
      'className="import-quick-create"',
      'className="import-quick-create-row"',
      'className="btn-secondary btn-compact import-quick-create-toggle"',
      'className="btn-secondary filter-select"',
      'style={{ flex: 1, fontSize: "var(--fs-small)" }}',
    ],
  },
  {
    file: "components/ImportParentQuickCreates.tsx",
    needles: [
      // The two selects R4 does not count. They land in `ImportQuickCreate`'s
      // `extra` slot, inside `.import-quick-create`, inside both constrained
      // rows — so the element-qualified selector reaches six selects, not four.
      'className="btn-secondary filter-select"',
      'style={{ width: "100%", fontSize: "var(--fs-small)" }}',
      '"+ Capability"',
      '"+ Feature"',
    ],
  },
];

function checkFixtureFidelity() {
  const missing = [];
  for (const { file, needles } of FIDELITY) {
    const source = readFileSync(resolve(src, file), "utf8");
    for (const needle of needles) {
      if (!source.includes(needle)) missing.push(`${file} no longer contains ${JSON.stringify(needle)}`);
    }
  }
  if (missing.length > 0) {
    fail(
      "the fixture below no longer models the components it claims to measure, so every " +
        `edge it reports is about a page nothing renders:\n  ${missing.join("\n  ")}`,
    );
  }
  log(`fixture fidelity: ${FIDELITY.reduce((n, f) => n + f.needles.length, 0)} class names and inline styles found at source`);
}

// -------------------------------------------------------------------- fixture

/**
 * Labels at the measured volume, deterministic and at the exact longest length.
 *
 * `${external_id} · ${title}` is the shape `buildImportBatchParentOptions`
 * builds (importTicketPreview.ts:281). Index 0 carries the longest label, so
 * `selectedIndex = 1` in the "parent set on every card" state selects the
 * widest option there is — the harshest value the box ever has to hold.
 */
function labels(count, longest, prefix) {
  return Array.from({ length: count }, (_, i) => {
    const id = `${prefix}-${1000 + i}`;
    const head = `${id} · `;
    // A descending spread so the list is not 2,313 copies of one width, with
    // index 0 exactly at `longest` and nothing over it.
    const width = i === 0 ? longest : Math.max(head.length + 4, longest - 8 - (i % 140));
    return head + "work item title that runs on ".repeat(40).slice(0, width - head.length);
  });
}

/** The confirm-step subtree, built in the page. Returns nothing; reads come after. */
const BUILD = ({ cards, parentLabels, milestoneLabels, copy, state }) => {
  // The placeholder is each select's own first `<option>`, written at its call
  // site because its text differs per control and per state; this adds only the
  // real options after it.
  const options = (list) => list.map((label, i) => `<option value="v-${i}">${label}</option>`).join("");

  const parentOptions = state === "empty" ? "" : options(parentLabels);
  const milestoneOptions = state === "empty" ? "" : options(milestoneLabels);
  const disabled = state === "loading" ? " disabled" : "";
  const selectStyle = "flex: 1; font-size: var(--fs-small)";

  const batchMilestonePlaceholder =
    state === "loading" ? copy.loadingMilestone : copy.emptyMilestone;
  const batchParentPlaceholder =
    state === "loading"
      ? copy.loadingParent
      : state === "empty"
        ? copy.emptyParent
        : "No batch parent — set each card's own";

  const toggle = (label) =>
    `<button type="button" class="btn-secondary btn-compact import-quick-create-toggle"${disabled}>${label}</button>`;

  const batchMilestoneRow = `
    <div class="modal-field">
      <label for="batch-milestone" class="modal-field-label">Assign milestone to all</label>
      <div class="import-bulk-milestone-row">
        <select id="batch-milestone" class="btn-secondary filter-select" style="${selectStyle}"${disabled}>
          <option value="">${batchMilestonePlaceholder}</option>${milestoneOptions}
        </select>
        <button type="button" class="btn-secondary btn-compact" data-role="apply-to-all" disabled>Apply to all</button>
        ${toggle("+ Milestone")}
      </div>
    </div>`;

  const batchParentRow = `
    <div class="modal-field">
      <label for="batch-parent" class="modal-field-label">Parent for items with none</label>
      <div class="import-bulk-milestone-row">
        <select id="batch-parent" class="btn-secondary filter-select" style="${selectStyle}"${disabled}>
          <option value="">${batchParentPlaceholder}</option>${parentOptions}
        </select>
        ${toggle("+ Capability")}
        ${toggle("+ Feature")}
      </div>
      <p class="modal-hint" style="margin: 4px 0 0">56 items carry no parent. Set one here instead of on every card.</p>
    </div>`;

  const card = (i) => `
    <article class="import-preview-card import-preview-card-warning">
      <div class="import-preview-card-disclosure-header" aria-expanded="true">
        <span class="import-preview-card-index">${i + 1}/${cards}</span>
        <span class="import-preview-card-title">TC-${1000 + i} source file title</span>
        <span class="import-preview-card-source">tinkercg/${i}.md</span>
      </div>
      <div class="import-preview-grid">
        <div class="import-preview-field-span">
          <label for="card-${i}-title" class="import-preview-field-label">Title</label>
          <input id="card-${i}-title" class="btn-secondary filter-select" style="width: 100%; font-size: var(--fs-small)" value="TC-${1000 + i} source file title" />
        </div>
        <div class="import-preview-field-span">
          <label for="card-${i}-milestone" class="import-preview-field-label">Milestone</label>
          <div class="import-preview-control-row">
            <select id="card-${i}-milestone" class="btn-secondary filter-select" style="${selectStyle}"${disabled} data-role="card-milestone">
              <option value="">${state === "loading" ? copy.loadingMilestone : copy.cardEmptyMilestone}</option>${milestoneOptions}
            </select>
            ${toggle("+ Milestone")}
          </div>
          <p class="modal-hint" style="margin: 4px 0 0">Groups the ticket under a milestone.</p>
        </div>
        <div class="import-preview-field-span">
          <label for="card-${i}-parent" class="import-preview-field-label">Parent work item</label>
          <div class="import-preview-control-row">
            <select id="card-${i}-parent" class="btn-secondary filter-select" style="${selectStyle}"${disabled} data-role="card-parent">
              <option value="">${state === "empty" ? copy.cardEmptyParent : "Select parent…"}</option>${parentOptions}
            </select>
            ${toggle("+ Capability")}
            ${toggle("+ Feature")}
          </div>
        </div>
        <div class="import-preview-field-span">
          <label for="card-${i}-criteria" class="import-preview-field-label">Acceptance criteria</label>
          <textarea id="card-${i}-criteria" class="btn-secondary filter-select import-preview-textarea"></textarea>
        </div>
      </div>
    </article>`;

  document.body.innerHTML = `
    <div class="modal-panel import-confirm-modal" role="dialog" aria-modal="true">
      <div class="modal-header">
        <div>
          <div class="state-label">loregarden</div>
          <h2 class="modal-title">Import work items</h2>
          <p class="modal-subtitle">Review parsed fields, assign milestones, and confirm before importing.</p>
        </div>
      </div>
      <div class="modal-body">
        ${batchMilestoneRow}
        ${batchParentRow}
        <div class="import-preview-stack">
          ${Array.from({ length: cards }, (_, i) => card(i)).join("")}
        </div>
      </div>
      <div class="modal-footer">
        <button type="button" class="btn-secondary">Cancel</button>
        <button type="button" class="btn-primary">Import ${cards} items</button>
      </div>
    </div>`;
  void document.body.offsetHeight;
};

// ---------------------------------------------------------------- measurement

/** Everything one page state is judged on. Runs in the page. */
const MEASURE = ({ epsilon }) => {
  const panel = document.querySelector(".import-confirm-modal");
  if (!panel) return { missingPanel: true };
  const panelRect = panel.getBoundingClientRect();

  const box = (el) => {
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return {
      tag: el.tagName.toLowerCase(),
      id: el.id || null,
      role: el.dataset?.role ?? null,
      left: rect.left,
      right: rect.right,
      width: rect.width,
      offsetTop: el.offsetTop,
      fontSize: style.fontSize,
      padding: style.padding,
      textOverflow: style.textOverflow,
      whiteSpace: style.whiteSpace,
      overflowX: style.overflowX,
      minWidth: style.minWidth,
      maxWidth: style.maxWidth,
      disabled: el.disabled === true,
      options: el.tagName === "SELECT" ? el.options.length : null,
      firstOption: el.tagName === "SELECT" ? (el.options[0]?.text ?? null) : null,
      lastOption: el.tagName === "SELECT" ? (el.options[el.options.length - 1]?.text ?? null) : null,
      selectedText: el.tagName === "SELECT" ? (el.selectedOptions[0]?.text ?? null) : null,
    };
  };

  // The sweep R1 is: EVERY descendant of the panel, not the controls this
  // ticket happens to name. An open `.ui-select-list` is excluded — it is
  // `position: fixed` and bounded by the viewport, not the panel (R8) — and is
  // not in this fixture, so the exclusion is a guard rather than a dodge.
  const descendants = [...panel.querySelectorAll("*")].filter(
    (el) => !el.closest(".ui-select-list"),
  );
  const overflowing = descendants
    .filter((el) => el.getBoundingClientRect().right > panelRect.right + epsilon)
    .map((el) => ({
      ...box(el),
      past: el.getBoundingClientRect().right - panelRect.right,
      className: typeof el.className === "string" ? el.className : "",
    }));

  const rowSignature = (row) => ({
    // R3's "structurally unchanged": the order of the controls, how many
    // wrapped lines they sit on, and the type scale and padding of each.
    order: [...row.children].map((child) => `${child.tagName.toLowerCase()}.${typeof child.className === "string" ? child.className.trim().replace(/\s+/g, ".") : ""}`),
    lines: new Set([...row.children].map((child) => child.offsetTop)).size,
  });

  const rows = [...panel.querySelectorAll(".import-bulk-milestone-row, .import-preview-control-row")];

  const constrained = [...panel.querySelectorAll("select.btn-secondary.filter-select")].map(box);
  const typed = [
    ...panel.querySelectorAll("input.filter-select, textarea.filter-select"),
  ].map(box);

  const milestoneSelect = panel.querySelector("#batch-milestone");
  const applyToAll = panel.querySelector('[data-role="apply-to-all"]');

  return {
    panel: { left: panelRect.left, right: panelRect.right, width: panelRect.width },
    viewportWidth: document.documentElement.clientWidth,
    descendants: descendants.length,
    cards: panel.querySelectorAll(".import-preview-card").length,
    expandedCards: panel.querySelectorAll(".import-preview-card .import-preview-grid").length,
    overflowing,
    constrained,
    typed,
    rowCount: rows.length,
    rowSignatures: rows.slice(0, 4).map(rowSignature),
    quickCreateToggles: panel.querySelectorAll(".import-quick-create-toggle").length,
    // R7 — the milestone select has to keep sharing its wrapped line with the
    // button it exists to feed.
    //
    // NOT `offsetTop === offsetTop`, which R7 names. `.import-bulk-milestone-row`
    // is `align-items: center` (index.css:3355), so two controls of different
    // heights sitting on the SAME flex line report different offsetTops — the
    // select is 19px tall and `Apply to all` 21px, measured 148 against 155 in
    // this fixture, with and without the constraint alike. An equality test
    // fails on a row that never wrapped. Sharing a line is whether the two boxes
    // overlap vertically at all; a wrap puts a full line box between them.
    applyToAllSharesLine:
      milestoneSelect && applyToAll
        ? (() => {
            const a = milestoneSelect.getBoundingClientRect();
            const b = applyToAll.getBoundingClientRect();
            return a.top < b.bottom && b.top < a.bottom;
          })()
        : null,
    applyToAllOffsetTop: applyToAll ? applyToAll.offsetTop : null,
    milestoneOffsetTop: milestoneSelect ? milestoneSelect.offsetTop : null,
    runningAnimations: document.getAnimations().length,
  };
};

/** Select the widest option on every per-card parent select and the batch one. R1's second measurement. */
const SET_PARENTS = () => {
  const selects = [
    document.querySelector("#batch-parent"),
    ...document.querySelectorAll('[data-role="card-parent"]'),
  ].filter(Boolean);
  let set = 0;
  for (const select of selects) {
    if (select.options.length < 2) continue;
    // Index 1 is the longest label there is (labels() puts it first).
    select.selectedIndex = 1;
    select.dispatchEvent(new Event("change", { bubbles: true }));
    set += 1;
  }
  void document.body.offsetHeight;
  return set;
};

/** Open every quick-create, which is where the regression the qualifier prevents lives. */
const OPEN_QUICK_CREATES = ({ milestoneLabels }) => {
  const extra = (id) =>
    `<div style="margin-top: 6px">
       <label for="${id}" class="import-preview-field-label">Under milestone</label>
       <select id="${id}" class="btn-secondary filter-select" style="width: 100%; font-size: var(--fs-small)">
         <option value="">Select milestone…</option>
         ${milestoneLabels.map((label, i) => `<option value="m-${i}">${label}</option>`).join("")}
       </select>
     </div>`;
  const toggles = [...document.querySelectorAll(".import-quick-create-toggle")];
  toggles.forEach((toggle, i) => {
    const open = document.createElement("div");
    open.className = "import-quick-create";
    open.innerHTML =
      `<div class="import-quick-create-row">
         <input class="btn-secondary filter-select" data-role="quick-title" style="flex: 1; font-size: var(--fs-small)"
                value="A new milestone whose title the operator has just finished typing and can still read" />
         <button type="button" class="btn-primary btn-compact">Add</button>
         <button type="button" class="btn-secondary btn-compact">Cancel</button>
       </div>` + (i % 3 === 0 ? extra(`under-${i}`) : "");
    toggle.replaceWith(open);
  });
  void document.body.offsetHeight;
  return toggles.length;
};

// ------------------------------------------------------------------- the runs

const parentLabels = labels(VOLUME.parents, VOLUME.parentLongest, "lg-carry-product");
const milestoneLabels = labels(VOLUME.milestones, VOLUME.milestoneLongest, "lg-milestone-that");

function checkVolume() {
  const longest = (list) => list.reduce((max, label) => Math.max(max, label.length), 0);
  const claims = [
    ["batch-parent option count", parentLabels.length, VOLUME.parents],
    ["longest batch-parent label", longest(parentLabels), VOLUME.parentLongest],
    ["milestone option count", milestoneLabels.length, VOLUME.milestones],
    ["longest milestone label", longest(milestoneLabels), VOLUME.milestoneLongest],
  ];
  for (const [what, got, want] of claims) {
    if (got !== want) fail(`${what} is ${got}, not the measured live volume of ${want}`);
  }
  if (!parentLabels.every((label) => / · /.test(label))) {
    fail("a batch-parent label is not in the `external_id · title` shape importTicketPreview.ts:281 builds");
  }
  log(
    `volume: ${VOLUME.parents} parent labels (longest ${VOLUME.parentLongest} chars), ` +
      `${VOLUME.milestones} milestone labels (longest ${VOLUME.milestoneLongest}), on ${CARDS} expanded cards`,
  );
}

async function pageWith(browser, css, viewport) {
  const page = await browser.newPage({ viewport: { width: viewport.width, height: viewport.height } });
  await page.setContent(
    `<!doctype html><html lang="en"><head><style>${css.join("\n")}</style></head><body></body></html>`,
  );
  const engine = await page.evaluate(() => document.body.getBoundingClientRect().width);
  if (!(engine > 0)) {
    fail(`document.body lays out at ${engine}px — there is no layout engine here, so every edge below would be 0`);
  }
  return page;
}

/** Wait for `modal-panel-in` to finish. A rect read mid-entrance is the panel scaled 0.98. */
async function settle(page) {
  await page.evaluate(() => Promise.all(document.getAnimations().map((a) => a.finished.catch(() => {}))));
  await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => done())));
}

async function measureArm(browser, css, armLabel) {
  const results = {};
  for (const viewport of VIEWPORTS) {
    const page = await pageWith(browser, css, viewport);
    const args = { cards: CARDS, parentLabels, milestoneLabels, copy: COPY, state: "loaded" };

    await page.evaluate(BUILD, args);
    await settle(page);
    results[`${viewport.label}/arrival`] = await page.evaluate(MEASURE, { epsilon: EPSILON });

    const setCount = await page.evaluate(SET_PARENTS);
    if (setCount !== CARDS + 1) {
      fail(`${armLabel} ${viewport.label}: set a parent on ${setCount} selects, not the ${CARDS + 1} the criterion names`);
    }
    results[`${viewport.label}/parents-set`] = await page.evaluate(MEASURE, { epsilon: EPSILON });

    const opened = await page.evaluate(OPEN_QUICK_CREATES, { milestoneLabels });
    if (opened === 0) fail(`${armLabel} ${viewport.label}: no quick-create toggle to open`);
    results[`${viewport.label}/quick-create-open`] = await page.evaluate(MEASURE, { epsilon: EPSILON });

    // Loading, then the same page once the options land: R9's claim is that the
    // box does not move when 2,313 options arrive, which is only measurable as
    // the same control measured twice.
    await page.evaluate(BUILD, { ...args, state: "loading" });
    await settle(page);
    results[`${viewport.label}/loading`] = await page.evaluate(MEASURE, { epsilon: EPSILON });
    await page.evaluate(
      ({ labels: list }) => {
        for (const select of document.querySelectorAll("select.filter-select")) {
          select.disabled = false;
          for (const [i, label] of list.entries()) {
            const option = document.createElement("option");
            option.value = `v-${i}`;
            option.text = label;
            select.append(option);
          }
        }
        void document.body.offsetHeight;
      },
      { labels: parentLabels },
    );
    results[`${viewport.label}/loaded-after-wait`] = await page.evaluate(MEASURE, { epsilon: EPSILON });

    await page.evaluate(BUILD, { ...args, state: "empty" });
    await settle(page);
    results[`${viewport.label}/empty`] = await page.evaluate(MEASURE, { epsilon: EPSILON });

    await page.close();
  }
  return results;
}

// ------------------------------------------------------------------- the gate

process.on("uncaughtException", (err) => {
  if (err instanceof MeasurementUntrustworthy) {
    console.error(`probe-import-confirm-overflow: ${err.message}`);
    process.exit(1);
  }
  throw err;
});

checkFixtureFidelity();
checkVolume();

const [indexCss, primitivesCss] = stylesheets();
const {
  css: strippedIndexCss,
  found: ruleFound,
  rule: ruleText,
  qualified: ruleQualified,
} = stripConstraint(indexCss);

let chromium;
try {
  ({ chromium } = await import("playwright"));
} catch {
  fail("playwright is not installed. Run: npm install && npx playwright install chromium");
}

const browser = await chromium.launch();
let before;
let after;
try {
  before = await measureArm(browser, [strippedIndexCss, primitivesCss], "without the rule");
  after = await measureArm(browser, [indexCss, primitivesCss], "as on disk");
} catch (err) {
  await browser.close();
  if (err instanceof MeasurementUntrustworthy) {
    console.error(`probe-import-confirm-overflow: ${err.message}`);
    process.exit(1);
  }
  throw err;
}
await browser.close();

const problems = [];
function check(condition, message) {
  if (!condition) problems.push(message);
}

// (d) — fidelity. Checked on BOTH arms: a constraint that changed the panel's
// own width is a re-layout, which R3 and R4 both refuse.
for (const [armLabel, arm] of [["without", before], ["with", after]]) {
  for (const viewport of VIEWPORTS) {
    const row = arm[`${viewport.label}/arrival`];
    if (row?.missingPanel) {
      fail(`${armLabel} arm at ${viewport.label}: .import-confirm-modal is not in the fixture`);
    }
    const want = PANEL_WIDTH[viewport.label];
    check(
      Math.abs(row.panel.width - want) <= EPSILON,
      `${armLabel} arm at ${viewport.label}px: .import-confirm-modal measures ${row.panel.width.toFixed(3)}px, ` +
        `not the ${want}px the cascade produces — the fixture is not reproducing the panel, so no edge below is about it`,
    );
    check(
      row.viewportWidth === viewport.width,
      `${armLabel} arm: viewport reports ${row.viewportWidth}px, not the forced ${viewport.width}px`,
    );
    check(
      row.cards === CARDS && row.expandedCards === CARDS,
      `${armLabel} arm at ${viewport.label}: ${row.cards} cards, ${row.expandedCards} expanded — R1 measures ${CARDS} expanded`,
    );
    check(
      row.runningAnimations === 0,
      `${armLabel} arm at ${viewport.label}: ${row.runningAnimations} animation(s) still running — a rect read ` +
        "mid-`modal-panel-in` is the panel scaled 0.98 and the measurement is not reproducible",
    );
    check(
      row.constrained.length === 2 + CARDS * 2,
      `${armLabel} arm at ${viewport.label}: ${row.constrained.length} selects carry btn-secondary filter-select, ` +
        `not the ${2 + CARDS * 2} the fixture builds`,
    );
    const batchParent = row.constrained.find((select) => select.id === "batch-parent");
    check(
      batchParent?.options === VOLUME.parents + 1,
      `${armLabel} arm at ${viewport.label}: the batch parent select holds ${batchParent?.options} options, ` +
        `not the ${VOLUME.parents + 1} the live volume plus its placeholder`,
    );
  }
}

// (e) — the defect, reproduced before anything is certified.
check(
  ruleFound,
  "index.css states no rule constraining a select inside .import-bulk-milestone-row or " +
    ".import-preview-control-row, so both arms below measured the same stylesheet and this probe " +
    "cannot tell a fix from its absence (R4's rule is not written yet)",
);
check(
  !ruleFound || ruleQualified,
  "the constraint is scoped to those rows but is NOT element-qualified on `select`, so it also reaches the " +
    "`New milestone title` / `New feature title` text inputs `ImportQuickCreate` renders inside both rows. " +
    "What that costs is measured in the quick-create-open state below",
);

const beforeArrival = before["390/arrival"];
const worstBefore = Math.max(0, ...beforeArrival.overflowing.map((row) => row.past));
check(
  beforeArrival.overflowing.length > 0 && worstBefore >= OVERFLOW_FLOOR,
  `without the rule, the worst descendant at 390px sits ${worstBefore.toFixed(1)}px past the panel — under the ` +
    `${OVERFLOW_FLOOR}px floor. A probe that cannot see the defect cannot certify its fix`,
);
check(
  beforeArrival.overflowing.some((row) => row.tag === "select"),
  "without the rule, nothing that overflows at 390px is a <select> — the probe is measuring some other defect",
);

// R6 — the trio, read from the rule itself. Chromium ignores `overflow` on a
// native `<select>`, so the computed-style check above cannot see this half,
// and `ts_text_overflow_check.cjs` grades the stylesheet rather than the paint:
// an ellipsis with no hidden overflow is a dead ellipsis to it (:240), and
// nowrap+hidden with no ellipsis is a cut with no sign anything is missing
// (:246).
for (const declaration of ["overflow", "text-overflow", "white-space"]) {
  check(
    new RegExp(`(?:^|[;{])\\s*${declaration}\\s*:`, "m").test(ruleText),
    `the constraint rule declares no \`${declaration}\`; the gate is satisfied by the trio together and by nothing less`,
  );
}

// R1 — nothing past the panel edge, on arrival and once every card has a parent.
for (const state of ["arrival", "parents-set"]) {
  const row = after[`390/${state}`];
  const worst = row.overflowing
    .slice()
    .sort((a, b) => b.past - a.past)
    .slice(0, 5)
    .map((o) => `${o.tag}${o.id ? `#${o.id}` : ""}.${o.className.trim().replace(/\s+/g, ".")} +${o.past.toFixed(1)}px`);
  check(
    row.overflowing.length === 0,
    `at 390px, ${state}: ${row.overflowing.length} descendant(s) of .import-confirm-modal overflow it — ${worst.join(", ")}`,
  );
}

// R2 — every select truncates rather than sizing to its widest option, and the
// selected value is the select's own text so a screen reader still reads it all.
for (const state of ["arrival", "parents-set"]) {
  const row = after[`390/${state}`];
  const rowWidth = row.panel.width - BODY_PAD * 2;
  for (const select of row.constrained) {
    const where = `${select.id ?? select.role} at 390px, ${state}`;
    // The ellipsis and nowrap, computed. NOT `overflow`: Chromium forces
    // `overflow: visible` on a native `<select>` and ignores the author
    // declaration, measured this run, so a computed-overflow assertion here can
    // never pass however the rule is written. The declaration still has to be
    // in the block — `ts_text_overflow_check.cjs` reads the stylesheet, not the
    // computed style — and that half is asserted below from the rule's own text
    // and in importBatchDefaultsWidth.test.ts.
    check(
      select.textOverflow === "ellipsis" && select.whiteSpace === "nowrap",
      `${where}: text-overflow ${select.textOverflow}, white-space ${select.whiteSpace} — the selected value is ` +
        "not being end-truncated with an ellipsis",
    );
    check(
      select.right <= row.panel.right + EPSILON,
      `${where}: right edge ${select.right.toFixed(1)} past the panel's ${row.panel.right.toFixed(1)}`,
    );
    // R8's floor, as a floor rather than a tautology: `min(100%, 120px)` means
    // 120px unless the row itself is narrower, so the box must never be under
    // whichever of the two is smaller. A bare `min-width: 0` would collapse a
    // `flex: 1` basis-0 item to its arrow with no readable value.
    check(
      select.width >= Math.min(120, rowWidth) - EPSILON,
      `${where}: the select measures ${select.width.toFixed(1)}px, under the ${Math.min(120, rowWidth).toFixed(1)}px ` +
        "floor `min-width: min(100%, 120px)` states — a collapsed control shows no value at all",
    );
  }
}

// R7 — the milestone select still shares its wrapped line with `Apply to all`.
for (const state of ["arrival", "parents-set", "empty", "loading"]) {
  const row = after[`390/${state}`];
  check(
    row.applyToAllSharesLine === true,
    `at 390px, ${state}: the milestone select sits at offsetTop ${row.milestoneOffsetTop} and \`Apply to all\` at ` +
      `${row.applyToAllOffsetTop} — a constraint that pushes the button the select exists to feed onto its own ` +
      "line has traded one defect for another",
  );
}

// R3 — at 1440 the rows are structurally unchanged. The ONLY permitted
// difference is a select's own width.
{
  const was = before["1440/arrival"];
  const is = after["1440/arrival"];
  check(
    JSON.stringify(was.rowSignatures.map((s) => s.order)) === JSON.stringify(is.rowSignatures.map((s) => s.order)),
    "at 1440px the control order changed between the two arms, which R3 fails even if the overflow is gone — " +
      `${JSON.stringify(was.rowSignatures.map((s) => s.order))} became ${JSON.stringify(is.rowSignatures.map((s) => s.order))}`,
  );
  // The wrapped-line count may only FALL, and R3's "the same number of wrapped
  // lines" cannot hold at 1440 while R1 does. Measured: without the constraint
  // each per-card row wraps onto 2 lines, because a 1,427px select inside a
  // 598px row necessarily pushes its quick-create buttons off the first line.
  // Constrain the select and they fit beside it — 1 line. That IS the select's
  // own width shrinking to fit the panel, which R3 permits; the wrap count is
  // the consequence, not a second change. A row whose line count ROSE is the
  // re-layout R3 is guarding against, and that is what this asserts.
  for (const [i, signature] of is.rowSignatures.entries()) {
    const previous = was.rowSignatures[i];
    check(
      signature.lines <= previous.lines,
      `at 1440px row ${i} wraps onto ${signature.lines} lines with the constraint, up from ${previous.lines} — a ` +
        "constraint may only let controls back onto a line, never push one off",
    );
  }
  log(
    `1440px wrapped lines per row: ${was.rowSignatures.map((s) => s.lines).join("/")} without the rule, ` +
      `${is.rowSignatures.map((s) => s.lines).join("/")} with it`,
  );
  check(was.rowCount === is.rowCount, `at 1440px the row count changed from ${was.rowCount} to ${is.rowCount}`);
  for (const [i, select] of is.constrained.entries()) {
    const previous = was.constrained[i];
    const where = `${select.id ?? select.role} at 1440px`;
    check(select.fontSize === previous.fontSize, `${where}: font-size went from ${previous.fontSize} to ${select.fontSize}`);
    check(select.padding === previous.padding, `${where}: padding went from ${previous.padding} to ${select.padding}`);
    check(
      select.options === previous.options &&
        select.firstOption === previous.firstOption &&
        select.lastOption === previous.lastOption,
      `${where}: the option list changed — ${previous.options} options became ${select.options}`,
    );
  }
  // The ticket's "on desktop (1440px) nothing overflows" is NOT assumed. Both
  // arms are recorded, and what they found is printed below whichever way it
  // went.
  log(
    `1440px: ${was.overflowing.length} descendant(s) overflowed without the rule ` +
      `(worst +${Math.max(0, ...was.overflowing.map((o) => o.past)).toFixed(1)}px), ` +
      `${is.overflowing.length} with it`,
  );
  check(
    is.overflowing.length === 0,
    `at 1440px, ${is.overflowing.length} descendant(s) still overflow the 640px panel with the rule in place`,
  );
}

// R9 — the box measures the same before and after 2,313 options land.
{
  const loading = after["390/loading"];
  const loaded = after["390/loaded-after-wait"];
  for (const id of ["batch-milestone", "batch-parent"]) {
    const was = loading.constrained.find((select) => select.id === id);
    const is = loaded.constrained.find((select) => select.id === id);
    check(was?.disabled === true, `at 390px while loading, ${id} is not disabled`);
    check(
      was && is && Math.abs(was.width - is.width) <= EPSILON,
      `${id} measured ${was?.width.toFixed(1)}px while loading and ${is?.width.toFixed(1)}px once the options ` +
        "landed — the constraint is meant to be a floor and a cap rather than a content-derived size, so nothing shifts",
    );
  }
  check(
    loading.constrained.every((select) => select.right <= loading.panel.right + EPSILON),
    "at 390px the loading placeholders already overflow the panel, so the operator sees the shift the constraint exists to prevent",
  );
  const placeholders = loading.constrained.map((select) => select.selectedText);
  check(
    placeholders.includes(COPY.loadingMilestone) && placeholders.includes(COPY.loadingParent),
    `the loading placeholders are not verbatim: expected ${COPY.loadingMilestone} and ${COPY.loadingParent}`,
  );
}

// R10 — the empty states fit the row, truncate with their own ellipsis, and
// leave the quick-create buttons they name on the row beside them.
{
  const row = after["390/empty"];
  const texts = row.constrained.map((select) => select.selectedText);
  for (const copy of [COPY.emptyParent, COPY.emptyMilestone, COPY.cardEmptyMilestone, COPY.cardEmptyParent]) {
    check(texts.includes(copy), `the empty state does not read ${JSON.stringify(copy)} verbatim`);
  }
  check(
    row.overflowing.length === 0,
    `at 390px the empty state overflows the panel by ${Math.max(0, ...row.overflowing.map((o) => o.past)).toFixed(1)}px`,
  );
  check(
    row.quickCreateToggles > 0 && row.applyToAllSharesLine === true,
    "the empty state's way out — the quick-create buttons beside the select — is not on the row with it",
  );
}

// Out of scope, measured rather than asserted: the control the operator TYPES
// into must not take the ellipsis. This is the regression a descendant
// `.filter-select` selector would ship, and it is in the DOM only after
// `+ Milestone` is clicked.
{
  const row = after["390/quick-create-open"];
  const typed = row.typed.filter((control) => control.role === "quick-title");
  check(typed.length > 0, "the quick-create-open state built no quick-create title input, so the regression is unmeasured");
  for (const control of typed) {
    check(
      control.textOverflow !== "ellipsis",
      "the quick-create title input took an end-ellipsis — the tail of a title the operator just typed is hidden " +
        "whenever focus leaves it. The selector must be element-qualified on `select`",
    );
  }
  check(
    row.overflowing.length === 0,
    `with every quick-create open at 390px, ${row.overflowing.length} descendant(s) overflow the panel`,
  );
}

for (const message of problems) console.error(`probe-import-confirm-overflow: ${message}`);

const report = {
  panel: Object.fromEntries(
    VIEWPORTS.map((v) => [v.label, after[`${v.label}/arrival`].panel.width]),
  ),
  rowWidthAt390: after["390/arrival"].panel.width - BODY_PAD * 2,
  overflowingWithoutRule: Object.fromEntries(
    VIEWPORTS.map((v) => [v.label, before[`${v.label}/arrival`].overflowing.length]),
  ),
  overflowingWithRule: Object.fromEntries(
    VIEWPORTS.map((v) => [v.label, after[`${v.label}/arrival`].overflowing.length]),
  ),
  descendantsSwept: after["390/arrival"].descendants,
};
console.log(JSON.stringify(report));

if (problems.length > 0) process.exit(1);
log(
  `all states agree: ${report.descendantsSwept} descendants swept at 390 and 1440, on arrival, with a parent on ` +
    `all ${CARDS} cards, while loading, empty, and with every quick-create open`,
);
