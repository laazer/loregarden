/**
 * The dependency lines one source file declared, one row each.
 *
 * Read-only on purpose (UI-EDGES-BOUNDS): adding, removing or retargeting a
 * ref before the import would give one relation two writers. Edges are edited
 * afterwards on the created ticket's own Dependencies card, which confirms
 * before removing one. So there is no button, field or select in a row.
 *
 * Rendered in the file's own order rather than grouped by state, because the
 * thing an operator does with this list is compare it against the file.
 */

import type { TicketImportDependencyRef } from "../api/client";
import { dependencyChip } from "../lib/importDependencyChips";
import { StatusChip } from "./ui/StatusChip";

export function ImportPreviewDependencyRows({
  dependencies,
}: {
  dependencies: TicketImportDependencyRef[];
}) {
  if (dependencies.length === 0) return null;

  return (
    <div className="import-preview-field-span">
      <div className="import-preview-field-label">
        Dependency line{dependencies.length === 1 ? "" : "s"}
      </div>
      <ul className="import-preview-dependency-list">
        {dependencies.map((dependency, index) => {
          const chip = dependencyChip(dependency.resolution);
          return (
            <li key={`${index}:${dependency.ref}`} className="import-preview-dependency-row">
              <span className="count-pill">{dependency.ref}</span>
              {dependency.label && (
                <span className="import-preview-dependency-label">{dependency.label}</span>
              )}
              <StatusChip tone={chip.tone} label={chip.label} />
            </li>
          );
        })}
      </ul>
    </div>
  );
}
