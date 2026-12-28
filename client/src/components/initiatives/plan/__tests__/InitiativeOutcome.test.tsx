/**
 * lg-carry-product-896 · spec `9ccf9540` R10 (acceptance criteria 8-12) — the
 * Outcome tab beside Friction on `/initiatives/:initiativeId`.
 *
 * The panel answers one question: "what has this initiative completed that
 * turned out to be wrong, and is its falling friction count progress or
 * abandonment?" Everything here is one clause of that sentence.
 *
 * The five tests AC12 names by name are all present and are named as it names
 * them. Three of them exist because the panel's failure mode is REASSURANCE
 * rather than a blank pane:
 *
 *  - "the empty state with the reading band still present" — with no records,
 *    every window difference is zero. A panel that hides the band when there is
 *    nothing to put in it removes the only line that says the number means
 *    nothing yet, and the operator reads an empty table as a clean bill.
 *  - "'Not enough data' on an empty outcome signal" — the same failure one layer
 *    down, and the state this surface actually ships in (measured on the live
 *    database 2026-12-16: 0 wrong results in both windows).
 *  - "'May be measuring abandonment' with its numbers rendered" — the word
 *    without the arithmetic is an assertion the operator cannot check.
 *
 * Two structural tests back them up. The panel renders the server's `reading`
 * verbatim and derives nothing: a case here feeds counts whose arithmetic
 * contradicts the reading, and asserts the SERVER's word wins — a client that
 * recomputed would print the other one and would pass every other test in this
 * file. And the panel takes the plan payload as a prop and calls no API
 * function, so a background refetch of the 30-second poll changes no text here.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { api } from "../../../../api/client";
import type {
  OutcomeRollUp,
  WrongResultRow,
} from "../../../../api/initiativeApi";
import { InitiativeOutcome } from "../InitiativeOutcome";

jest.mock("../../../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

/** AC9's cap, reused from the Friction tab deliberately. */
const ROWS_PER_GROUP = 12;

/** AC11, verbatim. A paraphrase here would let the copy drift silently. */
const EMPTY =
  "No wrong result has been recorded under this initiative yet. An agent records one during " +
  "any run, against a ticket the pipeline already completed; recording one never reopens that " +
  "ticket. Records appear here grouped by the workspace that owns the fix.";

function row(overrides: Partial<WrongResultRow> = {}): WrongResultRow {
  return {
    result_key: "the-suite-collected-nothing-abc123",
    ticket_id: "t-1",
    ticket_external_id: "lg-build-verification-521",
    what_was_wrong: "the suite exited 0 after collecting no tests at all",
    criterion: "The suite fails when it collects no tests",
    completed_by: "run:run_fb479e",
    discovered_by: "later_test",
    how_discovered:
      "a later ticket added one test and found the suite had never collected any",
    could_a_check_have_caught_it: true,
    first_seen_at: "2026-12-10T10:00:00Z",
    ...overrides,
  };
}

function rollup(overrides: Partial<OutcomeRollUp> = {}): OutcomeRollUp {
  return {
    groups: [],
    total_results: 0,
    uncovered_by_any_criterion: 0,
    window_days: 21,
    current: {
      friction_records: 0,
      wrong_results: 0,
      uncovered_by_any_criterion: 0,
      abandoned: 0,
    },
    previous: {
      friction_records: 0,
      wrong_results: 0,
      uncovered_by_any_criterion: 0,
      abandoned: 0,
    },
    reading: "not_enough_data",
    ...overrides,
  };
}

function grouped(
  rows: WrongResultRow[],
  slug = "loregarden",
): Partial<OutcomeRollUp> {
  return {
    groups: [
      { workspace_slug: slug, result_count: rows.length, results: rows },
    ],
    total_results: rows.length,
    uncovered_by_any_criterion: rows.filter((r) => !r.criterion).length,
  };
}

function show(outcome: OutcomeRollUp) {
  return render(
    <MemoryRouter>
      <InitiativeOutcome outcome={outcome} />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
});

// ========================================================================== //
// The five AC12 names by name
// ========================================================================== //

test("the empty state with the reading band still present", () => {
  show(rollup());

  expect(screen.getByText(EMPTY)).toBeInTheDocument();
  // The band is ABOVE the empty copy and stays there: it is the line that says
  // a falling friction count cannot yet be read as progress, and it is needed
  // most in exactly the state where there is nothing else on screen.
  expect(screen.getByText("Not enough data")).toBeInTheDocument();
  expect(
    screen.getByText(
      /nothing has been recorded in either window, so a falling friction count cannot be read as progress/i,
    ),
  ).toBeInTheDocument();
  // Nothing to filter, so neither control is rendered (AC11).
  expect(
    screen.queryByRole("checkbox", {
      name: /uncovered by any criterion only/i,
    }),
  ).toBeNull();
  expect(screen.queryByRole("textbox")).toBeNull();
});

