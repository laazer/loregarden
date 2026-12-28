import { useState } from "react";

/** How a Studio index column is sorted; the value `aria-sort` takes. */
export type SortDirection = "ascending" | "descending";

/** A column the operator can sort the index by. */
export interface SortableIndexColumn<K extends string> {
  key: K;
  label: string;
  numeric: boolean;
  /** The direction a first click sorts: most or worst first, for numbers. */
  first: SortDirection;
  sortable?: true;
}

/**
 * A column with no sort control. A categorical label nobody can order usefully
 * is a header with no button, which is also how `aria-sort` stays off it.
 */
export interface StaticIndexColumn {
  key: string;
  label: string;
  numeric: boolean;
  sortable: false;
}

export type IndexColumn<K extends string> = SortableIndexColumn<K> | StaticIndexColumn;

export function useIndexSort<K extends string>(initial: { key: K; dir: SortDirection }) {
  const [sort, setSort] = useState(initial);
  const onSort = (column: SortableIndexColumn<K>) =>
    setSort((current) =>
      current.key === column.key
        ? { key: column.key, dir: current.dir === "ascending" ? "descending" : "ascending" }
        : { key: column.key, dir: column.first },
    );
  return { sort, onSort };
}
