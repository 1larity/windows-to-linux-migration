# Windows To Linux Migration

![Windows To Linux Migration logo](w2llogo.png)

Definition-driven Python tooling for planning a Windows user-profile migration onto Linux.

Features

-   inventory standard user folders like `Desktop`, `Documents`, `Downloads`, `Pictures`, `Music`, and `Videos`
-   detect cross-platform app config for migrating.
-   identify Steam games.
-   resolve likely Linux targets using host-aware rules
-   generate dry-run plans and reports
-   apply selected migrations with conflict backups

## Architecture

The scanner is  driven by JSON migration definitions.

-   built-in definitions live under `migration_definitions/builtin`
-   the shared schema lives at `migration_definitions/schema-v1.json`
-   custom definition folders can be layered in with `--definitions-dir`
-   the engine handles definition loading, validation, scanning, target resolution, and reporting

Most migrations should be declarative. Python handlers are reserved for edge cases that are too complex to express safely in JSON alone.

## Built-In Coverage

Current built-in definitions include:

-   standard document folders
-   Steam local state
-   Steam games
-   VLC
-   LibreOffice
-   Firefox
-   OBS Studio
-   Audacity
-   GIMP


## Usage
Launch the wizard:

```bash
PYTHONPATH=src .venv/bin/python -m win2linux_migrator.cli wizard
```

CLI

Text output:

```bash
PYTHONPATH=src .venv/bin/python -m win2linux_migrator.cli scan   --source "/media/stellaris/58A615CFA615AE8E/Users/stellaris"
```

JSON output:

```bash
PYTHONPATH=src .venv/bin/python -m win2linux_migrator.cli scan   --source "/media/stellaris/58A615CFA615AE8E/Users/stellaris"   --json
```

With custom definitions:

```bash
PYTHONPATH=src .venv/bin/python -m win2linux_migrator.cli scan   --source "/media/stellaris/58A615CFA615AE8E/Users/stellaris"   --definitions-dir "./my-migrations"
```

Dry-run plan:

```bash
PYTHONPATH=src .venv/bin/python -m win2linux_migrator.cli plan   --source "/media/stellaris/58A615CFA615AE8E/Users/stellaris"
```

Apply selected items:

```bash
PYTHONPATH=src .venv/bin/python -m win2linux_migrator.cli apply   --source "/media/stellaris/58A615CFA615AE8E/Users/stellaris"   --definition vlc   --definition libreoffice
```


