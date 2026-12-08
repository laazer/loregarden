/**
 * Criterion 5: how a refused source delete is read off the error.
 *
 * `DELETE /api/reference-library/{source_id}` answers a `JSONResponse` carrying
 * `{"detail": "<sentence>", "reading_pass": {...}}` when a pass of the source is
 * dispatched. The criterion is explicit about what keys the parse:
 *
 *   > The client parses it by the **presence of `reading_pass` on
 *   > `ApiError.payload`** [...] and returns `null` when it is absent — never
 *   > keyed on `errorStatus(error) === 409`, because the status that carries a
 *   > refusal is the server's to choose.
 *
 * `ReferenceLibraryTab.test.tsx` drives the refusal end-to-end, but every error
 * it builds is a 409 that also carries `reading_pass`. Those two conditions
 * never come apart there, so an implementation keyed on the status passes it.
 * The two cases that separate them are the point of this file, and they mirror
 * `components/studio/__tests__/agentDeleteRefusal.test.ts`, which binds the same
 * contract for `DELETE /api/studio/agents/{slug}` — the precedent criterion 5
 * names.
 *
 * Nothing here asserts the sentence's wording: no document pins it, and the
 * server composes it from the pass ordinal, its carrier and its age.
 */

import { ApiError } from "../../../api/http";
import { readSourceDeleteRefusal } from "../sourceDeleteRefusal";

/** The structured half, exactly as criterion 5 lists its keys. */
const READING_PASS = {
  id: "pass-25",
  ordinal: 25,
  carrier_ticket_external_id: "lg-survey-f-3",
  dispatched_at: "2026-11-02T05:00:00",
  dispatched_age: "3 hours",
};

const DETAIL =
  "Pass 25 of coolify has been dispatched for 3 hours, carried by lg-survey-f-3. " +
  "Deleting is refused while a pass is running.";

describe("readSourceDeleteRefusal", () => {
  it("reads the pass off the error body", () => {
    // Built with no status at all, the way the precedent's test does: the body
    // is the whole input to the parse.
    const refusal = readSourceDeleteRefusal({
      payload: { detail: DETAIL, reading_pass: READING_PASS },
    });

    expect(refusal?.detail).toBe(DETAIL);
    expect(refusal?.reading_pass.ordinal).toBe(25);
    expect(refusal?.reading_pass.carrier_ticket_external_id).toBe("lg-survey-f-3");
    expect(refusal?.reading_pass.dispatched_age).toBe("3 hours");
    expect(refusal?.reading_pass.dispatched_at).toBe("2026-11-02T05:00:00");
    expect(refusal?.reading_pass.id).toBe("pass-25");
  });

  it("reads a refusal the server did not send as 409", () => {
    // The load-bearing half of "never keyed on errorStatus(error) === 409". The
    // status a refusal rides on is the server's to choose, and this surface must
    // not go quietly blind the day it changes. An implementation that checks the
    // status first returns null here and the operator loses the only place the
    // reason was shown.
    for (const status of [400, 423, 503]) {
      const refusal = readSourceDeleteRefusal(
        new ApiError(status, "refused", undefined, {
          detail: DETAIL,
          reading_pass: READING_PASS,
        }),
      );
      expect(refusal?.reading_pass.ordinal).toBe(25);
    }
  });

  it("is null for a 409 that carries no reading pass", () => {
    // The other half. A 409 is an ordinary conflict until it names a pass —
    // a stale revision, a concurrent write. Rendering the in-modal "a pass is
    // being read now" note for one of those states a reason that is not true.
    expect(
      readSourceDeleteRefusal(
        new ApiError(409, "conflict", undefined, {
          detail: "The source changed while you were looking at it.",
        }),
      ),
    ).toBeNull();
  });

  it("is null for a failure that carried no body at all", () => {
    // A 500, a dropped connection, the 404 of a source somebody else deleted.
    // These go to `describeError`, which is the caller's other branch.
    expect(readSourceDeleteRefusal(new ApiError(500, "boom", undefined, undefined))).toBeNull();
    expect(readSourceDeleteRefusal(new Error("offline"))).toBeNull();
    expect(readSourceDeleteRefusal(null)).toBeNull();
    expect(readSourceDeleteRefusal(undefined)).toBeNull();
  });

  it("is null when reading_pass is present but not an object", () => {
    // Mirrors the precedent's guard. A truthy non-object would otherwise build a
    // refusal whose every field reads `undefined`, and the note would render the
    // word "undefined" at an operator mid-delete.
    for (const bad of ["yes", 1, true, []]) {
      expect(
        readSourceDeleteRefusal({ payload: { detail: DETAIL, reading_pass: bad } }),
      ).toBeNull();
    }
  });

  it("still carries a sentence when the server sent no detail", () => {
    // The structured half is what decides the refusal; the sentence is what the
    // note shows. A blank one would render an empty alert, so the helper falls
    // back. The wording is not asserted — no document pins it.
    const refusal = readSourceDeleteRefusal({
      payload: { detail: "   ", reading_pass: READING_PASS },
    });

    expect(refusal).not.toBeNull();
    expect(refusal?.detail.trim().length).toBeGreaterThan(0);
  });
});
