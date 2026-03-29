# AGENTS.md

Guidance for AI coding agents working in the Windows-to-Linux migration project.

This repository is building a conservative migration tool that scans a mounted Windows profile, explains what it found, and only performs guided writes after a dry run and backup plan exist.

## Primary Objectives

1. Keep migrations safe, reviewable, and reversible.
2. Prefer explicit rules over clever guessing.
3. Preserve user data and existing Linux state.
4. Keep the product spec in Obsidian aligned with meaningful findings and scope changes.

## Environment

- Project root uses a local virtual environment at `.venv`.
- Prefer project-local tools over global interpreters.

### Common Commands

```bash
# Activate the venv
source .venv/bin/activate

# Run the current CLI
PYTHONPATH=src .venv/bin/python -m win2linux_migrator.cli scan --source "/path/to/windows/profile"

# Run tests
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v

# Run pytest-based checks if added later
PYTHONPATH=src .venv/bin/pytest
```

## Scope And Change Control

- Solve one problem at a time.
- Keep edits tight and avoid drive-by refactors.
- Do not expand migration coverage silently. If a new app, path family, or safety rule is introduced, update the notes with the reasoning.
- Do not promise full fidelity for Windows-only apps or unsupported game save formats.
- Preserve existing public interfaces unless the task explicitly requires a change.

## Migration Safety Rules

- Dry run comes before guided apply.
- No blind writes into live Linux config directories.
- Back up existing Linux targets before overwrite or merge behavior.
- Prefer staging or manual-review buckets for lower-confidence mappings.
- Exclude caches, logs, crash dumps, temporary files, shader caches, and other disposable artifacts unless the task explicitly requires them.

## Game Save Rules

- Treat Steam-related saves as three distinct cases:
  - `userdata` or `remotecache.vdf` evidence
  - local profile saves with `steam_autocloud.vdf`
  - local profile saves with no cloud marker found
- Do not claim a game is "non-cloud" unless the evidence is strong.
- Absence of `steam_autocloud.vdf` does not prove absence of Steam Cloud or game-native sync.
- Proton titles may store Linux-side saves under Steam `compatdata`; check that before assuming Linux has no example save.
- When a game is ambiguous, record the uncertainty and preserve the discovered paths for manual review.

## Obsidian Notes

- The Obsidian vault is part of the working spec.
- Update the relevant note when discovery changes:
  - supported app and game coverage
  - host-specific path rules
  - safety model
  - migration workflow
  - important research findings
- Keep workspace copies in `obsidian_notes/` in sync before copying them into the vault.

## Code And Design Guidelines

- Prefer small, single-responsibility modules.
- Prefer declarative JSON migration definitions over hard-coded per-app logic.
- Keep the engine generic: definition loading, validation, detection, planning, backup, and apply should live in shared code.
- Reserve Python handlers for exceptional cases that cannot be expressed safely in JSON alone.
- Add type hints for new or modified Python functions when practical.
- Use concise docstrings for new modules, classes, and public functions.
- Keep orchestrator layers thin and push filesystem details into focused helpers.
- Use explicit data structures for rules, scan results, dry-run plans, and apply reports.

## Testing Expectations

- Add or update focused tests for behavior changes.
- Keep tests deterministic and filesystem-safe.
- Use fixtures or temporary directories instead of real user data when possible.
- Prioritize tests for:
  - include and exclude filtering
  - target resolution
  - dry-run planning
  - backup behavior
  - conflict handling

## Recommended Workflow

1. Read the relevant code and notes first.
2. Confirm the safety impact of the requested change.
3. Make the smallest viable implementation change.
4. Add or update tests where behavior changes.
5. Update `obsidian_notes/` if the product understanding changed.
6. Summarize findings, risks, and validation clearly.
