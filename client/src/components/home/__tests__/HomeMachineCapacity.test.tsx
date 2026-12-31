/**
 * Home's capacity garden: whether the machine is full, why the line is stuck,
 * and every lease still one click from being read, opened or ended.
 */

import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { dockerApi } from "../../../api/dockerApi";
import type { DockerCapacityStatus, HostMemory } from "../../../api/dockerTypes";
import { findUsabilityProblems } from "../../../lib/usabilityCheck";
import { capacityStatus, lease } from "../../../test/dockerFixtures";
import { renderWithRouter } from "../../../test/renderWithRouter";
import { HomeMachineCapacity } from "../HomeMachineCapacity";

jest.mock("../../../api/dockerApi", () => ({
  dockerApi: { capacity: jest.fn(), releaseLease: jest.fn() },
}));

const mockDocker = dockerApi as jest.Mocked<typeof dockerApi>;

function holder(what: string, branch: string | null = null) {
  return { what, branch, worktree: null, pid: 1 };
}

const TITLES = new Map([["t9", { title: "Fix the checkout" }]]);

async function renderPanel(status: DockerCapacityStatus) {
  mockDocker.capacity.mockResolvedValue(status);
  const view = renderWithRouter(<HomeMachineCapacity titles={TITLES} />);
  await screen.findByRole("meter", { name: "Memory" });
  return view;
}

beforeEach(() => jest.resetAllMocks());

it("puts the next job at the front of the bench with what it is short of, and the rest behind it", async () => {
  const waiting = [
    lease({ lease_id: "w1", status: "waiting", position: 1, cpus: 3, ticket_id: "t9", holder: holder("gates land-verify abc") }),
    lease({ lease_id: "w2", status: "waiting", position: 2, cpus: 0.5, ticket_id: "t9", holder: holder("ink shots") }),
  ];
  const gap = { pool: "host" as const, resource: "cpus" as const, needed: 3, free: 1, outside_load: 0 };
  await renderPanel(
    capacityStatus({
      waiting,
      head_shortfall: [gap, { ...gap, resource: "memory_mb", needed: 8192, free: 1024 }, { ...gap, pool: "docker", resource: "slots" }],
    }),
  );

  const line = within(screen.getByRole("list", { name: "Waiting for room, in order" })).getAllByRole("button");
  expect(line.map((job) => job.textContent)).toEqual([
    "Next, needs 3 cpusLanding checksFix the checkoutwaiting for 2 more cpus and 7 more GB and a free job slot in Docker",
    "0.5 cpusInk shots",
  ]);
  expect(line[1]).toHaveAccessibleName(/^2 in line: Ink shots, Fix the checkout, needs 0.5 cpus/);
});

it("draws no bench when nothing waits", async () => {
  await renderPanel(capacityStatus({ holders: [lease({})] }));
  expect(screen.queryByRole("list", { name: "Waiting for room, in order" })).toBeNull();
});

it("plants a bed per job over the plots it reserved, a nested lease counted in its parent's", async () => {
  const { host } = capacityStatus();
  await renderPanel(
    capacityStatus({
      host: { ...host, ceiling: { ...host.ceiling, cpus: 7 }, available_after_load: { cpus: 2 } },
      holders: [
        lease({ lease_id: "run", cpus: 0.5, holder: holder("run orch_1") }),
        lease({ lease_id: "gate", cpus: 2, covered_cpus: 0.5, parent_lease_id: "run", holder: holder("gate") }),
        lease({ lease_id: "suite", cpus: 3, holder: holder("suite") }),
      ],
    }),
  );

  expect(screen.getByTestId("bed-suite")).toHaveStyle({ gridColumn: "1 / span 3", gridRow: "1 / span 2" });
  // 0.5 of its own and the 1.5 its gate booked beyond that.
  expect(screen.getByTestId("bed-run")).toHaveStyle({ gridColumn: "4 / span 2" });
  expect(screen.queryByTestId("bed-gate")).toBeNull();
  await userEvent.click(screen.getByTestId("bed-run"));
  expect(within(screen.getByTestId("home-lease-run")).getByTestId("home-lease-gate")).toBeInTheDocument();
});

