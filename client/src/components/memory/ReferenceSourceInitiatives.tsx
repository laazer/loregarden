import { useState } from "react";
import { Link } from "react-router-dom";

import type { LibraryDetail, LinkResult, LinkedInitiative } from "../../api/referenceLibraryApi";
import { initiativePath } from "../../lib/appNavigation";
import { linkTargetsSummary } from "../../lib/referenceLibrary";
import { InitiativeUnlink } from "./ReferenceInitiativeUnlink";
import { ReferenceLinkButton } from "./ReferenceLinkModal";
import { NothingYet } from "../garden/GardenState";

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

function LinkedRow({
  sourceId,
  initiative,
  onUnlinked,
}: {
  sourceId: string;
  initiative: LinkedInitiative;
  onUnlinked: (message: string) => void;
}) {
  return (
    <li className="rl-initiative">
      <Link className="rl-ticket-link" to={initiativePath(initiative.id)}>
        <span className="rl-ticket-id">{initiative.external_id}</span> {initiative.title}
      </Link>
      <span className="rl-tags">brought {plural(initiative.members_added, "ticket")}</span>
      <InitiativeUnlink sourceId={sourceId} initiative={initiative} onUnlinked={onUnlinked} />
    </li>
  );
}

/**
 * Which initiatives this source feeds. Linking one brings the source's open
 * tickets into it as members (nothing is re-parented), and later passes add
 * the tickets they touch; unlinking takes out only what the link added.
 */
export function ReferenceSourceInitiatives({ detail }: { detail: LibraryDetail }) {
  const sourceId = detail.source.id;
  const [message, setMessage] = useState("");
  const [skipped, setSkipped] = useState<LinkResult["skipped"]>([]);

  return (
    <section className="rl-section" aria-labelledby="rl-initiatives-heading">
      <h3 id="rl-initiatives-heading">
        Initiatives following it <span className="count-pill">{detail.initiatives.length}</span>
      </h3>
      {detail.initiatives.length === 0 ? (
        <NothingYet line title="No initiative follows this source yet" action={null} />
      ) : (
        <ul className="rl-plain">
          {detail.initiatives.map((initiative) => (
            <LinkedRow
              key={initiative.id}
              sourceId={sourceId}
              initiative={initiative}
              onUnlinked={(text) => {
                setMessage(text);
                setSkipped([]);
              }}
            />
          ))}
        </ul>
      )}
      <ReferenceLinkButton
        detail={detail}
        onLinked={(result) => {
          setMessage(linkTargetsSummary(detail.source.name, result));
          setSkipped(result.initiatives.flatMap((link) => link.skipped));
        }}
      />
      <p className="rl-result" role="status">
        {message}
      </p>
      {skipped.length > 0 ? (
        <details className="rl-details">
          <summary>Why {plural(skipped.length, "ticket")} did not join</summary>
          <ul className="rl-plain">
            {skipped.map((skip) => (
              <li key={skip.ticket}>{skip.reason}</li>
            ))}
          </ul>
        </details>
      ) : null}
    </section>
  );
}
