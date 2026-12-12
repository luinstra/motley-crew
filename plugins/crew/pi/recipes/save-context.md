Save a context snapshot that survives compaction.

1. Get the timestamp with one `bash` call: `date -u +"%Y-%m-%dT%H:%M:%SZ"`.
2. With the `write` tool, write `<project-root>/.crew/context-snapshot.md` (this exact absolute path, which `/crew:restore-context` reads) in this shape:

```markdown
# Context Snapshot
Saved: <timestamp>

## Current Task
## Progress
## Key Decisions
## Files Modified This Session
## Important Context
## Next Steps
```

Fill each section specifically: what is done and pending, each decision with its reason, each changed file with what changed, the gotchas and user preferences compaction would lose, and the next actions in order.

3. Confirm with the absolute path you wrote.
