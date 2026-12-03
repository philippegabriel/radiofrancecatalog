# Python changes

After every set of edits to Python files, run Pyright from the project root:

```bash
uv run --locked --group test pyright
```

Set up the separate test and MCP environments as described in `docs/dependencies.md`.
Resolve reported errors before declaring the work complete. If the check cannot
run, report the blocker and do not claim that type checking passed.

Use `TypedDict` for dictionaries with known fields and the `type` keyword for
other type aliases. Annotate new or modified Python functions.

# Database access

- Put selection queries, inserts, updates and other meaningful database
  operations in named `.sql` files near the database access layer that uses them.
- Name database insertion modules and functions with `insert_` (for example,
  `insert_chunks.py` and `insert_chunk_set`).
- Keep transaction control and parameter binding in Python.
- Short, self-explanatory SQL may be inline when a separate file would add
  more indirection than clarity.

# Airflow

Always document newly created DAGs and tasks:

- Give each DAG a clear description and documentation explaining its purpose,
  execution flow, required configuration, and how to run it.
- Give each task function a docstring explaining what it does, its inputs and
  outputs, and any relevant side effects such as writing files, accessing a
  database, or publishing assets.
- Keep this documentation current when DAG or task behavior changes.
