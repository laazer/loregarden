import {
  gateStudioPath,
  gateStudioTargetFromPath,
  artifactTabFromPath,
  machinePath,
  machineTabFromPath,
  canonicalArtifactTab,
  pageFromPath,
  pathForPage,
  PRIMARY_ARTIFACT_TABS,
  studioAgentNewPath,
  studioAgentPath,
  studioPath,
  studioResourceFromPath,
  studioSectionFromPath,
  studioWorkflowPath,
  ticketIdFromPath,
  ticketPath,
  viewIdFromPath,
  viewPath,
  workspaceMetricsPath,
  workspaceMetricsSlugFromPath,
  workspaceSlugFromPath,
  workspacesPath,
  workspacesTabFromPath,
} from "../appNavigation";
import { useTicketRefStore } from "../../state/ticketRefStore";

const UUID = "41aac2d7-26a6-4f0b-988a-fc220d8dfa6c";

beforeEach(() => {
  useTicketRefStore.setState({ uuidByRef: {}, refByUuid: {} });
});

describe("appNavigation", () => {
  it("maps known paths to app pages", () => {
    expect(pageFromPath("/")).toBe("home");
    expect(pageFromPath("/chat")).toBe("chat");
    expect(pageFromPath("/console")).toBe("dashboard");
    expect(pageFromPath("/studio")).toBe("studio");
    expect(pageFromPath("/studio/agents")).toBe("studio");
    expect(pageFromPath("/studio/workflows")).toBe("studio");
    expect(pageFromPath("/editor")).toBe("editor");
    // The Queue is Machine's Lanes tab; its old path reads as Machine.
    expect(pageFromPath("/queue")).toBe("machine");
    expect(pageFromPath("/machine")).toBe("machine");
    expect(pageFromPath("/machine/lanes")).toBe("machine");
    expect(pageFromPath("/machine/disk")).toBe("machine");
    expect(pageFromPath("/branch-triage")).toBe("branch-triage");
    expect(pageFromPath("/tickets/abc-123/diff")).toBe("dashboard");
  });

  it("round-trips every Machine tab through its path", () => {
    expect(machineTabFromPath("/machine/tokens")).toBe("tokens");
    expect(machinePath("tokens")).toBe("/machine/tokens");
    expect(machineTabFromPath("/machine/tokensx")).toBe("capacity");
  });

  it("keeps the Workspaces page, and its old /instances address, on one sidebar item", () => {
    expect(pageFromPath("/workspaces")).toBe("workspaces");
    expect(pageFromPath("/workspaces/instances")).toBe("workspaces");
    expect(pageFromPath("/instances")).toBe("workspaces");
    expect(pathForPage("workspaces")).toBe("/workspaces");
  });

  it("round-trips each Workspaces tab through its path", () => {
    expect(workspacesTabFromPath(workspacesPath("workspaces"))).toBe("workspaces");
    expect(workspacesTabFromPath(workspacesPath("instances"))).toBe("instances");
    expect(workspacesTabFromPath("/workspaces/instancesx")).toBe("workspaces");
  });

  it("round-trips a workspace's Metrics path, which is not its dashboard", () => {
    expect(workspaceMetricsPath("lore eden")).toBe("/workspaces/lore%20eden/metrics");
    expect(workspaceMetricsSlugFromPath(workspaceMetricsPath("lore eden"))).toBe("lore eden");
    expect(workspaceSlugFromPath(workspaceMetricsPath("blobert"))).toBeNull();
    expect(workspaceMetricsSlugFromPath("/workspaces/blobert")).toBeNull();
    expect(pageFromPath(workspaceMetricsPath("blobert"))).toBe("workspaces");
  });

  it("falls back to home for unknown paths", () => {
    expect(pageFromPath("/unknown")).toBe("home");
  });

  it("returns canonical paths for each page", () => {
    expect(pathForPage("home")).toBe("/");
    expect(pathForPage("chat")).toBe("/chat");
    expect(pathForPage("dashboard")).toBe("/console");
    expect(pathForPage("studio")).toBe("/studio/agents");
    expect(pathForPage("editor")).toBe("/editor");
    expect(pathForPage("queue")).toBe("/machine/lanes");
    expect(pathForPage("machine")).toBe("/machine");
    expect(pathForPage("branch-triage")).toBe("/branch-triage");
  });

  it("builds and parses ticket routes", () => {
    expect(ticketPath("abc-123")).toBe("/tickets/abc-123/timeline");
    expect(ticketPath("abc-123", "timeline")).toBe("/tickets/abc-123/timeline");
    expect(artifactTabFromPath("/tickets/abc-123/timeline")).toBe("timeline");
    expect(artifactTabFromPath("/tickets/abc-123")).toBeNull();
  });

  it("opens a retired tab's link on the view that holds it now", () => {
    // Links written before Timeline/Outputs merged them must not land on Diff.
    for (const retired of ["logs", "errors", "context", "ledger"]) {
      expect(canonicalArtifactTab(retired)).toBe("timeline");
      expect(artifactTabFromPath(`/tickets/abc-123/${retired}`)).toBe("timeline");
    }
    for (const retired of ["artifacts", "tests"]) {
      expect(canonicalArtifactTab(retired)).toBe("outputs");
    }
    expect(canonicalArtifactTab("nonsense")).toBeNull();
    expect(PRIMARY_ARTIFACT_TABS).not.toContain("monitor");
  });

  it("builds and parses studio routes", () => {
    expect(studioPath("agents")).toBe("/studio/agents");
    expect(studioPath("workflows")).toBe("/studio/workflows");
    expect(studioSectionFromPath("/studio/workflows")).toBe("workflows");
    expect(studioSectionFromPath("/studio")).toBe("agents");
    expect(studioAgentPath("planner")).toBe("/studio/agents/planner");
    // Second argument is the Rules-tab contract; studioAgentPath takes one
    // parameter until implement, and JS ignores the extra at runtime so this
    // assertion stays red on the missing query.
    const studioAgentPathWithTab = studioAgentPath as (
      slug: string,
      tab?: string,
    ) => string;
    expect(studioAgentPathWithTab("planner", "rules")).toBe("/studio/agents/planner?tab=rules");
    expect(studioAgentNewPath()).toBe("/studio/agents/new");
    expect(studioWorkflowPath("loregarden-tdd")).toBe("/studio/workflows/loregarden-tdd");
    expect(studioResourceFromPath("/studio/agents/planner")).toBe("planner");
    expect(studioResourceFromPath("/studio/workflows/new")).toBe("new");
    expect(studioResourceFromPath("/studio/agents")).toBeNull();
  });

  it("builds and parses the gates studio route", () => {
    expect(studioPath("gates")).toBe("/studio/gates");
    expect(studioSectionFromPath("/studio/gates")).toBe("gates");
    expect(studioSectionFromPath("/studio/gates/anything")).toBe("gates");
  });

  it("tells the gates index from the workspace-wide editor", () => {
    const index = { workspaceSlug: "blobert", workflowSlug: null, controlId: null };
    expect(gateStudioPath(index)).toBe("/studio/gates/blobert");
    expect(gateStudioTargetFromPath("/studio/gates/blobert")).toEqual(index);
    expect(gateStudioPath({ ...index, workspaceWide: true })).toBe("/studio/gates/blobert/_");
    expect(gateStudioTargetFromPath("/studio/gates/blobert/_")).toEqual({ ...index, workspaceWide: true });
    expect(gateStudioTargetFromPath("/studio/gates/blobert/tdd").workspaceWide).toBeUndefined();
  });

  it("reads a view id off its route, decoded", () => {
    expect(viewIdFromPath(viewPath("v grid"))).toBe("v grid");
    expect(viewIdFromPath("/console")).toBeNull();
  });

  it("hands back a malformed view segment rather than throwing on it", () => {
    // A URL segment is whatever the address bar holds, and a bare `%` is not
    // valid percent-encoding. This runs during render, above the error
    // boundaries, so a throw here blanks the whole shell instead of missing.
    expect(viewIdFromPath("/view/%")).toBe("%");
    expect(viewIdFromPath("/view/%E0%A4%A")).toBe("%E0%A4%A");
    // Same guarantee for a ticket segment: it does not throw. It answers null
    // rather than `%` because a malformed segment is not a ticket id either —
    // see the shareable-id case below.
    expect(ticketIdFromPath("/tickets/%/diff", {})).toBeNull();
  });

  it("reads the ticket id from a UUID ticket path", () => {
    expect(ticketIdFromPath(`/tickets/${UUID}/diff`, {})).toBe(UUID);
    expect(ticketIdFromPath(`/tickets/${UUID}`, {})).toBe(UUID);
    expect(ticketIdFromPath("/console", {})).toBeNull();
  });

  it("reads the UUID behind a shareable id once it is known", () => {
    const known = { "lor-mcp-gateway-142": UUID };
    expect(ticketIdFromPath("/tickets/lor-mcp-gateway-142/diff", known)).toBe(UUID);
  });

  it("reports no ticket while a shareable id is still being resolved", () => {
    // App chrome reads the path directly, so answering with the ref would make
    // it fetch ticket-scoped endpoints under an id none of them accept.
    expect(ticketIdFromPath("/tickets/lor-mcp-gateway-142/diff", {})).toBeNull();
    expect(ticketIdFromPath("/tickets/456-one-dispatch-decision/diff", {})).toBeNull();
  });

  it("links a ticket by its shareable id once it is known", () => {
    useTicketRefStore.getState().remember({ id: UUID, external_id: "lor-mcp-gateway-142" });
    expect(ticketPath(UUID, "timeline")).toBe("/tickets/lor-mcp-gateway-142/timeline");
  });

  it("keeps the UUID for a ticket with no shareable id", () => {
    useTicketRefStore.getState().remember({ id: UUID, external_id: "" });
    expect(ticketPath(UUID)).toBe(`/tickets/${UUID}/timeline`);
  });
});
