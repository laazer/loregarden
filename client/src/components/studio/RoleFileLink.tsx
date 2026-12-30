import { Link } from "react-router-dom";

import type { PromptRecord } from "./promptRecord";
import { roleFileTag } from "./promptRecord";

interface Props {
  record: Pick<PromptRecord, "name" | "role_file_state">;
  /** The page that shows the two side by side. */
  to: string;
}

/** Shown only for a text that differs from its file; opens the two side by side. */
export function RoleFileLink({ record, to }: Props) {
  const tag = roleFileTag(record);
  if (!tag) return null;
  return (
    <Link
      className="studio-record-tag role-file-tag"
      data-state={record.role_file_state}
      to={to}
      aria-label={`${tag}: compare ${record.name} with its file`}
    >
      {tag}
    </Link>
  );
}
