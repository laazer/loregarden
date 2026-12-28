import { useCallback, useId, useRef, useState, type ReactNode } from "react";

import { useAnchoredPanelPosition } from "../../hooks/useAnchoredPanelPosition";
import { useDismissOnOutside } from "../../hooks/useDismissOnOutside";
import { Button } from "./Button";
import "./InfoLabel.css";

/**
 * A small "i" holding a description that would otherwise sit in the layout.
 * Pointing at it or tabbing to it shows the text; a click, tap or Enter keeps
 * it open until Escape, a second click, or focus moving elsewhere.
 */
export function InfoLabel({ label, children }: { label: string; children: ReactNode }) {
  const [shown, setShown] = useState(false);
  const [pinned, setPinned] = useState(false);
  const open = shown || pinned;
  const panelId = useId();
  const rootRef = useRef<HTMLSpanElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLSpanElement>(null);
  const panelStyle = useAnchoredPanelPosition(open, triggerRef, panelRef, { align: "left" });
  const close = useCallback(() => {
    setShown(false);
    setPinned(false);
  }, []);
  useDismissOnOutside(open, rootRef, close);

  return (
    <span
      ref={rootRef}
      className="info-label"
      onMouseEnter={() => setShown(true)}
      onMouseLeave={() => setShown(false)}
      onFocus={() => setShown(true)}
      onBlur={close}
    >
      <Button
        ref={triggerRef}
        variant="plain"
        className="info-label-trigger"
        aria-label={label}
        aria-expanded={open}
        aria-describedby={open ? panelId : undefined}
        onClick={() => (pinned ? close() : setPinned(true))}
      >
        i
      </Button>
      {open ? (
        <span
          ref={panelRef}
          id={panelId}
          role="tooltip"
          className="info-label-panel"
          style={panelStyle ?? { position: "fixed", visibility: "hidden" }}
        >
          {children}
        </span>
      ) : null}
    </span>
  );
}
