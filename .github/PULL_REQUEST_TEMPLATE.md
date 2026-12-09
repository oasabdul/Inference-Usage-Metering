## Summary

<!-- What changed and why? Link the issue or describe the operational problem. -->

## Type of change

- [ ] Bug fix
- [ ] Ingestion or validation behaviour
- [ ] Aggregation, export, or retention behaviour
- [ ] Authentication, tenant scoping, or administration
- [ ] Documentation or examples only
- [ ] CI, packaging, or tooling

## Checklist

- [ ] The change is focused and does not include unrelated refactors.
- [ ] Tests cover the new or changed behaviour, including failure paths.
- [ ] Documentation is updated, or the change needs no documentation.
- [ ] `CHANGELOG.md` has an entry for code, tests, schema, or behaviour changes.
- [ ] `uv run ruff check .` passes.
- [ ] `uv run mypy src` passes.
- [ ] `uv run pytest -m "not integration" -q` passes.
- [ ] `uv run usage-metering demo` still succeeds offline.
- [ ] No prompts, completions, request bodies, API keys, tokens, customer data, or real credentials are included.
- [ ] Missing token usage remains `NULL`; nothing estimates or invents token counts.

## Database and API compatibility

<!--
Does this add or change an Alembic revision, event schema, endpoint, response
shape, or retention semantics? Describe upgrade and rollback implications.
Write "none" when not applicable.
-->

## How this was tested

<!--
List the commands you ran and the scenarios you exercised. Use synthetic token
counts. For integration tests, confirm the database was disposable.
-->
