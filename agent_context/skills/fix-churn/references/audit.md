# The audit: size, use and the rules against the code

What the first audit (2026-12-09) measured to answer "have I done good work, and
which 40% would you delete?". Run each read-only and keep the numbers: the
re-measure is the same commands later.

## How much there is, and who wrote it

```sh
git log origin/main --since=<project start> --oneline | wc -l
git log origin/main --since=<start> --format=%b | grep -c 'Co-Authored-By: Claude'
git ls-tree -r origin/main --name-only server/loregarden | grep '\.py$' | xargs -I{} git show origin/main:{} | wc -l
git ls-tree -r origin/main --name-only server/loregarden/services | grep -c '\.py$'
wc -l CLAUDE.md AGENTS.md agent_context/agents/common_assets/*.md   # what every turn pays to read
```

## What is used: lines against rows

Code with no rows behind it is code nobody uses. Per feature area, its source
lines (server and client) beside the row count of the tables it owns:

```sh
sqlite3 'file:data/loregarden.db?mode=ro' \
  "SELECT name FROM sqlite_master WHERE type='table' ORDER BY 1" |
while read t; do echo "$(sqlite3 'file:data/loregarden.db?mode=ro' "SELECT count(*) FROM \"$t\"") $t"; done | sort -n
```

Empty tables and tables of 25 rows or fewer name the first tier of deletions.
A table that is large but feeds nothing (check who reads it) is no better.

## Flat modules doing one job under many names

```sh
git ls-tree -r origin/main --name-only server/loregarden/services |
  sed -E 's#.*/##; s#_.*##' | sort | uniq -c | sort -rn | head -20
```

A prefix with 15 or more files (`ticket_*`, `run_*`, `merge_*` + `branch_*` +
`integration_*` + `worktree_*`) is a domain with no owner. Two modules keeping
the same ledger is the second tier.

## A gate gamed instead of a seam found

```sh
git ls-tree -r origin/main --name-only server/loregarden | grep '\.py$' |
  while read f; do echo "$(git show origin/main:$f | wc -l) $f"; done | sort -rn | head -10
```

Against `MAX_FILE_LINES` in `.lefthook/scripts/py_organization_check.py`: a
cluster of files a few lines under the cap was trimmed to pass, not split.

## The rules against the code

For each rule CLAUDE.md or a gate states, count the code that breaks it (e.g.
`git grep -c 'isinstance(' -- server/loregarden`) and the waivers
(`silent-ok:`, `py-silent: allow`, `ux-ok:`). A diff-scoped gate binds only the
next person to touch the file; the count says how far the code is from the rule.

## The backlog the machines write

```sql
SELECT w.slug, sum(t.state NOT IN ('done','wont_do')) open, sum(t.state='done') done
FROM tickets t JOIN workspaces w ON w.id=t.workspace_id GROUP BY 1 ORDER BY 2 DESC;
```

Then where new tickets come from: filed during runs (`ticket_discoveries.filed_ticket_id`),
by guards, by surveys, by people. A generator filling the backlog faster than
work drains it is the third tier: cut the generator, not the tickets one by one.

## The verdict's shape

What is good, once. Then each problem: the number, what it costs, what to cut.
Then the tiers, a keep list, and what you did not measure.
