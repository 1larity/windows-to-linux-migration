# Migration Definitions

This folder is the start of a definition-driven migration catalog.

The intended architecture is:

- the engine loads built-in JSON definitions from this folder
- definitions describe detection, filtering, target resolution hints, and safety metadata
- users can add their own definitions later from additional folders
- the engine validates every definition against the shared schema before use

## Design Principles

- Prefer declarative definitions for common migrations.
- Keep the engine responsible for scanning, planning, backups, and apply behavior.
- Use code-backed handlers only when a migration cannot be expressed safely in JSON alone.

## Likely Definition Fields

- `id`
- `display_name`
- `kind`
- `windows_sources`
- `include_globs`
- `exclude_globs`
- `linux_targets`
- `confidence`
- `risk_flags`
- `detection`
- `notes`

## Future Layout

- `schema-v1.json`
- `builtin/*.json`
- `examples/*.json`

## Important Constraint

JSON definitions should be powerful enough to cover the common case, but not so powerful that they become an unsafe scripting language.
