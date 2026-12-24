import type { ReactNode } from "react";

import type {
  ChatBranch,
  ChatFocus,
  FeatureLoop,
  FeatureLoopStartRequest,
} from "../../api/chatWorkbenchTypes";
import { useDialogDismiss } from "../../hooks/useDialogDismiss";
import { LivingMap } from "../livingMap/LivingMap";
import { Button } from "../ui/Button";
import { ChatPromptRow } from "./ChatPromptRow";
import { ChangesCard } from "./workbench/ChangesCard";
import { FeatureCard } from "./workbench/FeatureCard";
import { FinishCard } from "./workbench/FinishCard";
import { ScopeCard } from "./workbench/ScopeCard";
import { WorkbenchCard } from "./workbench/WorkbenchCard";
import "./ChatSideCard.css";

/** The workbench's view of the thread: what each side card reads. */
export interface ChatWorkbenchState {
  focus: ChatFocus;
  isGlobal: boolean;
  /** The checkout turns run in; null until the thread exists. */
  hostSlug: string | null;
  feature: FeatureLoop | null;
  /**
   * The thread snapshot's first load. `feature` is null throughout it, so
   * without this the Feature card cannot tell "no loop" from "not asked yet".
   */
  featureLoading: boolean;
  chatBranch: ChatBranch | null;
  /** Where a new feature ticket may live, and the one picked by default. */
  loopWorkspaces: string[];
  defaultLoopWorkspace: string;
  savingFocus: boolean;
  startingLoop: boolean;
  /** A criterion decision or add is in flight. */
  decidingCriteria: boolean;
  onSaveFocus: (body: { workspace_slugs: string[]; initiative_ids: string[] }) => Promise<unknown>;
  onStartLoop: (body: FeatureLoopStartRequest) => Promise<unknown>;
  onDecideCriteria: (ids: string[], accept: boolean) => void;
  onAddCriterion: (text: string) => Promise<unknown>;
}

/**
 * The chat page's workbench: a column of cards beside the thread.
 *
 * Finish, while the chat is on an initiative, says how close it is to done on
 * main and starts a drive to finish it; Scope says what the chat is about and
 * where it runs; Feature holds the
 * feature loop's criteria and what waits on the operator; Changes & runs is
 * the branch and the loop's agent runs; Map is the conversation's living map,
 * everything the thread holds drawn once on its vine (what waits on you, what
 * is open, what was settled), each card Baxter sent marked on the row it
 * belongs to and gathered under the Sent lens; and Suggestions is what to ask
 * next.
 *
 * The prompts live here only while the workbench is open; the page draws them
 * under the composer when it is closed.
 */
export function ChatSideCard({
  overlay,
  prompts,
  promptsDisabled,
  onPrompt,
  onJumpTo,
  onOpenGallery,
  onCollapse,
  controls,
  workbench,
  sessionId,
}: {
  /** A narrow window: the workbench covers the thread, so Escape and the scrim close it. */
  overlay: boolean;
  prompts: readonly string[];
  /** A turn is in flight, or no workspace answers yet. */
  promptsDisabled: boolean;
  onPrompt: (text: string) => void;
  onJumpTo: (messageId: string) => void;
  onOpenGallery: () => void;
  onCollapse: () => void;
  /** History, New chat and the toggle that hides this card (ChatPanelControls). */
  controls: ReactNode;
  workbench: ChatWorkbenchState;
  /** The open chat, whose living map the Map card draws; "" before it has one. */
  sessionId: string;
}) {
  useDialogDismiss(overlay ? onCollapse : null);
  // Picking a card or a prompt closes the overlay, or what it leads to lands behind it.
  const jumpTo = (messageId: string) => {
    if (overlay) onCollapse();
    onJumpTo(messageId);
  };
  const pickPrompt = (text: string) => {
    if (overlay) onCollapse();
    onPrompt(text);
  };
  return (
    <>
      {overlay ? (
        <Button
          variant="plain"
          className="chat-side-card-scrim"
          aria-label="Close the workbench"
          tabIndex={-1}
          onClick={onCollapse}
        />
      ) : null}
      <aside className="chat-side-card" aria-label="Workbench">
        <header className="chat-side-card-head">
          <h2>Workbench</h2>
          {controls}
        </header>

        <FinishCard
          initiatives={workbench.focus.initiatives}
          busy={promptsDisabled}
          onDrive={pickPrompt}
        />

        <ScopeCard
          focus={workbench.focus}
          isGlobal={workbench.isGlobal}
          hostSlug={workbench.hostSlug}
          saving={workbench.savingFocus}
          onSave={workbench.onSaveFocus}
        />

        <FeatureCard
          feature={workbench.feature}
          loading={workbench.featureLoading}
          workspaces={workbench.loopWorkspaces}
          defaultWorkspace={workbench.defaultLoopWorkspace}
          busy={workbench.decidingCriteria}
          starting={workbench.startingLoop}
          onStart={workbench.onStartLoop}
          onDecide={workbench.onDecideCriteria}
          onAdd={workbench.onAddCriterion}
        />

        <ChangesCard
          branch={workbench.chatBranch}
          runs={workbench.feature?.runs ?? []}
          hasLoop={workbench.feature !== null}
        />

        <WorkbenchCard
          title="Map"
          action={
            <Button variant="plain" className="chat-side-card-link" onClick={onOpenGallery}>
              Gallery
            </Button>
          }
        >
          {sessionId ? (
            <LivingMap scope="chat" scopeRef={sessionId} onShowInThread={jumpTo} />
          ) : (
            <p className="chat-side-card-empty">
              Start the conversation, and its plans, questions and topics, and the tickets, boards
              and diffs Baxter sends, are mapped here as they happen. Open the gallery to see every
              kind of card.
            </p>
          )}
        </WorkbenchCard>

        {prompts.length ? (
          <WorkbenchCard title="Suggestions">
            <ChatPromptRow
              prompts={prompts}
              disabled={promptsDisabled}
              onPick={pickPrompt}
              stacked
            />
          </WorkbenchCard>
        ) : null}
      </aside>
    </>
  );
}