test("a populated group", () => {
  show(
    rollup({
      ...grouped([
        row(),
        row({
          result_key: "k2",
          ticket_external_id: "lg-workflow-integrity-848",
        }),
      ]),
      current: {
        friction_records: 2,
        wrong_results: 2,
        uncovered_by_any_criterion: 0,
        abandoned: 1,
      },
      previous: {
        friction_records: 4,
        wrong_results: 3,
        uncovered_by_any_criterion: 1,
        abandoned: 1,
      },
      reading: "progress",
    }),
  );

  // A real <table>, because these are records a reader compares across.
  const table = screen.getByRole("table");
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((h) => h.textContent),
  ).toEqual([
    "Ticket",
    "Criterion claimed",
    "Completed by",
    "Discovered by",
    "First seen",
  ]);
  // One <h3> per group, naming the slug and its row count.
  expect(
    screen.getByRole("heading", { level: 3, name: /loregarden/ }),
  ).toHaveTextContent("2");
  // The ticket's external id links to the ticket — the one action a row leads to.
  expect(
    screen.getByRole("link", { name: "lg-build-verification-521" }),
  ).toHaveAttribute(
    "href",
    expect.stringContaining("lg-build-verification-521"),
  );
  // AC2's three answers, read back in place on the always-rendered sub-row.
  expect(
    screen.getAllByText(
      "the suite exited 0 after collecting no tests at all",
    )[0],
  ).toBeInTheDocument();
  expect(
    screen.getAllByText(/Discovered: a later ticket added one test/)[0],
  ).toBeInTheDocument();
  expect(
    screen.getAllByText("A check in the pipeline could have caught this")[0],
  ).toBeInTheDocument();
});

test("'Not enough data' on an empty outcome signal", () => {
  // Friction fell by half and nothing else moved. The arithmetic alone reads
  // like progress; with no wrong results in either window there is nothing
  // behind the zero, and progress is the one word this must never print.
  show(
    rollup({
      ...grouped([]),
      current: {
        friction_records: 2,
        wrong_results: 0,
        uncovered_by_any_criterion: 0,
        abandoned: 27,
      },
      previous: {
        friction_records: 4,
        wrong_results: 0,
        uncovered_by_any_criterion: 0,
        abandoned: 3,
      },
      reading: "not_enough_data",
    }),
  );

  expect(screen.getByText("Not enough data")).toBeInTheDocument();
  expect(screen.queryByText("Progress")).toBeNull();
});

test("'May be measuring abandonment' with its numbers rendered", () => {
  show(
    rollup({
      ...grouped([row()]),
      current: {
        friction_records: 2,
        wrong_results: 5,
        uncovered_by_any_criterion: 3,
        abandoned: 27,
      },
      previous: {
        friction_records: 9,
        wrong_results: 4,
        uncovered_by_any_criterion: 1,
        abandoned: 3,
      },
      reading: "may_be_measuring_abandonment",
    }),
  );

  const band = screen
    .getByText("May be measuring abandonment")
    .closest("*") as HTMLElement;
  const text =
    (band.textContent ?? "") + (band.parentElement?.textContent ?? "");
  // The word never appears without the arithmetic that produced it: both
  // windows' friction counts, both wrong-result counts, both abandoned counts,
  // and the window length.
  for (const figure of ["2", "9", "5", "4", "27", "3", "21"]) {
    expect(text).toContain(figure);
  }
});

test("a blank criterion rendering as 'No criterion covered it'", () => {
  show(
    rollup({
      ...grouped([row({ criterion: "" })]),
      current: {
        friction_records: 1,
        wrong_results: 1,
        uncovered_by_any_criterion: 1,
        abandoned: 0,
      },
      previous: {
        friction_records: 1,
        wrong_results: 1,
        uncovered_by_any_criterion: 0,
        abandoned: 0,
      },
      reading: "progress",
    }),
  );

  // Emphasised, never an empty cell: the blank is the point, not missing data,
  // and an empty cell reads as "we did not record this".
  const cell = screen.getByText("No criterion covered it");
  expect(cell).toBeInTheDocument();
  expect(cell.closest("em, strong, [data-uncovered]")).not.toBeNull();
});

// ========================================================================== //
// The structural tests the five rest on
// ========================================================================== //

