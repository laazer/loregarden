import type { ReactNode } from "react";

import { BaxterAvatar } from "./BaxterAvatar";
// The welcome's rules live with the chat page that introduced them; every
// surface that opens on Baxter's welcome shares them rather than copying them.
import "../../pages/BaxterChatPage.css";
import "../../pages/BaxterChatGarden.css";

export function greetingFor(now: Date): string {
  const hour = now.getHours();
  if (hour < 12) return "Good morning";
  if (hour < 18) return "Good afternoon";
  return "Good evening";
}

export function formatDateLine(now: Date): string {
  return now.toLocaleDateString(undefined, {
    weekday: "long",
    month: "short",
    day: "numeric",
  });
}

/**
 * An empty Baxter thread's opening: the date, a greeting, one line on what is
 * waiting, and a note on what this thread is for. `/chat`, an initiative's
 * Drive view and a ticket's Chat view all open on it, inside their own
 * `baxter-chat-welcome` box (the box scrolls, so each page owns it and what
 * it holds), with the ask (`BaxterHero`) under it.
 */
export function BaxterWelcomeIntro({ now, summary, note }: { now: Date; summary: ReactNode; note?: ReactNode }) {
  return (
    <header className="baxter-chat-intro">
      <p className="baxter-chat-kicker">{formatDateLine(now)}</p>
      <h1 className="baxter-chat-greeting">{greetingFor(now)}</h1>
      <p className="baxter-chat-summary">{summary}</p>
      {note}
    </header>
  );
}

/** The welcome's ask: Baxter's face beside the composer and the prompts under it. */
export function BaxterHero({ children }: { children: ReactNode }) {
  return (
    <section className="baxter-chat-hero" aria-label="Ask Baxter">
      <div className="baxter-chat-hero-avatar">
        <BaxterAvatar variant="head" state="idle" size={64} label="Baxter" />
      </div>
      <div className="baxter-chat-hero-body">{children}</div>
    </section>
  );
}