it("draws open plots only for cpu that is really free, and names what took the rest", async () => {
  const base = capacityStatus().host;
  const host = {
    ...base,
    ceiling: { ...base.ceiling, cpus: 7 },
    in_use: { ...base.in_use, cpus: 2 },
    external_cpus: 3,
    available_after_load: { cpus: 2 },
  };
  const { container, unmount } = await renderPanel(capacityStatus({ host, holders: [lease({ cpus: 2 })] }));
  expect(container.querySelectorAll(".plot-open")).toHaveLength(4);
  expect(screen.getByText("open")).toHaveTextContent("2 cpus open");
  expect(screen.getByText("other programs")).toHaveTextContent("3 cpus other programs");
  expect(screen.getByRole("group", { name: "CPU: jobs 2 cpus, other programs 3 cpus, open 2 cpus, of 7 cpus" })).toBeInTheDocument();
  expect(screen.getByText(/^Room for more: 2 cpus/)).toBeInTheDocument();
  unmount();

  await renderPanel(capacityStatus({ host: { ...host, external_cpus: 4.7, available_after_load: { cpus: 0.3 } } }));
  expect(screen.queryByText("open")).toBeNull();
  expect(screen.getByText("Full: no CPU to spare")).toBeInTheDocument();
});

it("says which limit is full when it is not cpu", async () => {
  const { host } = capacityStatus();
  const { unmount } = await renderPanel(capacityStatus({ host: { ...host, available: { ...host.available, leases: 0 } } }));
  expect(screen.getByText("Full: all 4 job slots are taken")).toBeInTheDocument();
  unmount();

  await renderPanel(capacityStatus({ host: { ...host, available: { ...host.available, memory_mb: 100 } } }));
  expect(screen.getByText("Full: jobs have reserved all the memory they may")).toBeInTheDocument();
});

it("says on each bed how much it takes, what it is doing and for which ticket", async () => {
  const run = (lease_id: string, worktree: string, ticket_id: string | null) =>
    lease({ lease_id, ticket_id, cpus: 0.5, holder_kind: "orchestration", holder: { what: `run orch_${lease_id} · lg`, branch: null, worktree, pid: 1 } });
  await renderPanel(
    capacityStatus({
      holders: [
        run("busy", "lg-1", "t9"),
        lease({ lease_id: "kid", parent_lease_id: "busy", covered_cpus: 2, holder_kind: "agent_run", holder: holder("agent run test_designer · stage test-design") }),
        run("idle", "lg-2", null),
        lease({ lease_id: "gates", cpus: 3, holder: holder("gates implement_to_verify · loregarden") }),
        lease({ lease_id: "land", holder: holder("gates land-verify a97e2abc9796 · blobert") }),
        lease({ lease_id: "push", holder: holder("pre-push py-tests", "fix/x") }),
        lease({ lease_id: "other", holder: holder("ink shots") }),
      ],
    }),
  );

  expect(screen.getByTestId("bed-busy")).toHaveTextContent("0.5 cpusTest design agentFix the checkout");
  expect(screen.getByTestId("bed-idle")).toHaveTextContent("0.5 cpusBetween stageslg-2");
  expect(screen.getByTestId("bed-gates")).toHaveTextContent("3 cpusChecks after implement");
  expect(screen.getByTestId("bed-land")).toHaveTextContent("Landing checks");
  expect(screen.getByTestId("bed-push")).toHaveTextContent("Python tests before a pushfix/x");
  expect(screen.getByTestId("bed-other")).toHaveTextContent("Ink shots");
});

