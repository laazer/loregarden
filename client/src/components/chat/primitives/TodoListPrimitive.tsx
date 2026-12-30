import { useState } from "react";

import { AGENT_PLAN_EXECUTE_PREFIX, DEFAULT_AGENT_PLAN_TITLE } from "./agentPlan";
import { PrimitiveCard } from "./PrimitiveCard";
import { VineNode } from "../../vine/VineNode";
import { Input } from "../../ui/Input";
import { PlayButton } from "./RunControlButton";
import type { TodoItem, TodoListPart } from "./types";
import { NothingYet } from "../../garden/GardenState";

function normalizedItems(items: TodoItem[]): Required<TodoItem>[] {
  return items.map((item) => ({ ...item, checked: Boolean(item.checked) }));
}

function itemSignature(items: TodoItem[]): string {
  return JSON.stringify(items);
}

/** User message the Run button posts so Baxter executes the plan in-chat. */
export function agentPlanExecuteMessage(
  title: string | null | undefined,
  items: Required<TodoItem>[],
  planId?: string | null,
): string {
  const heading = title?.trim() || DEFAULT_AGENT_PLAN_TITLE;
  const lines = items.map((item) => {
    const mark = item.checked ? "x" : " ";
    return `- [${mark}] ${item.text} (id: ${item.id})`;
  });
  const id = planId?.trim();
  return [
    // The prefix is load-bearing: it is how baxter_chat_service grants write
    // access on the selected adapter, and how the thread renders this turn as
    // a Run chip instead of the operator quoting the plan back.
    `${AGENT_PLAN_EXECUTE_PREFIX} Complete each unchecked step using tools.`,
    id
      ? `As you finish steps, re-emit the same todo_list with plan_id "${id}" and checked:true on completed items.`
      : `As you finish steps, re-emit the same todo_list with checked:true on completed items.`,
    "",
    `Plan: ${heading}`,
    ...lines,
  ].join("\n");
}

export function TodoListPrimitive({
  part,
  onSubmit,
}: {
  part: TodoListPart;
  onSubmit?: (content: string) => void;
}) {
  const owner = part.owner ?? "agent";
  const source = part.items ?? [];
  const signature = itemSignature(source);
  // Keyed on the payload's contents rather than its object identity, so a
  // re-render of the surrounding thread cannot discard the user's ticks.
  const [state, setState] = useState(() => ({
    signature,
    items: normalizedItems(source),
    started: false,
  }));
  if (state.signature !== signature) {
    setState({ signature, items: normalizedItems(source), started: false });
  }
  const items = state.items;
  const setItems = (next: (current: Required<TodoItem>[]) => Required<TodoItem>[]) =>
    setState((current) => ({ ...current, items: next(current.items) }));

  const completed = items.filter((item) => item.checked).length;
  // Where Run picks up is the first open step, not the count of done ones:
  // steps are ticked out of order, and "step 2" under an open step 1 is wrong.
  const firstOpen = items.findIndex((item) => !item.checked);
  const userOwned = owner === "user";
  const remaining = items.some((item) => !item.checked);
  const canRun =
    !userOwned && Boolean(onSubmit) && remaining && items.length > 0 && !state.started;
  const allDone = items.length > 0 && !remaining;

  const run = () => {
    if (!onSubmit || !canRun) return;
    onSubmit(agentPlanExecuteMessage(part.title, items, part.plan_id));
    setState((current) => ({ ...current, started: true }));
  };

  return (
    <PrimitiveCard
      kind="todo_list"
      tint={userOwned ? "work" : "run"}
      title={part.title ?? (userOwned ? "Your checklist" : "Agent todo list")}
      // Whose list it is; the chip carries progress and the footer what Run does.
      subtitle={userOwned ? "You tick these off" : "Baxter runs this in chat"}
      status={
        allDone
          ? { tone: "done", label: "Complete" }
          : state.started
            ? { tone: "run", label: "Running" }
            : { tone: "idle", label: `${completed}/${items.length}` }
      }
      footerHint={canRun ? (completed ? `Run continues from step ${firstOpen + 1}` : "Runs this plan in chat") : null}
      meta={<span className="lg-primitive-owner">{userOwned ? "You own this" : "Agent owned"}</span>}
      actions={canRun ? <PlayButton onClick={run} /> : null}
    >
      {items.length && !userOwned ? (
        // The agent's steps grow on the vine: who ticks them is the agent.
        <ol className="lg-primitive-todo-list lg-primitive-todo-list--agent">
          {items.map((item, index) => {
            const current = state.started && index === completed;
            return (
              <li key={item.id} className={item.checked ? "is-checked" : undefined}>
                <VineNode
                  index={index}
                  mark={item.checked ? "leaf" : current ? "bud-open" : "bud-closed"}
                  last={index === items.length - 1}
                />
                <span>{item.text}</span>
                <span className="lg-sr-only">{item.checked ? ", done" : current ? ", running" : ", to do"}</span>
              </li>
            );
          })}
        </ol>
      ) : items.length ? (
        // Yours are boxes to tick.
        <ul className="lg-primitive-todo-list">
          {items.map((item) => (
            <li key={item.id} className={item.checked ? "is-checked" : undefined}>
              <label>
                <Input
                  type="checkbox"
                  checked={item.checked}
                  onChange={() =>
                    setItems((current) =>
                      current.map((candidate) =>
                        candidate.id === item.id ? { ...candidate, checked: !candidate.checked } : candidate,
                      ),
                    )
                  }
                />
                <span>{item.text}</span>
              </label>
            </li>
          ))}
        </ul>
      ) : (
        <NothingYet line title="No to-do items yet" action={null} />
      )}
    </PrimitiveCard>
  );
}
