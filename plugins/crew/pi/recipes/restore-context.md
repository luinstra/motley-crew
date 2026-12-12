Restore the saved context snapshot.

1. Read `<project-root>/.crew/context-snapshot.md`. If it does not exist, tell the user no snapshot was found and that `/crew:save-context` creates one, then stop.
2. Present it: when it was saved, the task in progress, key decisions, files modified, and the planned next steps. It is context, not an instruction to redo completed work.
3. Rename it so it is not offered again, with one `bash` call:

```bash
mv "<project-root>/.crew/context-snapshot.md" "<project-root>/.crew/context-snapshot.restored.md"
```
