/**
 * The shapes the ticket importer speaks: what one parsed work item looks like
 * before it is created, how each of its dependency lines resolved, and what
 * each source file is represented by afterwards.
 *
 * Split out of `types.ts`, which is at its module-length cap. The three
 * dependency outcomes are decided on the server and only rendered here.
 */

import type { WorkItemType } from "./types";

export interface TicketImportFile {
  name: string;
  content: string;
}

/**
 * Where one dependency line of a source file resolves to, decided by the
 * server once (D1): the preview endpoint classifies every ref and the import
 * endpoint recomputes it from the database. The client renders this and
 * classifies nothing — a second, async answer on the client reads
 * `outside_workspace` as a confident wrong answer while the workspace ticket
 * query is still in flight.
 */
export type TicketImportDependencyResolution =
  | "in_batch"
  | "already_here"
  | "outside_workspace";

/** One `- <ref> (<label>)` line under a source file's `## Dependencies`. */
export interface TicketImportDependencyRef {
  /** The ref verbatim as the file wrote it, spaces included (`adam Sprint 1`). */
  ref: string;
  /** The parenthetical, or `""` where the line carried none. */
  label: string;
  resolution: TicketImportDependencyResolution;
}

export interface TicketImportItem {
  title: string;
  work_item_type: WorkItemType;
  description?: string;
  acceptance_criteria?: string[];
  priority?: number;
  milestone?: string;
  external_id?: string;
  parent_external_id?: string;
  parent_ticket_id?: string | null;
  source_format?: string;
  source_label?: string;
  preview_markdown?: string;
  /** Absolute path of the file this item was parsed from. */
  source_path?: string;
  /**
   * The same file relative to the directory the operator browsed from, or the
   * absolute path when it is not under that root. Never a basename: 56 files
   * in one directory all share one.
   */
  source_relative_path?: string;
  depends_on?: TicketImportDependencyRef[];
}

export interface TicketImportPreviewResponse {
  tickets: TicketImportItem[];
  errors: string[];
  warnings: string[];
  total: number;
  by_type: Record<string, number>;
  formats: string[];
  show_preview: boolean;
  mode?: string;
  studio_context?: Record<string, unknown> | null;
  /** Every dependency line parsed from the batch, however it resolved. */
  dependency_line_count?: number;
  /** The lines that will become edges: `in_batch` + `already_here`. */
  edge_count?: number;
  /** The lines naming something this workspace does not hold. */
  outside_workspace_count?: number;
}

/** What one source file is now represented by in the workspace. */
export interface TicketImportSourceFile {
  source_path: string;
  source_relative_path: string;
  ticket_ids: string[];
  external_ids: string[];
  edges_created: number;
  /** `"<source_relative_path> → <ref>"` for each line that produced no edge. */
  unresolved_refs: string[];
  /**
   * Every item parsed from the file was created AND every ref that resolved
   * inside the workspace became an edge. Not "no errors", which reads true for
   * a file whose edge silently failed.
   */
  complete: boolean;
  /** `""` when complete, otherwise one sentence naming what is missing. */
  incomplete_reason: string;
}

export interface TicketImportResult {
  created_count: number;
  ticket_ids: string[];
  errors: string[];
  edges_created?: number;
  unresolved_refs?: string[];
  /** One entry per source file, source-filename ascending. */
  source_files?: TicketImportSourceFile[];
}