test("the panel prints the server's reading and derives none of its own", async () => {
  // The counts here say "friction fell, outcome worse", which the rule would
  // read as abandonment. The server says `progress`. A client that recomputed
  // would print the other word, and would pass every other test in this file.
  show(
    rollup({
      ...grouped([row()]),
      current: {
        friction_records: 1,
        wrong_results: 9,
        uncovered_by_any_criterion: 9,
        abandoned: 9,
      },
      previous: {
        friction_records: 9,
        wrong_results: 1,
        uncovered_by_any_criterion: 1,
        abandoned: 1,
      },
      reading: "progress",
    }),
  );

  expect(screen.getByText("Progress")).toBeInTheDocument();
  expect(screen.queryByText("May be measuring abandonment")).toBeNull();
});

test("the panel issues no read of its own", () => {
  show(rollup(grouped([row()])));

  // It takes the already-polled plan payload as a prop (R10.3). Any call here
  // would be a second read of data already on screen, and a failing one would
  // need a second failure notice the design rules out.
  for (const call of Object.values(mockApi)) {
    if (typeof call === "function") expect(call).not.toHaveBeenCalled();
  }
});

test("the verdict word is not carried by colour alone", () => {
  show(rollup({ ...grouped([row()]), reading: "progress" }));

  // WCAG AA: the word itself is the signal. A build that rendered a coloured
  // dot and no text passes a snapshot and fails a person who cannot see the
  // difference between two greens.
  expect(screen.getByText("Progress").textContent?.trim()).toBe("Progress");
});

test("the active sort header carries aria-sort and defaults to first seen descending", () => {
  show(
    rollup(
      grouped([
        row(),
        row({ result_key: "k2", first_seen_at: "2026-12-01T10:00:00Z" }),
      ]),
    ),
  );

  const header = screen.getByRole("columnheader", { name: /first seen/i });
  expect(header).toHaveAttribute("aria-sort", "descending");
  const others = screen
    .getAllByRole("columnheader")
    .filter((h) => !/first seen/i.test(h.textContent ?? ""));
  expect(
    others.every(
      (h) =>
        !h.getAttribute("aria-sort") || h.getAttribute("aria-sort") === "none",
    ),
  ).toBe(true);
});

test("a group past the cap shows twelve rows and offers the rest", () => {
  const many = Array.from({ length: ROWS_PER_GROUP + 3 }, (_unused, n) =>
    row({ result_key: `k${n}`, ticket_external_id: `lg-outcome-${n}` }),
  );

  show(rollup(grouped(many)));

  expect(screen.getAllByRole("link", { name: /^lg-outcome-/ })).toHaveLength(
    ROWS_PER_GROUP,
  );
  expect(
    screen.getByRole("button", {
      name: `Show all ${many.length} records in loregarden`,
    }),
  ).toBeInTheDocument();
});

test("the uncovered-only filter selects exactly the blank-criterion rows", async () => {
  const user = userEvent.setup();
  show(
    rollup(
      grouped([
        row({ result_key: "covered", ticket_external_id: "lg-covered-1" }),
        row({
          result_key: "uncovered",
          ticket_external_id: "lg-uncovered-1",
          criterion: "",
        }),
      ]),
    ),
  );

  await user.click(
    screen.getByRole("checkbox", { name: /uncovered by any criterion only/i }),
  );

  expect(screen.queryByRole("link", { name: "lg-covered-1" })).toBeNull();
  expect(
    screen.getByRole("link", { name: "lg-uncovered-1" }),
  ).toBeInTheDocument();
});

test("a row with no check that could have caught it says so rather than staying silent", () => {
  show(rollup(grouped([row({ could_a_check_have_caught_it: false })])));

  // Both answers are printed. An implementation that renders the line only when
  // the boolean is true leaves the reader unable to tell "no check could have
  // caught it" from "nobody recorded an answer" — AC2 carries it as a boolean
  // precisely so there is no third state.
  expect(
    screen.getByText("No check in the pipeline could have caught it"),
  ).toBeInTheDocument();
  expect(
    screen.queryByText("A check in the pipeline could have caught this"),
  ).toBeNull();
});

test("the sub-row is always rendered and sits behind no disclosure", () => {
  show(rollup(grouped([row()])));

  // No <details>, no expand button: AC9 says always rendered. A disclosure here
  // would hide the three answers AC2 exists to collect behind a click, and the
  // keyboard order AC11 pins has no step for one.
  expect(document.querySelectorAll("details")).toHaveLength(0);
  expect(
    screen.queryByRole("button", { name: /expand|show details/i }),
  ).toBeNull();
});

