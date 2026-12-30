import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { useHeldFailure } from "../../hooks/useHeldFailure";
import { LoadFailed, NothingYet } from "../garden/GardenState";

interface Props {
  slug: string;
  currentVersion?: number;
}

/**
 * Version history for a studio agent: every edit appends an immutable snapshot.
 * Lists versions newest-first, lets you inspect a version's role body, and
 * restore an old version (which lands as a new head version — history is never
 * mutated).
 */
export function AgentVersionHistory({ slug, currentVersion }: Props) {
  const qc = useQueryClient();
  const [openVersion, setOpenVersion] = useState<number | null>(null);

  const versions = useQuery({
    // The failure is drawn where the rows would be, so a toast would say it twice.
    meta: { suppressErrorToast: true },
    queryKey: ["studio-agent-versions", slug],
    queryFn: () => api.studioAgentVersions(slug),
    enabled: Boolean(slug),
  });

  const detail = useQuery({
    meta: { suppressErrorToast: true },
    queryKey: ["studio-agent-version", slug, openVersion],
    queryFn: () => api.studioAgentVersion(slug, openVersion!),
    enabled: openVersion != null,
  });

  const restore = useMutation({
    meta: { errorTitle: "Restore agent version" },
    mutationFn: (version: number) => api.restoreStudioAgentVersion(slug, version),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["studio-agents"] });
      qc.invalidateQueries({ queryKey: ["studio-agent-versions", slug] });
      setOpenVersion(null);
    },
  });

  const versionsFailure = useHeldFailure(versions, slug);
  const detailFailure = useHeldFailure(detail, `${slug}/${openVersion}`);
  const rows = versions.data ?? [];
  const head = currentVersion ?? (rows[0]?.version ?? 1);

  // Folded by default on the agent's Overview: every edit is a version, and a
  // long list under Configuration buried the record above it.
  return (
    <details className="agent-version-history">
      <summary>
        Version history{rows.length ? ` · ${rows.length} versions, v${head} current` : ""}
      </summary>
      {versions.data ? null : versionsFailure ? (
        <LoadFailed line what="Versions" error={versionsFailure.error} onRetry={versions.refetch} />
      ) : (
        <p className="studio-muted">Loading…</p>
      )}
      {versions.data?.length === 0 ? (
        <NothingYet line title="No versions yet. Saving an edit makes the first." action={null} />
      ) : null}
      <ul className="studio-version-list">
        {rows.map((v) => {
          const isHead = v.version === head;
          const isOpen = v.version === openVersion;
          return (
            <li key={v.version} className="studio-version-item">
              <div className="studio-version-row">
                <span className="studio-version-tag">
                  v{v.version}
                  {isHead ? " · current" : ""}
                </span>
                <span className="studio-muted">{v.created_by}</span>
                <span className="studio-muted">
                  {new Date(v.created_at).toLocaleString()}
                </span>
                <span className="studio-version-actions">
                  <button
                    type="button"
                    className="btn-secondary btn-sm"
                    onClick={() => setOpenVersion(isOpen ? null : v.version)}
                  >
                    {isOpen ? "Hide" : "View"}
                  </button>
                  {!isHead && (
                    <button
                      type="button"
                      className="btn-secondary btn-sm"
                      disabled={restore.isPending}
                      onClick={() => restore.mutate(v.version)}
                    >
                      Restore
                    </button>
                  )}
                </span>
              </div>
              {v.change_note && (
                <p className="studio-version-note">{v.change_note}</p>
              )}
              {isOpen &&
                (detailFailure ? (
                  <LoadFailed
                    line
                    what={`Role text for v${v.version}`}
                    error={detailFailure.error}
                    onRetry={detail.refetch}
                  />
                ) : detail.isFetching ? (
                  <p className="studio-version-note">Loading the role text…</p>
                ) : detail.data?.snapshot?.role_body ? (
                  <pre
                    className="studio-version-body scroll-focus-ring"
                    role="group"
                    aria-label={`Role text for v${v.version}`}
                    tabIndex={0}
                  >
                    {detail.data.snapshot.role_body}
                  </pre>
                ) : (
                  <p className="studio-version-note">
                    No snapshot was stored for this version.
                  </p>
                ))}
            </li>
          );
        })}
      </ul>
    </details>
  );
}
