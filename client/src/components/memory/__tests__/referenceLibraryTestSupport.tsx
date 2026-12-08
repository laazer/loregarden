import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";

import { api } from "../../../api/client";
import { createQueryClient } from "../../../api/queryClient";
import type { LibraryDetail, LibraryList, LibraryRow, TopicView } from "../../../api/referenceLibraryApi";
import { MemoryPage } from "../../../pages/MemoryPage";
import { useToastStore } from "../../../state/toastStore";
import { useUiStore } from "../../../state/uiStore";
import deepSource from "../../../test/fixtures/prod-shape/reference-library-deep-source.json";
import libraryFixture from "../../../test/fixtures/prod-shape/reference-library-loregarden.json";
import { TopbarPageSlot, TopbarPageSlotProvider } from "../../TopbarPageSlot";

// Shared fixtures and render helpers for the reference library test files.
// `jest.mock("../../../api/client")` must still be called in each test file
// that uses `mockApi` — jest hoists it per-file, so it cannot live here.
export const mockApi = api as jest.Mocked<typeof api>;

// Recorded from the API over the prod-shape scenario (server/tests/test_prod_shape_fixtures.py),
// calibrated from the legacy import of the live record: 113 sources, the deepest with
// 24 passes, 71 linked tickets, 41 unmatched references and 22 learnings.
export const LIBRARY = libraryFixture as unknown as LibraryList;
export const DEEP = deepSource as unknown as LibraryDetail;

export const INITIATIVE = {
  id: "init-uuid-1",
  external_id: "init-survey-1",
  title: "Make surveys pay off",
  description: "",
  state: "in_progress",
  priority: 2,
  milestones: [],
  progress: { resolved: 0, total: 0 },
  workspaces: ["loregarden"],
  autopilot: false,
  agents_running: 0,
  active_tickets: [],
} as Awaited<ReturnType<typeof api.initiatives>>[number];

export function Path() {
  const location = useLocation();
  return (
    <>
      <span data-testid="path">{location.pathname}</span>
      <span data-testid="search">{location.search}</span>
    </>
  );
}

export function renderAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderWith(client, path);
}

/**
 * The same page over the **app's own** query client, caches included.
 *
 * `renderAt`'s bare client has no `MutationCache`, so a mutation that forgot
 * `meta.suppressErrorToast` looks identical there to one that set it. That is
 * how a duplicate "Action failed" toast reached a surface whose dialog already
 * renders the reason inline. Use this for the tests that are about which
 * surface reports a failure.
 */
export function renderAtWithAppQueryClient(path: string) {
  const client = createQueryClient();
  client.setDefaultOptions({ queries: { retry: false } });
  return renderWith(client, path);
}

function renderWith(client: QueryClient, path: string) {
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <TopbarPageSlotProvider>
          <TopbarPageSlot />
          <MemoryPage />
          <Path />
        </TopbarPageSlotProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

export const TOPICS: TopicView[] = [
  {
    id: "memory_layer", label: "Improved memory layer", search: "agent memory layers",
    question: "How do they capture, store, retrieve, rank and retire what agents learn?",
    why: "It works on agent memory, which ours could do better.",
  },
  {
    id: "ui_ux", label: "UI/UX improvements and inspiration", search: "dense data UIs",
    question: "What layouts would make our operator surfaces clearer?", why: "Its interface handles dense data well.",
  },
  {
    id: "similar_tools", label: "Similar tools", search: "same purpose",
    question: "What do tools with the same purpose do differently?", why: "It solves the same problem we do.",
  },
];  // prettier-ignore

export const NOTHING_MORE = { question: "", workspace_slugs: [], initiative_ids: [] };

export function row(overrides: Partial<LibraryRow>): LibraryRow {
  return { ...LIBRARY.sources[0], ...overrides };
}

export function listOf(rows: LibraryRow[]): LibraryList {
  const counts = { candidate: 0, awaiting_approval: 0, queued: 0, reading: 0, surveyed: 0, refused: 0 };
  rows.forEach((r) => (counts[r.state] += 1));
  return { workspace_slug: "loregarden", counts, sources: rows, schedule: LIBRARY.schedule, discoveries: [] };
}

/** Call from each test file's own `beforeEach` — does not itself register one. */
export function installLibraryMocks() {
  jest.clearAllMocks();
  useToastStore.setState({ toasts: [] });
  useUiStore.setState({ inboxOpen: false });
  mockApi.workspaces.mockResolvedValue(
    [
      { id: "w1", slug: "loregarden", name: "loregarden", archived_at: null },
      { id: "w2", slug: "blobert", name: "blobert", archived_at: null },
      { id: "w3", slug: "old-one", name: "old-one", archived_at: "2026-09-01T00:00:00" },
    ] as Awaited<ReturnType<typeof api.workspaces>>,
  );
  mockApi.referenceLibrary.mockResolvedValue(LIBRARY);
  mockApi.referenceSource.mockResolvedValue(DEEP);
  mockApi.initiatives.mockResolvedValue([INITIATIVE]);
  mockApi.referenceAreas.mockResolvedValue([]);
  mockApi.referenceTopics.mockResolvedValue(TOPICS);
}
