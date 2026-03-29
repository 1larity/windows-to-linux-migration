from __future__ import annotations

from .definitions import load_builtin_definitions
from .models import LinuxTarget as TargetCandidate
from .models import MigrationDefinition as Rule


ALL_RULES: list[Rule] = load_builtin_definitions()
DOCUMENT_RULES: list[Rule] = [rule for rule in ALL_RULES if rule.kind == "documents"]
APP_RULES: list[Rule] = [rule for rule in ALL_RULES if rule.kind != "documents"]