test("the keyboard order is filter, uncovered-only, the five sort buttons, then the rows", async () => {
  const user = userEvent.setup();
  show(
    rollup(
      grouped(
        Array.from({ length: ROWS_PER_GROUP + 1 }, (_unused, n) =>
          row({ result_key: `k${n}`, ticket_external_id: `lg-outcome-${n}` }),
        ),
      ),
    ),
  );

  // AC11 pins this order. Asserted by TABBING rather than by querying, because
  // DOM order and focus order part company the moment anything carries a
  // tabIndex — and the panel is read-only, so every stop here is navigation.
  const reached: string[] = [];
  for (let n = 0; n < 9; n += 1) {
    await user.tab();
    const active = document.activeElement as HTMLElement | null;
    reached.push(
      `${active?.tagName}:${(active?.textContent ?? "").slice(0, 24)}`,
    );
  }

  expect(reached[0]).toMatch(/^INPUT/);
  expect(reached[1]).toMatch(/^INPUT/);
  expect(reached.slice(2, 7).join("|")).toMatch(/Ticket/);
  expect(reached.slice(2, 7).join("|")).toMatch(/First seen/);
  expect(reached[7]).toMatch(/^A:lg-outcome-/);
});

test("the panel carries no ux-ok waiver, because its five states are decided", () => {
  // R10.2. A waiver here is a signal the implementer departed from the
  // ui-design stage's decisions, not a judgement call: all five states and the
  // copy for each are settled in ux_answers 84c2bd07. The gate would accept a
  // waiver with any reason at all, so the gate cannot close this criterion.
  const source = readFileSync(
    join(__dirname, "..", "InitiativeOutcome.tsx"),
    "utf8",
  );

  expect(source).not.toMatch(/ux-ok:/);
});

// ========================================================================== //
// The break pass: the three controls nothing exercised, and the order they
// claim to impose. Each test names the mutation it kills.
// ========================================================================== //

test("clicking a sort header reorders the rows and not only the aria-sort", async () => {
  const user = userEvent.setup();

  // THE MUTATION THIS KILLS. The default-sort test above asserts `aria-sort` on
  // the active header and nothing else, so a panel whose header buttons set the
  // sort state and whose rows ignore it passes every other test in this file —
  // and it is the natural shape, because the sort state and the comparator are
  // written in different functions. The operator then gets a header that says
  // "sorted by Ticket, ascending" over rows in the server's order, which is
  // worse than an unsortable table: it makes a claim about the order that is
  // false, and nothing on screen contradicts it.
  show(
    rollup(
      grouped([
        row({ result_key: "k-b", ticket_external_id: "lg-outcome-b" }),
        row({ result_key: "k-a", ticket_external_id: "lg-outcome-a" }),
      ]),
    ),
  );

  const ticketIds = () =>
    screen
      .getAllByRole("link", { name: /^lg-outcome-/ })
      .map((link) => link.textContent);

  await user.click(screen.getByRole("button", { name: "Ticket" }));
  expect(ticketIds()).toEqual(["lg-outcome-a", "lg-outcome-b"]);
  expect(screen.getByRole("columnheader", { name: /ticket/i })).toHaveAttribute(
    "aria-sort",
    "ascending",
  );

  // A second click on the same header reverses it, rather than re-applying the
  // same direction: a toggle that only ever sorts one way leaves four of the
  // five columns with no way back to the order the operator arrived with.
  await user.click(screen.getByRole("button", { name: "Ticket" }));
  expect(ticketIds()).toEqual(["lg-outcome-b", "lg-outcome-a"]);
  expect(screen.getByRole("columnheader", { name: /ticket/i })).toHaveAttribute(
    "aria-sort",
    "descending",
  );
});

test("the client's own order is total, so a poll cannot swap two rows of one age", async () => {
  const user = userEvent.setup();

  // THE MUTATION THIS KILLS. `compare` tie-breaks on `result_key`, and dropping
  // that tie-break leaves a comparator returning 0 for two rows of equal value —
  // after which the order is whatever `Array.prototype.sort` does with them.
  // The server's order is total for exactly this reason (R6.3 asserts it there),
  // and the client re-sorts, so a partial comparator here reintroduces the
  // defect the server-side total order was written to prevent: rows that move
  // under the operator between 30-second polls.
  //
  // Three rows sharing a `completed_by`, sorted by that column: every pair ties
  // on the sort key, so the result is the tie-break alone.
  show(
    rollup(
      grouped([
        row({ result_key: "k-3", ticket_external_id: "lg-outcome-3" }),
        row({ result_key: "k-1", ticket_external_id: "lg-outcome-1" }),
        row({ result_key: "k-2", ticket_external_id: "lg-outcome-2" }),
      ]),
    ),
  );

  await user.click(screen.getByRole("button", { name: "Completed by" }));

  expect(
    screen
      .getAllByRole("link", { name: /^lg-outcome-/ })
      .map((link) => link.textContent),
  ).toEqual(["lg-outcome-1", "lg-outcome-2", "lg-outcome-3"]);
});

