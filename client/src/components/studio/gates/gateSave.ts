/**
 * One Save in Gate Studio can touch three owners: the workspace's profile
 * (transition commands), the workflow (its every-handoff gate commands, stage
 * gates and exit actions, saved to its draft and published), and agents (their
 * gate and handoff checks). There is no transaction across them, so the order
 * is chosen so that stopping after any step leaves *more* gates running, never
 * fewer:
 *
 *   1. the profile gains every command it will end with (old ∪ new);
 *   2. the workflow is saved and published;
 *   3. each changed agent is saved;
 *   4. the profile drops what it no longer runs.
 *
 * Moving a command from workspace-wide to the workflow or one stage therefore
 * keeps it listed at both levels for a moment rather than at neither; the
 * runner runs it once either way. A failure names the steps that did land, so
 * the operator is never left guessing what is live.
 */
import type { GatesConfigUpdate, OrchestrationProfileView } from "../../../api/gateTypes";
import type {
  StudioAgent,
  StudioAgentUpdateBody,
  StudioWorkflow,
  StudioWorkflowStage,
} from "../../../api/types";
import { describeError } from "../../../state/toastStore";

export interface GateSaveDeps {
  updateWorkspaceGates: (slug: string, body: GatesConfigUpdate) => Promise<OrchestrationProfileView>;
  updateStudioWorkflow: (
    slug: string,
    body: { stages: StudioWorkflowStage[]; gate_commands: string[] },
  ) => Promise<StudioWorkflow>;
  publishStudioWorkflow: (slug: string, confirmStageRemoval?: boolean) => Promise<StudioWorkflow>;
  updateStudioAgent: (slug: string, body: StudioAgentUpdateBody) => Promise<StudioAgent>;
}

export interface GateSavePlan {
  workspaceSlug: string;
  profile: { base: OrchestrationProfileView; commands: string[] } | null;
  workflow: {
    slug: string;
    stages: StudioWorkflowStage[];
    /** The workflow's every-handoff commands, written in the same PATCH as its stages. */
    gateCommands: string[];
    confirmStageRemoval: boolean;
  } | null;
  agents: Array<Pick<StudioAgent, "slug" | "gate_checks" | "handoff_checks">>;
}

/** A save that stopped part-way: `done` lists what is already live, in order. */
export class GateSaveError extends Error {
  readonly done: string[];
  readonly cause: unknown;
  constructor(failedStep: string, done: string[], cause: unknown) {
    const landed = done.length ? ` Already saved: ${done.join("; ")}.` : " Nothing was saved.";
    super(`${failedStep} failed: ${describeError(cause, "the request failed")}.${landed}`);
    this.done = done;
    this.cause = cause;
  }
}

function gatesBody(base: OrchestrationProfileView, commands: string[]): GatesConfigUpdate {
  return {
    enabled: base.gates_configured,
    commands,
    transition_script: base.gates_transition_script,
    autofix_commands: base.gates_autofix_commands,
    autofix_agent_fallback: base.gates_autofix_agent_fallback,
    autofix_max_agent_attempts: base.gates_autofix_max_agent_attempts,
  };
}

const sameList = (a: string[], b: string[]) => a.length === b.length && a.every((value, i) => value === b[i]);

export async function saveGateChanges(plan: GateSavePlan, deps: GateSaveDeps): Promise<string[]> {
  const done: string[] = [];
  const step = async (label: string, run: () => Promise<unknown>): Promise<void> => {
    try {
      await run();
      done.push(label);
    } catch (error) {
      throw new GateSaveError(label, [...done], error);
    }
  };

  const before = plan.profile?.base.gates_commands ?? [];
  const final = plan.profile?.commands ?? before;
  const union = [...before, ...final.filter((command) => !before.includes(command))];
  if (plan.profile && !sameList(union, before)) {
    const base = plan.profile.base;
    await step(`added workspace-wide commands to ${plan.workspaceSlug}`, () =>
      deps.updateWorkspaceGates(plan.workspaceSlug, gatesBody(base, union)),
    );
  }
  if (plan.workflow) {
    const { slug, stages, gateCommands, confirmStageRemoval } = plan.workflow;
    await step(`saved workflow ${slug}`, () =>
      deps.updateStudioWorkflow(slug, { stages, gate_commands: gateCommands }),
    );
    await step(`published workflow ${slug}`, () => deps.publishStudioWorkflow(slug, confirmStageRemoval));
  }
  for (const agent of plan.agents) {
    await step(`saved agent ${agent.slug}`, () =>
      deps.updateStudioAgent(agent.slug, {
        gate_checks: agent.gate_checks,
        handoff_checks: agent.handoff_checks,
        change_note: "Gate and handoff checks edited in Gate Studio",
      }),
    );
  }
  if (plan.profile && !sameList(final, union)) {
    const base = plan.profile.base;
    await step(`set the workspace-wide commands of ${plan.workspaceSlug}`, () =>
      deps.updateWorkspaceGates(plan.workspaceSlug, gatesBody(base, final)),
    );
  }
  return done;
}
