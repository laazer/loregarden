import { Link } from "react-router-dom";

import { initiativeDrivePath, initiativePath } from "../../lib/appNavigation";
import "./InitiativeViewSwitch.css";

export type InitiativeView = "plan" | "drive";

/**
 * The initiative page's two views, in its topbar: Plan (dates, pace, the
 * schedule) and Drive (Baxter finishing it, in the chat layout). Links, not
 * tabs: each view has its own URL, so the dock can open Drive full-page and a
 * view survives a reload.
 */
export function InitiativeViewSwitch({ initiativeId, current }: { initiativeId: string; current: InitiativeView }) {
  return (
    <nav className="initiative-view-switch" aria-label="Initiative views">
      <Link
        className={`tab-btn${current === "plan" ? " active" : ""}`}
        aria-current={current === "plan" ? "page" : undefined}
        to={initiativePath(initiativeId)}
      >
        Plan
      </Link>
      <Link
        className={`tab-btn${current === "drive" ? " active" : ""}`}
        aria-current={current === "drive" ? "page" : undefined}
        to={initiativeDrivePath(initiativeId)}
      >
        Drive
      </Link>
    </nav>
  );
}
