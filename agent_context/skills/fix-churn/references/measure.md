# Measuring churn

Read the live database read-only: `sqlite3 'file:<repo>/data/loregarden.db?mode=ro'`
(`mode=ro`, never `immutable=1`, which hides the WAL). Keep every query you run:
the re-measure in step 5 is the same query over a later window.

## Fixes against features, from git

A conventional subject (`fix(...)`, `feat(...)`) classifies itself. A ticket
commit (`lg-foo-123: Title (#n)`) does not: look its ticket up and use
`tickets.work_item_type` (`bug` is a fix; `feature`/`task` is not).

```sh
git log origin/main --since=2026-12-01 --until=2026-12-11 --format=%s \
  | awk '/^fix/{f++} /^feat/{n++} END{print "fix",f,"feat",n}'
git log origin/main --since=… --format=%s | grep -oE '^[a-z]+(-[a-z]+)*-[0-9]+' | sort -u
# → SELECT external_id, work_item_type FROM tickets WHERE external_id IN (…)
```

Group fixes by area with the commit scope (`fix(handoff)`), and say that ticket
commits carry none. "Fix on a recent change": a fix touching a file another
commit changed in the previous three days (`git log --format=%H --since` per file).

## Size: is the machine growing or shrinking

```sh
c=$(git rev-list -1 --before="2026-12-09 20:00" origin/main)
git ls-tree -r $c --name-only server/loregarden | grep '\.py$' | xargs -I{} git show $c:{} | wc -l
git ls-tree -r $c --name-only server/loregarden/services | grep -c '\.py$'
```

Tables with no rows name features to delete before fixing:
`SELECT name FROM sqlite_master WHERE type='table'`, then `count(*)` each.

## Invariants: how many known stuck states

```sh
for d in 2026-11-15 2026-12-11; do
  c=$(git rev-list -1 --before="$d 23:59" origin/main)
  echo "$d $(git grep -h -E '^[A-Z_]+ = Invariant\(' $c -- server/loregarden | wc -l)"
done
```

Re-entries (a guard that missed a writer):

```sql
SELECT title, count(*) FROM artifacts
WHERE kind='monitor_finding' AND title LIKE 'invariant_reentered:%'
  AND created_at >= datetime('now','-14 days')
GROUP BY 1 ORDER BY 2 DESC;
```

## Runs: harness failures vs work

```sql
SELECT failure_kind, count(*) FROM agent_runs
WHERE status='failed' AND started_at >= datetime('now','-14 days') GROUP BY 1;

SELECT substr(replace(stderr,char(10),' '),1,70) msg, count(*) n FROM agent_runs
WHERE status='failed' AND failure_kind='harness'
  AND started_at >= datetime('now','-14 days')
GROUP BY msg ORDER BY n DESC LIMIT 15;
```

`harness` is loregarden failing the agent (quota, missing repo, conflict storm,
lost lease), not the agent failing the work. A message repeating about once a
minute is a retry storm: find what re-dispatches it.

## Send-backs (rework reroutes)

One `rework_feedback` artifact per reroute; the cause is in its `context` text,
not in a column. Bucket by pattern, then **trace every row** in a bucket before
quoting its count.

```sql
SELECT CASE
  WHEN content_json LIKE '%handoff:%'  THEN 'handoff field'
  WHEN content_json LIKE '%evidence:%' THEN 'evidence'
  ELSE 'other' END cause,
  json_extract(content_json,'$.from_stage')||'>'||json_extract(content_json,'$.target_stage') edge,
  count(*)
FROM artifacts WHERE kind='rework_feedback'
  AND created_at >= datetime('now','-14 days')
GROUP BY 1,2 ORDER BY 3 DESC;
```

Read a sample of `other` by hand: real defects, findings filed mid-run, criteria
changed mid-run, and operator send-backs read differently and get different levers.

## A ticket tree that will not finish

Walk the whole subtree (`parent_ticket_id`, more than one level), then per
ticket: runs, agent-hours, criteria count, and whether it is a feature or a bug
found along the way. Many bugs done and features still in backlog means the tree
is fixing its own machinery.

## Conventions that fake a result

- Empty string is not `NULL`: `col IS NOT NULL` counts `''`. Use `coalesce(col,'') <> ''`.
- Enum columns store lower-case values (`builtin_autopilot`, `failed`).
- An orchestration table holds every run ever made: join to the ticket's latest
  (`ORDER BY created_at DESC LIMIT 1`) before calling a mismatch live.
- A zero can be the detector: say what it would have matched before reporting it.
