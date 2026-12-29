/**
 * D7: "the result lands back on the reader: the chip re-renders from the
 * response".
 *
 * `ReaderHost` keeps `writtenFreshness` for exactly that, and its own comment
 * says so — "without this the chip would keep showing the state the operator
 * just fixed". The header chip reads `document.freshness` instead, which a
 * re-anchor never touches, so the state the operator just repaired stays on
 * screen while the `Re-anchor…` button (which does read the written value)
 * disappears: a Drifted chip with nothing left to act on it.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { api } from "../../../api/client";
import type { DocumentFreshness } from "../../../api/types";
import { useReaderStore } from "../../../state/readerStore";
import { useToastStore } from "../../../state/toastStore";
import { ReaderHost } from "../ReaderHost";

jest.mock("../../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

const DRIFTED: DocumentFreshness = {
  state: "drifted",
  anchored_at: "2026-12-10T00:00:00Z",
  anchor_count: 7,
  drifts: [{ path: "server/loregarden/services/gates/gate_runner.py", drift: "changed" }],
  foreign_citations: [],
  reason: "1 of 7 anchored files has changed",
};

const FRESH: DocumentFreshness = {
  state: "fresh",
  anchored_at: "2026-12-29T00:00:00Z",
  anchor_count: 7,
  drifts: [],
  foreign_citations: [],
  reason: "every anchored file still holds the content it was anchored to",
};

it("re-renders the header chip from the re-anchor response", async () => {
  mockApi.reanchorDocument = jest
    .fn()
    .mockResolvedValue({ artifact_id: "a1", freshness: FRESH });

  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ReaderHost />
    </QueryClientProvider>,
  );
  act(() =>
    useReaderStore.getState().open({
      id: "a1",
      ticketId: "t1",
      title: "Prior art — widget rendering",
      subtitle: "finding · 2026-12-10",
      content: "# Widget rendering",
      freshness: DRIFTED,
    }),
  );

  const heading = document.querySelector(".reader-heading") as HTMLElement;
  expect(heading.querySelector(".status-chip")!.textContent).toMatch(/^Drifted ·/);

  await userEvent.click(screen.getByRole("button", { name: /Re-anchor…/ }));
  await userEvent.type(
    await screen.findByLabelText(/Why, if the body has not changed/),
    "rewrote the provider paragraph",
  );
  await userEvent.click(
    await screen.findByRole("button", { name: /Re-anchor this document/ }),
  );

  await waitFor(() => expect(mockApi.reanchorDocument).toHaveBeenCalled());

  // The state the operator just repaired must not still be on screen.
  await waitFor(() =>
    expect(
      (document.querySelector(".reader-heading") as HTMLElement).querySelector(".status-chip")!
        .textContent,
    ).toMatch(/^Fresh ·/),
  );
});

/**
 * lg-code-knowledge-1189, review (visual_qa): a successful re-anchor that does
 * not change the STATE must still be acknowledged.
 *
 * D7 decided the acknowledgement: "the result lands back on the reader: the chip
 * re-renders from the response, and a toast says `Re-anchored against 7 files.`"
 * Only the first half was built. The chip is the whole acknowledgement, so when
 * the repaired state reads the same word as the broken one the operator gets
 * nothing at all.
 *
 * This is the COMMON case and not a corner: measured on the live corpus,
 * 5,616 of 6,635 citations name files in outside repositories, so a re-anchor
 * re-derives the local anchors and the document stays UNANCHORED pending a
 * per-document attestation the panel cannot carry. Driven in Chromium against a
 * snapshot of the real corpus (document 7c9f67fa, 1 local anchor, 2 foreign
 * citations): POST 200 wrote anchor_count 1 and an anchored_at, the modal
 * closed, and the chip, the header and the page were byte-identical to before —
 * no toast, nothing anywhere saying the word "Re-anchored". An operator cannot
 * tell the write from a dead button, and clicks it again.
 *
 * Asserted on the toast store rather than on one spelling of the copy: any
 * visible acknowledgement naming the act satisfies it.
 */
it("acknowledges a re-anchor whose state did not change", async () => {
  const UNANCHORED_AFTER: DocumentFreshness = {
    state: "unanchored",
    anchored_at: "2026-12-29T00:00:00Z",
    anchor_count: 1,
    drifts: [],
    foreign_citations: ["graphify/reflect.py", "graphify/hooks.py"],
    reason:
      "2 citation(s) resolve to no file tracked here and nobody has attested that they name another repository",
  };
  const UNANCHORED_BEFORE: DocumentFreshness = {
    ...UNANCHORED_AFTER,
    anchored_at: null,
    anchor_count: 0,
    reason: "this document has never been anchored to any source",
  };

  useToastStore.setState({ toasts: [] });
  mockApi.reanchorDocument = jest
    .fn()
    .mockResolvedValue({ artifact_id: "a2", freshness: UNANCHORED_AFTER });

  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ReaderHost />
    </QueryClientProvider>,
  );
  act(() =>
    useReaderStore.getState().open({
      id: "a2",
      ticketId: "t1",
      title: "Prior art — reference survey",
      subtitle: "finding · 2026-12-28",
      content: "# Prior art",
      freshness: UNANCHORED_BEFORE,
    }),
  );

  await userEvent.click(screen.getByRole("button", { name: /Re-anchor…/ }));
  await userEvent.click(
    await screen.findByRole("button", { name: /Re-anchor this document/ }),
  );
  await waitFor(() => expect(mockApi.reanchorDocument).toHaveBeenCalled());

  // The chip cannot be the acknowledgement here: it read "Not anchored" before
  // the write and reads "Not anchored" after it.
  await waitFor(() =>
    expect(
      (document.querySelector(".reader-heading") as HTMLElement).querySelector(".status-chip")!
        .textContent,
    ).toMatch(/Not anchored/),
  );

  // So something must say the write happened.
  // `message`, not `body`: `Toast` spells its text `message` (toastStore.ts),
  // and a toast with only a title still satisfies the claim.
  const said = useToastStore.getState().toasts.map((toast) => `${toast.title} ${toast.message}`);
  expect(said.join(" ")).toMatch(/Re-anchored/i);
});
