Write hierarchical `CLAUDE.md` guides for the project at `<project-root>`. A few well-made guides beat one per directory.

- The user may name a target directory (default: the project root), `--update` (refresh existing `CLAUDE.md` files only, create none) or `--dry-run` (list what you would write, write nothing).
- Write the root guide first: what the project does, its architecture, quick build and test commands, and an index linking every nested guide.
- Add a nested guide only for a key architectural layer, a complex subsystem, or a test tree with its own conventions. Skip vendor, generated and simple utility dirs.
- Each guide carries concrete patterns, common mistakes, and links to related guides. No boilerplate, no empty sections.
- Never touch `AGENTS.md` or any other instruction file this run did not create, except that `--update` may edit existing `CLAUDE.md` files. Without `--update`, leave existing `CLAUDE.md` files as they are.
- For a large tree you may map the structure first with the `crew_agent` tool, role `reader`.