describe("memory", () => {
  const { host } = capacityStatus();
  /** Jobs reserved 12 GB, as on the day the machine ran out. */
  const withMemory = (memory: Partial<HostMemory>) =>
    capacityStatus({
      host: { ...host, in_use: { ...host.in_use, memory_mb: 12288 }, memory: { ...host.memory, ...memory } },
    });
  const meter = () => screen.getByRole("meter", { name: "Memory" });

  it("fills to what the machine really uses, with what jobs reserved drawn apart and named", async () => {
    const { container } = await renderPanel(withMemory({ used_mb: 49152, swap_used_mb: 2048 }));
    expect(meter()).toHaveAttribute("aria-valuenow", "49152");
    expect(meter()).toHaveAttribute("aria-valuemax", "65536");
    expect(meter().firstChild).toHaveStyle({ width: "75%" });
    expect(container.querySelector(".memory-bar-reserved")).toHaveStyle({ width: "18.75%" });
    expect(screen.getByText("48 GB of 64 GB in use")).toBeInTheDocument();
    expect(screen.getByText("12 GB reserved by jobs · 2 GB more swapped to disk")).toBeInTheDocument();
    expect(screen.getByText(/^Room for more: 10 cpus open, 28 GB not reserved/)).toBeInTheDocument();
    expect(screen.queryByText(/close something/)).toBeNull();
  });

  it("says so when it is nearly full, though jobs reserved little", async () => {
    await renderPanel(withMemory({ used_mb: 64512, swap_used_mb: 28672 }));
    expect(screen.getByText("Nearly full: close something to make room")).toBeInTheDocument();
    expect(screen.getByText("Memory is nearly full, but jobs can still start")).toBeInTheDocument();
    expect(meter()).toHaveAttribute("aria-valuetext", expect.stringContaining("Nearly full"));
    expect(screen.queryByText(/Room for more/)).toBeNull();
  });

  it("says so when much of it is in swap, which the memory in use does not show", async () => {
    await renderPanel(withMemory({ used_mb: 49152, swap_used_mb: 28672 }));
    expect(screen.getByText("Swapping heavily: close something to make room")).toBeInTheDocument();
    expect(screen.getByText("Memory is swapping heavily, but jobs can still start")).toBeInTheDocument();
  });

  it("says it could not be measured rather than drawing it empty, and why when asked", async () => {
    await renderPanel(withMemory({ used_mb: null, swap_used_mb: null, error: "could not read memory in use: no" }));
    expect(meter()).not.toHaveAttribute("aria-valuenow");
    expect(meter()).toBeEmptyDOMElement();
    expect(screen.getByText("Could not be measured")).toBeInTheDocument();
    expect(screen.getByText("12 GB reserved by jobs · swap could not be measured")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Why memory could not be measured" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("could not read memory in use: no");
  });
});

it("reads a job out only once it is picked", async () => {
  await renderPanel(capacityStatus({ holders: [lease({ lease_id: "h1" })] }));
  expect(screen.queryByTestId("home-lease-h1")).toBeNull();
  await userEvent.click(screen.getByTestId("bed-h1"));
  expect(screen.getByTestId("home-lease-h1")).toBeInTheDocument();
});

it("stakes a marker in the bed of a job past its time, and says what it reserved when picked", async () => {
  await renderPanel(
    capacityStatus({
      holders: [
        lease({ lease_id: "late", expected_seconds: 2700, over_expected_seconds: 420 }),
        lease({ lease_id: "fine", expected_seconds: 2700 }),
      ],
    }),
  );

  expect(screen.getByTestId("bed-late")).toHaveTextContent("7m over");
  expect(screen.getByTestId("bed-late")).toHaveAccessibleName(/7m over/);
  expect(screen.getByTestId("bed-fine")).not.toHaveTextContent("over");
  await userEvent.click(screen.getByTestId("bed-late"));
  expect(screen.getByTestId("home-lease-late")).toHaveTextContent("7m over the 45m it reserved");
});

it("draws a nested lease with no parent on its own, and reads out why first", async () => {
  await renderPanel(
    capacityStatus({
      holders: [
        lease({ lease_id: "ok" }),
        lease({ lease_id: "stray", parent_lease_id: "gone", holder: holder("stray") }),
      ],
    }),
  );
  expect(screen.getByTestId("home-lease-stray")).toHaveTextContent("its parent is not listed");
});

it("names the holders and waiters that need a person, in the picture and when picked", async () => {
  await renderPanel(
    capacityStatus({
      holders: [
        lease({ lease_id: "ok" }),
        lease({ lease_id: "hung", activity: { idle_seconds: 1200, looks_hung: true } }),
        lease({ lease_id: "orphan", status: "orphaned" }),
      ],
      waiting: [
        lease({ lease_id: "gone", status: "waiting", position: 1, poll_stalled: true, last_seen_seconds_ago: 180, drops_in_seconds: 60 }),
      ],
    }),
  );

  expect(screen.getByTestId("bed-hung")).toHaveAccessibleName(/may be hung/);
  expect(screen.getByTestId("bed-orphan")).toHaveAccessibleName(/orphaned/);
  expect(screen.getByTestId("bed-ok")).toHaveAccessibleName(/holding/);
  // The hung one is read out unprompted, though it is not first.
  expect(screen.getByTestId("home-lease-hung")).toHaveTextContent("may be hung: no CPU or progress for 20m");

  const pot = screen.getByTestId("waiting-gone");
  expect(pot).toHaveAccessibleName(/stopped asking/);
  await userEvent.click(pot);
  expect(screen.getByTestId("home-lease-gone")).toHaveTextContent("no poll for 3m, dropped in 1m unless it polls");
  expect(screen.queryByTestId("home-lease-hung")).toBeNull();
});

it("closes the readout when the picked lease ends", async () => {
  jest.useFakeTimers();
  try {
    const head = lease({ lease_id: "w1", status: "waiting", position: 1 });
    await renderPanel(capacityStatus({ holders: [lease({ lease_id: "h1" })], waiting: [head] }));
    fireEvent.click(screen.getByTestId("bed-h1"));
    expect(screen.getByTestId("home-lease-h1")).toBeInTheDocument();

    mockDocker.capacity.mockResolvedValue(capacityStatus({ waiting: [head] }));
    await jest.advanceTimersByTimeAsync(10_000);
    await waitFor(() => expect(screen.queryByTestId("home-lease-h1")).toBeNull());
    expect(screen.getByTestId("waiting-w1")).toBeInTheDocument();
  } finally {
    jest.useRealTimers();
  }
});

it("opens a lease's ticket, and releases it only after the confirm", async () => {
  mockDocker.releaseLease.mockResolvedValue({ lease_id: "h1", released: true });
  await renderPanel(
    capacityStatus({ holders: [lease({ lease_id: "h1", ticket_id: "t1", holder: holder("pytest", "feat/x") })] }),
  );

  await userEvent.click(screen.getByTestId("bed-h1"));
  expect(screen.getByRole("link", { name: "Pytest" })).toHaveAttribute("href", expect.stringContaining("/tickets/t1"));
  await userEvent.click(screen.getByRole("button", { name: "Release: Pytest on feat/x" }));
  expect(mockDocker.releaseLease).not.toHaveBeenCalled();
  const dialog = await screen.findByRole("dialog");
  await userEvent.click(within(dialog).getByRole("button", { name: /release/i }));
  await waitFor(() => expect(mockDocker.releaseLease).toHaveBeenCalledWith("h1", expect.any(String)));
});

it("shows Docker's own pool only while a container holds part of it", async () => {
  const { unmount } = await renderPanel(capacityStatus());
  expect(screen.getByRole("meter", { name: "Docker CPU" })).toBeInTheDocument();
  unmount();

  await renderPanel(capacityStatus({ in_use: { cpus: 0, memory_mb: 0, leases: 0 } }));
  expect(screen.queryByRole("meter", { name: "Docker CPU" })).toBeNull();
  expect(screen.getByText("No job is using the machine or waiting for it")).toBeInTheDocument();
});

it("says the ledger is off rather than drawing an empty machine", async () => {
  mockDocker.capacity.mockResolvedValue(capacityStatus({ enabled: false }));
  renderWithRouter(<HomeMachineCapacity titles={TITLES} />);
  expect(await screen.findByText(/ledger is switched off/)).toBeInTheDocument();
  expect(screen.queryByRole("meter")).toBeNull();
});

it("keeps the last reading and says so when a re-read fails", async () => {
  jest.useFakeTimers();
  try {
    await renderPanel(capacityStatus({ holders: [lease()] }));
    mockDocker.capacity.mockRejectedValue(new Error("ledger down"));
    await jest.advanceTimersByTimeAsync(10_000);

    expect(await screen.findByText(/may be out of date.*ledger down/)).toBeInTheDocument();
    expect(screen.getByTestId("bed-lease-1")).toBeInTheDocument();
  } finally {
    jest.useRealTimers();
  }
});

it("holds a live machine's worth of leases without usability problems", async () => {
  const { container } = await renderPanel(
    capacityStatus({
      holders: Array.from({ length: 6 }, (_, n) => lease({ lease_id: `h${n}`, holder: holder(`run orch_${n}`), held_seconds: 60 * n })),
      waiting: Array.from({ length: 10 }, (_, n) =>
        lease({ lease_id: `w${n}`, status: "waiting", position: n + 1, holder: holder("pre-push client-tests", `feat/${n}`) }),
      ),
    }),
  );
  expect(findUsabilityProblems(container)).toEqual([]);
});
