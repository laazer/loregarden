/**
 * Two versions of a prompt, line by line, for reading side by side.
 *
 * Prompts are prose wrapped into lines, so a changed line is paired with the line
 * it replaced and the changed words are marked within both.
 */

export interface DiffWord {
  text: string;
  changed: boolean;
}

/** A line on one side only, or a changed line beside the one it became. */
export interface ChangedRow {
  kind: "changed";
  before: DiffWord[] | null;
  after: DiffWord[] | null;
}

export interface SameRow {
  kind: "same";
  text: string;
}

/** A run of identical lines a reader can skip. */
export interface FoldedRows {
  kind: "fold";
  lines: string[];
}

export type DiffRow = ChangedRow | SameRow | FoldedRows;

export interface PromptDiff {
  rows: DiffRow[];
  /** Lines only in the first text, and only in the second. */
  removed: number;
  added: number;
}

type Op = { side: "same" | "before" | "after"; text: string };

/** Longest-common-subsequence edit script. Shared ends are cut off first, so the
 *  table covers only the middle that differs. */
function editScript(before: readonly string[], after: readonly string[]): Op[] {
  let start = 0;
  while (start < before.length && start < after.length && before[start] === after[start]) start++;
  let endA = before.length;
  let endB = after.length;
  while (endA > start && endB > start && before[endA - 1] === after[endB - 1]) {
    endA--;
    endB--;
  }
  const a = before.slice(start, endA);
  const b = after.slice(start, endB);
  const length = Array.from({ length: a.length + 1 }, () => new Uint32Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      length[i][j] = a[i] === b[j] ? length[i + 1][j + 1] + 1 : Math.max(length[i + 1][j], length[i][j + 1]);
    }
  }
  const same = (text: string): Op => ({ side: "same", text });
  const ops: Op[] = before.slice(0, start).map(same);
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      ops.push(same(a[i]));
      i++;
      j++;
    } else if (i < a.length && (j >= b.length || length[i + 1][j] >= length[i][j + 1])) {
      ops.push({ side: "before", text: a[i++] });
    } else {
      ops.push({ side: "after", text: b[j++] });
    }
  }
  return ops.concat(before.slice(endA).map(same));
}

const tokens = (line: string) => line.match(/\s+|\S+/g) ?? [];

/** Below this share of words in common, two lines are a removal and an addition. */
const ALIKE = 0.4;

function alike(a: string, b: string): boolean {
  const wordsA = new Set(a.split(/\W+/).filter(Boolean));
  const wordsB = b.split(/\W+/).filter(Boolean);
  if (!wordsA.size || !wordsB.length) return false;
  return wordsB.filter((word) => wordsA.has(word)).length / Math.max(wordsA.size, wordsB.length) > ALIKE;
}

const plain = (text: string): DiffWord[] => [{ text, changed: false }];

/** Neighbouring words of one kind join, and a space between two changed words belongs to
 *  them, so a changed phrase is one mark. */
function wordsOf(ops: Op[], side: "before" | "after"): DiffWord[] {
  const own = ops.filter((op) => op.side === "same" || op.side === side);
  const isChanged = (op: Op | undefined) => op !== undefined && op.side !== "same";
  const words: DiffWord[] = [];
  own.forEach((op, index) => {
    const between = !op.text.trim() && isChanged(own.at(index + 1)) && index > 0 && isChanged(own[index - 1]);
    const changed = isChanged(op) || between;
    const last = words.at(-1);
    if (last && last.changed === changed) last.text += op.text;
    else words.push({ text: op.text, changed });
  });
  return words;
}

function changedRows(before: string[], after: string[]): ChangedRow[] {
  const rows: ChangedRow[] = [];
  // Held back so a block of unlike lines reads as what went, then what came.
  let additions: ChangedRow[] = [];
  for (let i = 0; i < Math.max(before.length, after.length); i++) {
    const a = before.at(i);
    const b = after.at(i);
    if (a !== undefined && b !== undefined && alike(a, b)) {
      const ops = editScript(tokens(a), tokens(b));
      rows.push(...additions, { kind: "changed", before: wordsOf(ops, "before"), after: wordsOf(ops, "after") });
      additions = [];
      continue;
    }
    if (a !== undefined) rows.push({ kind: "changed", before: plain(a), after: null });
    if (b !== undefined) additions.push({ kind: "changed", before: null, after: plain(b) });
  }
  return rows.concat(additions);
}

/** Identical lines kept in view beside a change, and the fewest worth folding. */
const CONTEXT = 1;
const FEWEST_FOLDED = 3;

function sameRows(lines: string[], atStart: boolean, atEnd: boolean): DiffRow[] {
  const from = atStart ? 0 : CONTEXT;
  const to = lines.length - (atEnd ? 0 : CONTEXT);
  const show = (text: string): SameRow => ({ kind: "same", text });
  if (to - from < FEWEST_FOLDED) return lines.map(show);
  return [...lines.slice(0, from).map(show), { kind: "fold", lines: lines.slice(from, to) }, ...lines.slice(to).map(show)];
}

export function promptDiff(before: string, after: string): PromptDiff {
  const ops = editScript(before.trim().split("\n"), after.trim().split("\n"));
  const rows: DiffRow[] = [];
  let removed = 0;
  let added = 0;
  for (let i = 0; i < ops.length; ) {
    const same = ops[i].side === "same";
    let end = i;
    while (end < ops.length && (ops[end].side === "same") === same) end++;
    const run = ops.slice(i, end);
    if (same) {
      rows.push(...sameRows(run.map((op) => op.text), i === 0, end === ops.length));
    } else {
      const gone = run.filter((op) => op.side === "before").map((op) => op.text);
      const come = run.filter((op) => op.side === "after").map((op) => op.text);
      removed += gone.length;
      added += come.length;
      rows.push(...changedRows(gone, come));
    }
    i = end;
  }
  return { rows, removed, added };
}
