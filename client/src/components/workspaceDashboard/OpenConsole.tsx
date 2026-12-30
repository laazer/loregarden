import { Link } from "react-router-dom";

import { pathForPage } from "../../lib/appNavigation";
import { useUiStore } from "../../state/uiStore";

/** The way from an empty section to where its first row is made. */
export function OpenConsole({ workspaceSlug }: { workspaceSlug: string }) {
  const setWorkspace = useUiStore((s) => s.setWorkspace);
  return (
    <Link className="btn-secondary" to={pathForPage("dashboard")} onClick={() => setWorkspace(workspaceSlug)}>
      Open in Console
    </Link>
  );
}
