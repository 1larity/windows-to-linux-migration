from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .host import HostFacts, diagnose_steam_app
from .models import DefinitionScanResult


@dataclass(frozen=True)
class HandlerPlanOverride:
    target_path: str | None = None
    target_reason: str | None = None
    apply_mode: str | None = None
    notes: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


def resolve_handler_override(
    result: DefinitionScanResult,
    host_facts: HostFacts,
) -> HandlerPlanOverride | None:
    if not result.handler:
        return None
    if result.handler == "cities_skylines_ii":
        return _cities_skylines_ii_override(result, host_facts)
    if result.handler == "dyson_sphere_program":
        return _dyson_sphere_program_override(result, host_facts)
    return None


def _cities_skylines_ii_override(
    result: DefinitionScanResult,
    host_facts: HostFacts,
) -> HandlerPlanOverride | None:
    return _proton_compatdata_override(
        result,
        host_facts,
        relative=Path(
            "pfx/drive_c/users/steamuser/AppData/LocalLow/Colossal Order/Cities Skylines II"
        ),
        existing_note="Handler resolved an existing Proton compatdata target for Cities: Skylines II.",
        manifest_note="Handler detected an installed Steam manifest for Cities: Skylines II.",
    )


def _dyson_sphere_program_override(
    result: DefinitionScanResult,
    host_facts: HostFacts,
) -> HandlerPlanOverride | None:
    return _proton_compatdata_override(
        result,
        host_facts,
        relative=Path("pfx/drive_c/users/steamuser/Documents/Dyson Sphere Program"),
        existing_note="Handler resolved an existing Proton compatdata target for Dyson Sphere Program.",
        manifest_note="Handler detected an installed Steam manifest for Dyson Sphere Program.",
    )


def _proton_compatdata_override(
    result: DefinitionScanResult,
    host_facts: HostFacts,
    *,
    relative: Path,
    existing_note: str,
    manifest_note: str,
) -> HandlerPlanOverride | None:
    if not result.steam_app_id:
        return None

    diagnostics = diagnose_steam_app(host_facts, result.steam_app_id)
    for compatdata_root in diagnostics.compatdata_paths:
        compatdata_target = Path(compatdata_root) / relative
        if compatdata_target.exists():
            return HandlerPlanOverride(
                target_path=str(compatdata_target),
                target_reason="steam_compatdata_existing",
                apply_mode="merge",
                notes=(existing_note,),
            )

    if diagnostics.manifest_paths:
        return HandlerPlanOverride(
            notes=(
                manifest_note,
                "A Steam manifest exists, but no Proton compatdata root was verified yet. Leaving this item staged until the prefix exists.",
            ),
            warnings=(
                f"{result.definition_id}: Steam manifest found for app {result.steam_app_id}, but no Proton compatdata root exists yet.",
            ),
        )

    return None