test("typing in the filter narrows the rows and drops a group it emptied", async () => {
  const user = userEvent.setup();

  // THE MUTATION THIS KILLS. The filter input is rendered and tabbed to by two
  // tests above; neither types into it. An `onChange` that stores the text and a
  // `matchesFilter` that returns `true` unconditionally would pass both — and
  // this control is not decoration. AC8's measured ceiling is ~145 rows in four
  // groups, which is past `usabilityCheck`'s long-list threshold: the filter is
  // what makes the panel usable at its real size, and a filter that silently
  // matches everything tells the operator their term found every record.
  show(
    rollup({
      groups: [
        {
          workspace_slug: "loregarden",
          result_count: 1,
          results: [row({ result_key: "k-lg", ticket_external_id: "lg-kept-1" })],
        },
        {
          workspace_slug: "tinkercg",
          result_count: 1,
          results: [row({ result_key: "k-tin", ticket_external_id: "tin-dropped-1" })],
        },
      ],
      total_results: 2,
    }),
  );

  await user.type(screen.getByRole("textbox"), "lg-kept");

  expect(screen.getByRole("link", { name: "lg-kept-1" })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "tin-dropped-1" })).toBeNull();
  // A group the filter emptied is not rendered as a heading with a nought
  // beside it: the operator asked to see what matches, not what does not.
  expect(screen.queryByText("tinkercg")).toBeNull();
  // And the count line says how much of the whole it is showing, so a filter
  // that found one of two records cannot be read as an initiative with one.
  expect(screen.getByText(/1 of 2 records/)).toBeInTheDocument();
});

test("'Show all' reveals the rest of the group rather than only naming them", async () => {
  const user = userEvent.setup();
  const many = Array.from({ length: ROWS_PER_GROUP + 3 }, (_unused, n) =>
    row({ result_key: `k${n}`, ticket_external_id: `lg-outcome-${n}` }),
  );

  // THE MUTATION THIS KILLS. The cap test above asserts twelve rows and a button
  // with the right label; it never clicks it. A button whose `onClick` is
  // missing, or whose state the table does not read, passes that test and
  // leaves the remaining records unreachable — with a control on screen
  // promising otherwise. AC8 requires the cap and its escape from the first
  // render precisely so this path is never introduced at a threshold crossing,
  // and an escape that does not escape is the same dead end with a button on it.
  show(rollup(grouped(many)));

  await user.click(
    screen.getByRole("button", {
      name: `Show all ${many.length} records in loregarden`,
    }),
  );

  expect(screen.getAllByRole("link", { name: /^lg-outcome-/ })).toHaveLength(
    many.length,
  );
  // The escape is spent: a control that stays on screen after doing its one job
  // reads as having failed.
  expect(screen.queryByRole("button", { name: /^Show all/ })).toBeNull();
});

test("a reading the panel has not been taught is printed, never mapped or defaulted", () => {
  // THE MUTATION THIS KILLS, and the one silent failure available on this
  // surface. `READING_WORD[reading] ?? reading` is one character from
  // `?? "Not enough data"` or `?? "Progress"`, and no test distinguishes them:
  // every other case here feeds one of the three real members.
  //
  // `OutcomeReading` has exactly three members and no default, so a fourth
  // reaching the client is a server change this panel has not been taught.
  // Printing the raw token says so. Falling back to "Not enough data" would
  // read as a measured answer, and falling back to "Progress" is the exact
  // failure — an unearned verdict of success — that this whole ticket exists to
  // remove. Pinned here because the ui-design stage's decision and the no-silent-
  // failures rule agree, and the enum's own docstring names the alternative as
  // "a default nobody chose".
  show(
    rollup({
      ...grouped([row()]),
      reading: "measuring_something_else_entirely",
    }),
  );

  expect(
    screen.getByText("measuring_something_else_entirely"),
  ).toBeInTheDocument();
  expect(screen.queryByText("Progress")).toBeNull();
  expect(screen.queryByText("Not enough data")).toBeNull();
});
