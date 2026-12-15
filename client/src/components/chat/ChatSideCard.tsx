import type { ReactNode } from "react";

import type {
  ChatBranch,
  ChatFocus,
  FeatureLoop,
  FeatureLoopStartRequest,
} from "../../api/chatWorkbenchTypes";
import { useDialogDismiss } from "../../hooks/useDialogDismiss";
import { Button } from "../ui/Button";
import { ChatPromptRow } from "./ChatPromptRow";
import { ChangesCard } from "./workbench/ChangesCard";
import { FeatureCard } from "./workbench/FeatureCard";
import { FinishCard } from "./workbench/FinishCard";
import { MapCard } from "./workbench/MapCard";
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
 * the branch and the loop's agent runs; Map is everything the thread holds,
 * each item once: what waits on you, what is open, what was settled, and the
 * cards Baxter sent, which were otherwise only findable by scrolling back;
 * and Suggestions is what to ask next.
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
  /** The open chat, whose living map the Map card lists; "" before it has one. */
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

        <MapCard sessionId={sessionId} onShowInThread={jumpTo} onOpenGallery={onOpenGallery} />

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
