import { ApiError } from "../../../../api/http";
import { GateSaveError, saveGateChanges, type GateSaveDeps, type GateSavePlan } from "../gateSave";
import { agent, profile, stage, workflow } from "./gateStudioFixtures";

function recordingDeps(failOn?: string): { deps: GateSaveDeps; calls: string[] } {
  const calls: string[] = [];
  const record = (name: string, detail: string) => {
    calls.push(`${name} ${detail}`);
    if (failOn && name === failOn) return Promise.reject(new ApiError(500, "boom"));
    return Promise.resolve({} as never);
  };
  return {
    calls,
    deps: {
      updateWorkspaceGates: (slug, body) => record("profile", `${slug} [${body.commands.join(", ")}]`),
      updateStudioWorkflow: (slug, body) =>
        record(
          "workflow",
          `${slug} [${body.gate_commands.join(", ")}] ${body.stages
            .map((s) => `${s.key}:${s.gate_commands.join("+")}`)
            .join(" ")}`,
        ),
      publishStudioWorkflow: (slug, confirm) => record("publish", `${slug} ${String(confirm)}`),
      updateStudioAgent: (slug, body) => record("agent", `${slug} ${body.handoff_checks?.length ?? 0}`),
    },
  };
}

const base = profile({ gates_commands: ["ruff", "pytest"] });
const moved = [stage({ key: "verify", gate_commands: ["pytest"] })];

function plan(overrides: Partial<GateSavePlan> = {}): GateSavePlan {
  return {
    workspaceSlug: "blobert",
    profile: null,
    workflow: null,
    agents: [],
    ...overrides,
  };
}

describe("saveGateChanges", () => {
  it("moves a workspace command onto a stage by publishing the stage before dropping it from the workspace", async () => {
    const { deps, calls } = recordingDeps();
    await saveGateChanges(
      plan({
        profile: { base, commands: ["ruff"] },
        workflow: { slug: workflow().slug, stages: moved, gateCommands: [], confirmStageRemoval: false },
      }),
      deps,
    );
    expect(calls).toEqual([
      "workflow blobert-tdd [] verify:pytest",
      "publish blobert-tdd false",
      "profile blobert [ruff]",
    ]);
  });

  it("moves a stage command to the workspace by adding it there before the stage loses it", async () => {
    const { deps, calls } = recordingDeps();
    await saveGateChanges(
      plan({
        profile: { base, commands: ["ruff", "pytest", "mypy"] },
        workflow: { slug: "blobert-tdd", stages: [stage({ key: "verify" })], gateCommands: [], confirmStageRemoval: false },
      }),
      deps,
    );
    expect(calls).toEqual([
      "profile blobert [ruff, pytest, mypy]",
      "workflow blobert-tdd [] verify:",
      "publish blobert-tdd false",
    ]);
  });

  it("moves a workspace command to every handoff of the workflow, listed at both levels until the publish lands", async () => {
    const { deps, calls } = recordingDeps();
    const stages = [stage({ key: "verify" })];
    await saveGateChanges(
      plan({
        profile: { base, commands: ["ruff"] },
        workflow: { slug: "blobert-tdd", stages, gateCommands: ["pytest"], confirmStageRemoval: false },
      }),
      deps,
    );
    expect(calls).toEqual([
      "workflow blobert-tdd [pytest] verify:",
      "publish blobert-tdd false",
      "profile blobert [ruff]",
    ]);
  });

  it("moves a workflow command to the workspace by adding it there before the workflow drops it", async () => {
    const { deps, calls } = recordingDeps();
    await saveGateChanges(
      plan({
        profile: { base, commands: ["ruff", "pytest", "mypy"] },
        workflow: { slug: "blobert-tdd", stages: [stage({ key: "verify" })], gateCommands: [], confirmStageRemoval: false },
      }),
      deps,
    );
    expect(calls).toEqual([
      "profile blobert [ruff, pytest, mypy]",
      "workflow blobert-tdd [] verify:",
      "publish blobert-tdd false",
    ]);
  });

  it("keeps the workflow's gates and its stages in one PATCH, so neither is saved without the other", async () => {
    const { deps, calls } = recordingDeps("publish");
    const saving = saveGateChanges(
      plan({ workflow: { slug: "blobert-tdd", stages: moved, gateCommands: ["mypy"], confirmStageRemoval: false } }),
      deps,
    );
    await expect(saving).rejects.toMatchObject({ done: ["saved workflow blobert-tdd"] });
    expect(calls.filter((call) => call.startsWith("workflow"))).toEqual(["workflow blobert-tdd [mypy] verify:pytest"]);
  });

  it("writes nothing to the profile when its commands did not change", async () => {
    const { deps, calls } = recordingDeps();
    await saveGateChanges(plan({ profile: { base, commands: ["ruff", "pytest"] } }), deps);
    expect(calls).toEqual([]);
  });

  it("saves each changed agent's checks between the workflow and the profile's removals", async () => {
    const { deps, calls } = recordingDeps();
    await saveGateChanges(
      plan({
        profile: { base, commands: ["ruff"] },
        agents: [agent({ handoff_checks: [{ kind: "prompt", prompt: "Did you run it?" }] })],
      }),
      deps,
    );
    expect(calls).toEqual(["agent backend_implementer 1", "profile blobert [ruff]"]);
  });

  it("names what already landed when a later step fails, and stops there", async () => {
    const { deps, calls } = recordingDeps("publish");
    const saving = saveGateChanges(
      plan({
        profile: { base, commands: ["ruff"] },
        workflow: { slug: "blobert-tdd", stages: moved, gateCommands: [], confirmStageRemoval: false },
      }),
      deps,
    );
    await expect(saving).rejects.toBeInstanceOf(GateSaveError);
    await expect(saving).rejects.toMatchObject({
      done: ["saved workflow blobert-tdd"],
      message: expect.stringMatching(/^published workflow blobert-tdd failed: .*Already saved: saved workflow blobert-tdd\.$/),
    });
    // The workspace never lost the command: the removal comes after the publish.
    expect(calls.some((call) => call.startsWith("profile"))).toBe(false);
  });

  it("says nothing was saved when the first step fails", async () => {
    const { deps } = recordingDeps("workflow");
    await expect(
      saveGateChanges(plan({ workflow: { slug: "blobert-tdd", stages: moved, gateCommands: [], confirmStageRemoval: false } }), deps),
    ).rejects.toThrow(/Nothing was saved\.$/);
  });
});
