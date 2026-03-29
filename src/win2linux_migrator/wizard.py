from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QWizard,
    QWizardPage,
)

from .definitions import load_definitions
from .host import normalize_steam_library_path
from .planner import (
    apply_plan,
    build_dry_run_plan,
    default_output_dir,
    render_apply_markdown,
    render_plan_markdown,
    write_apply_artifacts,
    write_plan_artifacts,
)
from .models import ApplyReport, DefinitionScanResult, DryRunPlan, PlannedItem
from .planner import format_bytes
from .scanner import scan_rules
from .secure_store import (
    STEAM_WEB_API_KEY_SECRET,
    SecureStoreError,
    clear_secret,
    get_secret,
    set_secret,
)
from .steam_cloud_audit import (
    OwnedGameAudit,
    audit_owned_games,
    cache_refresh_recommendation,
    load_owned_games_snapshot,
    owned_games_cache_path,
    refresh_owned_games_cache,
    render_owned_game_audits,
    summarize_owned_game_audits,
)
from .ui_state import load_ui_state, push_recent_path, save_ui_state
from .windows_steam import detect_windows_steam_libraries


@dataclass
class WizardSession:
    source_root: Path | None = None
    output_dir: Path | None = None
    definitions_dirs: list[Path] | None = None
    linux_home: Path | None = None
    windows_steam_libraries: list[str] | None = None
    extra_steam_library_paths: list[Path] | None = None
    scan_results: list[DefinitionScanResult] | None = None
    selected_definition_ids: list[str] | None = None
    plan: DryRunPlan | None = None
    report: ApplyReport | None = None
    plan_markdown: str = ""
    apply_markdown: str = ""
    owned_audit_markdown: str = ""
    owned_audit_label: str = "Owned Steam Cloud audit"
    owned_games_cache_path: Path | None = None
    owned_games_last_refreshed_at: str = ""
    owned_game_audits: list[OwnedGameAudit] | None = None
    owned_audit_source_root: Path | None = None
    owned_audit_linux_home: Path | None = None
    owned_audit_extra_steam_library_paths: list[Path] | None = None


class ApplyWorker(QObject):
    finished = Signal(object, str)
    failed = Signal(str)
    progress = Signal(str)

    def __init__(self, plan: DryRunPlan, selected_definition_ids: list[str] | None) -> None:
        super().__init__()
        self._plan = plan
        self._selected_definition_ids = selected_definition_ids

    def run(self) -> None:
        try:
            report = apply_plan(
                self._plan,
                self._selected_definition_ids,
                progress_callback=self.progress.emit,
            )
            write_apply_artifacts(report)
            markdown = render_apply_markdown(report)
        except Exception as error:
            self.failed.emit(str(error))
            return
        self.finished.emit(report, markdown)


def summarize_selection(plan: DryRunPlan, selected_definition_ids: list[str]) -> str:
    selected = {item.definition_id for item in plan.items if item.definition_id in selected_definition_ids}
    selected_items = [item for item in plan.items if item.definition_id in selected]
    files = sum(item.file_count for item in selected_items)
    conflicts = sum(item.conflict_count for item in selected_items)
    bytes_total = sum(item.total_bytes for item in selected_items)
    return (
        f"Selected: {len(selected_items)} items, {files} files, "
        f"{format_bytes(bytes_total)}, {conflicts} conflicts"
    )


def format_item_detail(item) -> str:
    lines = [
        f"Name: {item.name}",
        f"Definition: {item.definition_id}",
        f"Kind: {item.kind}",
        f"Confidence: {item.confidence}",
        f"Apply mode: {item.apply_mode}",
        f"Target: {item.target_path or 'unresolved'}",
        f"Target reason: {item.target_reason or 'n/a'}",
        f"Files: {item.file_count}",
        f"Size: {format_bytes(item.total_bytes)}",
        f"Conflicts: {item.conflict_count}",
        f"Default selected: {item.default_selected}",
    ]
    if item.evidence:
        lines.append(f"Evidence: {', '.join(item.evidence)}")
    if item.risk_flags:
        lines.append(f"Risks: {', '.join(item.risk_flags)}")
    if item.notes:
        lines.append("")
        lines.append("Notes:")
        for note in item.notes:
            lines.append(f"- {note}")
    if item.file_actions:
        lines.append("")
        lines.append("Sample actions:")
        for action in item.file_actions[:10]:
            marker = "CONFLICT" if action.conflict else "COPY"
            lines.append(f"- [{marker}] {action.relative_path} -> {action.target_path}")
    return "\n".join(lines)


STEAM_ID64_RE = re.compile(r"^\d{17}$")
STEAM_WEB_API_KEY_RE = re.compile(r"^[0-9A-Fa-f]{32}$")


def validate_steam_credentials(steam_id: str, api_key: str) -> str | None:
    steam_id = steam_id.strip()
    api_key = api_key.strip()
    if not steam_id or not api_key:
        return None
    if STEAM_ID64_RE.fullmatch(steam_id):
        return None

    if STEAM_WEB_API_KEY_RE.fullmatch(steam_id):
        if STEAM_ID64_RE.fullmatch(api_key):
            return (
                "The value in SteamID64 looks like a Steam Web API key, and the value in Steam Web API key "
                "looks like a SteamID64. These two values appear to be swapped."
            )
        return (
            "The value in SteamID64 looks like a Steam Web API key, not a SteamID64.\n\n"
            "SteamID64 should be a 17-digit number."
        )

    return "SteamID64 should be a 17-digit number."


def format_steam_diagnostics(item: PlannedItem) -> str:
    diagnostics = item.steam_diagnostics
    if diagnostics is None:
        return "No Steam diagnostics for this item."

    lines = [
        f"Steam app id: {diagnostics.app_id}",
        f"Installed on host: {diagnostics.installed}",
    ]

    if diagnostics.searched_library_paths:
        lines.append("")
        lines.append("Searched Steam libraries:")
        for path in diagnostics.searched_library_paths:
            lines.append(f"- {path}")

    if diagnostics.manifest_paths:
        lines.append("")
        lines.append("Manifest paths:")
        for path in diagnostics.manifest_paths:
            lines.append(f"- {path}")

    if diagnostics.compatdata_paths:
        lines.append("")
        lines.append("Compatdata paths:")
        for path in diagnostics.compatdata_paths:
            lines.append(f"- {path}")

    if diagnostics.stale_library_paths:
        lines.append("")
        lines.append("Missing or stale Steam libraries:")
        for path in diagnostics.stale_library_paths:
            lines.append(f"- {path}")

    if not diagnostics.installed:
        lines.append("")
        lines.append("Guidance:")
        lines.append("- No installed Steam manifest or compatdata path was verified on this host.")
        lines.append("- Mount the library that contains this game, or install/run it once in Linux, then re-run the dry run.")

    if diagnostics.stale_library_paths:
        lines.append("- Steam has library paths configured that do not currently exist.")
        lines.append("- If a mount path changed, update Steam library folders so compatdata can be discovered correctly.")

    return "\n".join(lines)


def format_owned_game_audit_detail(audit: OwnedGameAudit) -> str:
    lines = [
        f"Name: {audit.name}",
        f"Steam app id: {audit.app_id}",
        f"Installed on Linux: {audit.installed_on_linux}",
        f"Steam Cloud category: {audit.category}",
        f"Steam userdata marker found: {audit.has_steam_userdata}",
        f"Steam Auto-Cloud marker found: {audit.has_steam_autocloud}",
    ]

    if audit.compatdata_paths:
        lines.append("")
        lines.append("Compatdata paths:")
        for path in audit.compatdata_paths:
            lines.append(f"- {path}")

    if audit.userdata_paths:
        lines.append("")
        lines.append("Steam userdata paths:")
        for path in audit.userdata_paths:
            lines.append(f"- {path}")

    if audit.autocloud_paths:
        lines.append("")
        lines.append("Auto-Cloud markers:")
        for path in audit.autocloud_paths:
            lines.append(f"- {path}")

    if audit.save_roots:
        lines.append("")
        lines.append("Local save-like roots:")
        for root in audit.save_roots[:10]:
            lines.append(
                f"- {root.root} | windows_match={root.windows_root_exists} | "
                f"samples: {', '.join(root.linux_sample_files[:3])}"
            )

    if audit.notes:
        lines.append("")
        lines.append("Notes:")
        for note in audit.notes:
            lines.append(f"- {note}")

    return "\n".join(lines)


class SourcePage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.state = load_ui_state()
        self.setTitle("Source")
        self.setSubTitle("Choose the mounted Windows profile and where reports should be written.")

        self.source_combo = self._build_path_combo("source")
        self.output_combo = self._build_path_combo("output")
        self.definitions_combo = self._build_path_combo("definitions")
        self.linux_home_combo = self._build_path_combo("linux_home")
        self.steam_id_edit = QLineEdit()
        self.steam_api_key_edit = QLineEdit()
        self.steam_api_key_edit.setEchoMode(QLineEdit.Password)
        self.steam_api_key_edit.setPlaceholderText(
            "Stored securely when available. Leave blank to reuse the saved key or STEAM_WEB_API_KEY."
        )
        self.steam_summary = QLabel()
        self.steam_summary.setWordWrap(True)
        self.steam_api_help = QLabel(
            "Optional: used for the owned Steam Cloud audit. "
            "Get a user Web API key from https://steamcommunity.com/dev/apikey while signed in to Steam. "
            "SteamID64 is saved in regular UI settings so the wizard can reuse it; the API key is stored separately."
        )
        self.steam_api_help.setWordWrap(True)
        self.steam_api_status = QLabel()
        self.steam_api_status.setWordWrap(True)
        self.steam_api_help_button = QPushButton("How To Get Key")
        self.steam_api_help_button.clicked.connect(self._show_steam_key_help)
        self.clear_steam_api_key_button = QPushButton("Clear Stored Key")
        self.clear_steam_api_key_button.clicked.connect(self._clear_stored_steam_key)
        self.show_advanced_checkbox = QCheckBox("Show advanced options")
        self.show_advanced_checkbox.toggled.connect(self._toggle_advanced)
        self.definitions_row = QWidget()
        self.steam_audit_widget = QWidget()

        self.source_combo.setCurrentText(self.state.get("source", [""])[0] if self.state.get("source") else "")
        self.output_combo.setCurrentText(
            self.state.get("output", [str(default_output_dir("wizard"))])[0]
            if self.state.get("output")
            else str(default_output_dir("wizard"))
        )
        self.definitions_combo.setCurrentText(
            self.state.get("definitions", [""])[0] if self.state.get("definitions") else ""
        )
        self.linux_home_combo.setCurrentText(
            self.state.get("linux_home", [str(Path.home())])[0]
            if self.state.get("linux_home")
            else str(Path.home())
        )
        self.steam_id_edit.setText(str(self.state.get("steam_id", "")).strip())
        self.show_advanced_checkbox.setChecked(bool(self.state.get("show_advanced", False)))
        self._refresh_secure_storage_status()

        self.registerField("source*", self.source_combo, "currentText", self.source_combo.currentTextChanged)
        self.registerField("output*", self.output_combo, "currentText", self.output_combo.currentTextChanged)
        self.registerField("definitions", self.definitions_combo, "currentText", self.definitions_combo.currentTextChanged)
        self.registerField("linux_home*", self.linux_home_combo, "currentText", self.linux_home_combo.currentTextChanged)
        self.registerField("steam_id", self.steam_id_edit)
        self.registerField("steam_api_key", self.steam_api_key_edit)

        self.source_combo.currentTextChanged.connect(self._notify_complete_changed)
        self.output_combo.currentTextChanged.connect(self._notify_complete_changed)
        self.linux_home_combo.currentTextChanged.connect(self._notify_complete_changed)
        self.steam_id_edit.textChanged.connect(self._refresh_steam_setup_summary)

        layout = QVBoxLayout()
        layout.addLayout(self._build_row("Windows profile", self.source_combo, self._pick_source))
        layout.addLayout(self._build_row("Output dir", self.output_combo, self._pick_output))
        self.definitions_row.setLayout(self._build_row("Definitions dir", self.definitions_combo, self._pick_definitions))
        self.definitions_row.setVisible(False)
        self.steam_audit_widget.setLayout(self._build_steam_audit_layout())
        self.steam_audit_widget.setVisible(False)
        layout.addWidget(self.show_advanced_checkbox)
        layout.addWidget(self.steam_summary)
        layout.addWidget(self.definitions_row)
        layout.addWidget(self.steam_audit_widget)
        layout.addLayout(self._build_row("Linux home", self.linux_home_combo, self._pick_linux_home))
        self.setLayout(layout)
        self._toggle_advanced(self.show_advanced_checkbox.isChecked())

    def _build_path_combo(self, key: str) -> QComboBox:
        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.NoInsert)
        combo.addItems(self.state.get(key, []))
        return combo

    def isComplete(self) -> bool:
        return all(
            (
                self.source_combo.currentText().strip(),
                self.output_combo.currentText().strip(),
                self.linux_home_combo.currentText().strip(),
            )
        )

    def _notify_complete_changed(self) -> None:
        self.completeChanged.emit()

    def _toggle_advanced(self, checked: bool) -> None:
        self.definitions_row.setVisible(checked)
        self.steam_audit_widget.setVisible(checked)

    def _build_row(self, label: str, edit: QComboBox, callback) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(QLabel(label))
        row.addWidget(edit, 1)
        button = QPushButton("Browse")
        button.clicked.connect(callback)
        row.addWidget(button)
        return row

    def _build_steam_audit_layout(self) -> QVBoxLayout:
        layout = QVBoxLayout()

        steam_id_row = QHBoxLayout()
        steam_id_row.addWidget(QLabel("SteamID64"))
        steam_id_row.addWidget(self.steam_id_edit, 1)
        layout.addLayout(steam_id_row)

        steam_key_row = QHBoxLayout()
        steam_key_row.addWidget(QLabel("Steam Web API key"))
        steam_key_row.addWidget(self.steam_api_key_edit, 1)
        steam_key_row.addWidget(self.clear_steam_api_key_button)
        steam_key_row.addWidget(self.steam_api_help_button)
        layout.addLayout(steam_key_row)
        layout.addWidget(self.steam_api_status)
        layout.addWidget(self.steam_api_help)
        return layout

    def _show_steam_key_help(self) -> None:
        QMessageBox.information(
            self,
            "Steam Web API Key",
            "\n".join(
                [
                    "To audit your owned Steam library, you need a user Web API key and your SteamID64.",
                    "",
                    "1. Sign in to Steam in your browser.",
                    "2. Visit https://steamcommunity.com/dev/apikey",
                    "3. Follow Steam's key registration form.",
                    "4. Paste the generated key into this wizard.",
                    "",
                    "The wizard stores the key in your system keychain when secure storage is available.",
                    "Owned-games data is cached locally in JSON so repeat audits do not keep hitting Steam.",
                ]
            ),
        )

    def _refresh_secure_storage_status(self) -> None:
        try:
            if get_secret(STEAM_WEB_API_KEY_SECRET):
                self.steam_api_status.setText(
                    "A Steam Web API key is already stored securely on this system. "
                    "For safety, the field stays blank when you reopen the wizard. "
                    "Leave it blank to reuse the stored key, or enter a new key to replace it."
                )
                self.steam_api_key_edit.setPlaceholderText(
                    "Stored securely on this system. Leave blank to reuse it, or enter a new key to replace it."
                )
            else:
                self.steam_api_status.setText(
                    "No stored Steam Web API key yet. Enter one here to save it in secure storage."
                )
                self.steam_api_key_edit.setPlaceholderText(
                    "Stored securely when available. Leave blank to reuse the saved key or STEAM_WEB_API_KEY."
                )
        except SecureStoreError as error:
            self.steam_api_status.setText(
                "Secure storage is unavailable right now. "
                f"Entered keys will stay session-only until a supported keychain backend is available. Details: {error}"
            )
            self.steam_api_key_edit.setPlaceholderText(
                "Secure storage is unavailable right now. Entered keys stay session-only."
            )
        self._refresh_steam_setup_summary()

    def _refresh_steam_setup_summary(self) -> None:
        steam_id = self.steam_id_edit.text().strip()
        try:
            has_stored_key = bool(get_secret(STEAM_WEB_API_KEY_SECRET))
            key_status = "saved securely" if has_stored_key else "not saved yet"
        except SecureStoreError:
            key_status = "session-only because secure storage is unavailable"
        steam_id_status = "saved" if steam_id else "not set"
        self.steam_summary.setText(
            f"Steam library check setup: SteamID64 is {steam_id_status}; Steam Web API key is {key_status}."
        )

    def _clear_stored_steam_key(self) -> None:
        try:
            clear_secret(STEAM_WEB_API_KEY_SECRET)
        except SecureStoreError as error:
            QMessageBox.warning(self, "Unable to clear stored key", str(error))
            return
        self.steam_api_key_edit.clear()
        self._refresh_secure_storage_status()
        QMessageBox.information(self, "Stored key cleared", "The saved Steam Web API key was removed.")

    def _pick_source(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select Windows profile")
        if directory:
            self.source_combo.setCurrentText(directory)

    def _pick_output(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select output directory")
        if directory:
            self.output_combo.setCurrentText(directory)

    def _pick_definitions(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select custom definitions directory")
        if directory:
            self.definitions_combo.setCurrentText(directory)

    def _pick_linux_home(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select Linux home")
        if directory:
            self.linux_home_combo.setCurrentText(directory)

    def validatePage(self) -> bool:
        state = load_ui_state()
        push_recent_path(state, "source", self.source_combo.currentText())
        push_recent_path(state, "output", self.output_combo.currentText())
        push_recent_path(state, "linux_home", self.linux_home_combo.currentText())
        if self.show_advanced_checkbox.isChecked():
            push_recent_path(state, "definitions", self.definitions_combo.currentText())
        state["steam_id"] = self.steam_id_edit.text().strip()
        state["show_advanced"] = self.show_advanced_checkbox.isChecked()

        credential_issue = validate_steam_credentials(
            self.steam_id_edit.text().strip(),
            self.steam_api_key_edit.text().strip(),
        )
        if credential_issue:
            QMessageBox.warning(self, "Check Steam credentials", credential_issue)
            return False

        entered_api_key = self.steam_api_key_edit.text().strip()
        if entered_api_key:
            try:
                set_secret(STEAM_WEB_API_KEY_SECRET, entered_api_key)
                self.steam_api_key_edit.clear()
            except SecureStoreError as error:
                QMessageBox.warning(
                    self,
                    "Secure storage unavailable",
                    "The Steam Web API key could not be saved securely, so it will only be available in this wizard session.\n\n"
                    f"{error}",
                )
        save_ui_state(state)
        self._refresh_secure_storage_status()
        return True


class ReviewPage(QWizardPage):
    def __init__(self, session: WizardSession) -> None:
        super().__init__()
        self.session = session
        self.plan_ready = False
        self._loading_started = False
        self.setTitle("Review Dry Run")
        self.setSubTitle("Inspect the generated plan and choose which items should be applied.")

        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        self.selection_summary_label = QLabel()
        self.selection_summary_label.setWordWrap(True)
        self.item_list = QListWidget()
        self.item_list.currentItemChanged.connect(self._update_item_detail)
        self.item_list.itemChanged.connect(self._sync_selection_state)
        self.extra_steam_label = QLabel()
        self.extra_steam_label.setWordWrap(True)
        self.windows_steam_label = QLabel()
        self.windows_steam_label.setWordWrap(True)
        self.status_label = QLabel("Waiting to start scan.")
        self.status_label.setWordWrap(True)
        status_height = (self.status_label.fontMetrics().lineSpacing() * 3) + 12
        self.status_label.setMinimumHeight(status_height)
        self.status_label.setMaximumHeight(status_height)
        self.status_label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.detail_preview = QTextEdit()
        self.detail_preview.setReadOnly(True)
        self.conflict_list = QListWidget()
        self.conflict_label = QLabel("Conflicts for selected item")
        self.steam_preview = QTextEdit()
        self.steam_preview.setReadOnly(True)
        self.steam_label = QLabel("Steam diagnostics for selected item")
        self.owned_audit_preview = QTextEdit()
        self.owned_audit_preview.setReadOnly(True)
        self.owned_audit_label = QLabel("Owned Steam Cloud audit")

        self.select_defaults_button = QPushButton("Select Defaults")
        self.select_safe_button = QPushButton("Select No-Conflict Safe Items")
        self.select_all_button = QPushButton("Select All")
        self.clear_button = QPushButton("Clear Selection")
        self.refresh_plan_button = QPushButton("Refresh Dry Run")
        self.add_steam_library_button = QPushButton("Add Steam Library")
        self.clear_steam_libraries_button = QPushButton("Clear Added Steam Libraries")
        self.run_owned_audit_button = QPushButton("Run Owned Steam Audit")
        self.refresh_owned_audit_button = QPushButton("Refresh Owned Steam Data")

        self.select_defaults_button.clicked.connect(self._select_defaults)
        self.select_safe_button.clicked.connect(self._select_safe)
        self.select_all_button.clicked.connect(self._select_all)
        self.clear_button.clicked.connect(self._clear_selection)
        self.refresh_plan_button.clicked.connect(self._refresh_plan)
        self.add_steam_library_button.clicked.connect(self._add_steam_library)
        self.clear_steam_libraries_button.clicked.connect(self._clear_steam_libraries)
        self.run_owned_audit_button.clicked.connect(self._run_owned_audit)
        self.refresh_owned_audit_button.clicked.connect(self._refresh_owned_audit)

        layout = QVBoxLayout()
        layout.addWidget(self.summary_label)
        layout.addWidget(self.selection_summary_label)
        layout.addWidget(self.extra_steam_label)
        layout.addWidget(self.windows_steam_label)

        controls = QHBoxLayout()
        controls.addWidget(self.select_defaults_button)
        controls.addWidget(self.select_safe_button)
        controls.addWidget(self.select_all_button)
        controls.addWidget(self.clear_button)
        controls.addWidget(self.refresh_plan_button)
        controls.addWidget(self.add_steam_library_button)
        controls.addWidget(self.clear_steam_libraries_button)
        controls.addWidget(self.run_owned_audit_button)
        controls.addWidget(self.refresh_owned_audit_button)
        controls.addStretch(1)
        layout.addLayout(controls)

        content = QHBoxLayout()
        content.addWidget(self.item_list, 1)

        right_pane = QVBoxLayout()
        right_pane.addWidget(self.detail_preview, 3)
        right_pane.addWidget(self.conflict_label)
        right_pane.addWidget(self.conflict_list, 2)
        right_pane.addWidget(self.steam_label)
        right_pane.addWidget(self.steam_preview, 2)
        right_pane.addWidget(self.owned_audit_label)
        right_pane.addWidget(self.owned_audit_preview, 2)
        content.addLayout(right_pane, 2)
        layout.addLayout(content, 1)
        layout.addWidget(self.status_label)
        self.setLayout(layout)

    def initializePage(self) -> None:
        if self._can_reuse_existing_plan():
            self.plan_ready = False
            self._loading_started = False
            self.summary_label.setText("Using the existing dry run.")
            self.selection_summary_label.setText("Restoring your previous selection...")
            self.status_label.setText("Loading saved dry run...")
            self._populate_plan_view(
                self.session.plan,
                preserve_selected_ids=self.session.selected_definition_ids,
                status_message="Dry run already loaded.",
            )
            return

        self._show_manual_scan_state()

    def isComplete(self) -> bool:
        return self.plan_ready and self.session.plan is not None

    def _start_reload_plan(self) -> None:
        if self._loading_started:
            return
        self._loading_started = True
        self._reload_plan(rescan_profile=True)

    def _show_manual_scan_state(self) -> None:
        self.plan_ready = False
        self._loading_started = False
        self.refresh_plan_button.setText("Run Dry Run")
        self.summary_label.setText("No dry run loaded for the current settings.")
        self.selection_summary_label.setText("Use 'Run Dry Run' when you want to scan this Windows profile.")
        self.status_label.setText("Dry run is waiting for you to start it.")
        self.item_list.clear()
        self.detail_preview.clear()
        self.conflict_list.clear()
        self.steam_preview.clear()
        self._restore_owned_audit_preview()
        self.completeChanged.emit()

    def _can_reuse_existing_plan(self) -> bool:
        if self.session.plan is None:
            return False
        source_root = Path(self.field("source"))
        output_dir = Path(self.field("output"))
        linux_home = Path(self.field("linux_home"))
        definitions_text = str(self.field("definitions")).strip()
        definitions_dirs = [Path(definitions_text)] if definitions_text else []
        return (
            self.session.source_root == source_root
            and self.session.output_dir == output_dir
            and self.session.linux_home == linux_home
            and (self.session.definitions_dirs or []) == definitions_dirs
        )

    def _reload_plan(
        self,
        preserve_selected_ids: list[str] | None = None,
        rescan_profile: bool = True,
    ) -> None:
        self.refresh_plan_button.setText("Refresh Dry Run")
        source_root = Path(self.field("source"))
        output_dir = Path(self.field("output"))
        linux_home = Path(self.field("linux_home"))
        definitions_text = str(self.field("definitions")).strip()
        definitions_dirs = [Path(definitions_text)] if definitions_text else []
        extra_steam_library_paths = list(self.session.extra_steam_library_paths or [])
        if self.session.extra_steam_library_paths is None:
            state = load_ui_state()
            extra_steam_library_paths = [
                normalize_steam_library_path(Path(path))
                for path in state.get("steam_library", [])
            ]
        windows_steam_libraries = detect_windows_steam_libraries(source_root)

        definitions = load_definitions(definitions_dirs)
        should_rescan = rescan_profile or self.session.scan_results is None
        current_context = (
            self.session.source_root != source_root
            or self.session.linux_home != linux_home
            or (self.session.definitions_dirs or []) != definitions_dirs
        )
        if current_context:
            should_rescan = True

        if should_rescan:
            self._set_status(f"Loaded {len(definitions)} definitions. Starting profile scan...")
            results = scan_rules(
                source_root,
                definitions,
                linux_home=linux_home,
                progress_callback=self._set_status,
            )
            self.session.scan_results = results
        else:
            self._set_status("Reusing cached profile scan. Rebuilding Steam diagnostics and plan...")
            results = list(self.session.scan_results)
        self._set_status("Building dry-run plan...")
        plan = build_dry_run_plan(
            source_root,
            linux_home,
            results,
            output_dir,
            extra_steam_library_paths=extra_steam_library_paths,
        )
        write_plan_artifacts(plan)

        self.session.source_root = source_root
        self.session.output_dir = output_dir
        self.session.definitions_dirs = definitions_dirs
        self.session.linux_home = linux_home
        self.session.windows_steam_libraries = [
            library.resolved_path or library.windows_path for library in windows_steam_libraries
        ]
        self.session.extra_steam_library_paths = extra_steam_library_paths
        self.session.plan = plan
        self.session.plan_markdown = render_plan_markdown(plan)
        if self._owned_audit_context_changed(
            source_root=source_root,
            linux_home=linux_home,
            extra_steam_library_paths=extra_steam_library_paths,
        ):
            self.session.owned_audit_markdown = ""
            self.session.owned_audit_label = "Owned Steam Cloud audit"
            self.session.owned_game_audits = None
            self.session.owned_audit_source_root = None
            self.session.owned_audit_linux_home = None
            self.session.owned_audit_extra_steam_library_paths = None
        self._populate_plan_view(
            plan,
            preserve_selected_ids=preserve_selected_ids,
            status_message="Dry run complete.",
        )

    def _populate_plan_view(
        self,
        plan: DryRunPlan | None,
        preserve_selected_ids: list[str] | None = None,
        status_message: str = "Dry run complete.",
    ) -> None:
        if plan is None:
            return

        summary = plan.summary
        self.summary_label.setText(
            f"Dry run: {summary['items']} items, {summary['files']} files, {summary['conflicts']} conflicts"
        )
        extra_steam_library_paths = list(self.session.extra_steam_library_paths or [])
        if extra_steam_library_paths:
            self.extra_steam_label.setText(
                "Added Steam libraries: "
                + ", ".join(str(path) for path in extra_steam_library_paths)
            )
        else:
            self.extra_steam_label.setText("Added Steam libraries: none")

        windows_steam_libraries = list(self.session.windows_steam_libraries or [])
        if windows_steam_libraries:
            self.windows_steam_label.setText(
                "Detected Windows Steam libraries: " + ", ".join(windows_steam_libraries)
            )
        else:
            self.windows_steam_label.setText("Detected Windows Steam libraries: none")

        self._populate_review_list(plan, preserve_selected_ids=preserve_selected_ids)

        if self.item_list.count():
            self.item_list.setCurrentRow(0)
        self._refresh_selection_summary()
        self._restore_owned_audit_preview()
        self.plan_ready = True
        self.status_label.setText(status_message)
        self.completeChanged.emit()

    def _add_steam_library(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select Steam library root")
        if not directory:
            return
        normalized = normalize_steam_library_path(Path(directory))
        extra_paths = list(self.session.extra_steam_library_paths or [])
        if normalized not in extra_paths:
            extra_paths.append(normalized)
        self.session.extra_steam_library_paths = extra_paths
        self._save_extra_steam_libraries(extra_paths)
        self.plan_ready = False
        self.completeChanged.emit()
        self._reload_plan(
            preserve_selected_ids=self._current_selected_ids(),
            rescan_profile=False,
        )

    def _clear_steam_libraries(self) -> None:
        self.session.extra_steam_library_paths = []
        self._save_extra_steam_libraries([])
        self.plan_ready = False
        self.completeChanged.emit()
        self._reload_plan(
            preserve_selected_ids=self._current_selected_ids(),
            rescan_profile=False,
        )

    def validatePage(self) -> bool:
        selected_ids = self._current_selected_ids()
        self.session.selected_definition_ids = selected_ids
        return True

    def _set_all(self, mode: str) -> None:
        if not self.session.plan:
            return
        for index in range(self.item_list.count()):
            widget_item = self.item_list.item(index)
            if str(widget_item.data(Qt.UserRole + 1)) != "plan":
                continue
            definition_id = str(widget_item.data(Qt.UserRole))
            plan_item = next(
                item for item in self.session.plan.items if item.definition_id == definition_id
            )
            if mode == "defaults":
                checked = plan_item.default_selected
            elif mode == "safe":
                checked = (
                    plan_item.apply_mode not in {"manual_review", "stage_only"}
                    and plan_item.conflict_count == 0
                )
            elif mode == "all":
                checked = True
            else:
                checked = False
            widget_item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self._refresh_selection_summary()

    def _select_defaults(self) -> None:
        self._set_all("defaults")

    def _select_safe(self) -> None:
        self._set_all("safe")

    def _select_all(self) -> None:
        self._set_all("all")

    def _clear_selection(self) -> None:
        self._set_all("none")

    def _refresh_plan(self) -> None:
        self.plan_ready = False
        self.completeChanged.emit()
        self._reload_plan(
            preserve_selected_ids=self._current_selected_ids(),
            rescan_profile=True,
        )

    def _current_selected_ids(self) -> list[str]:
        selected_ids: list[str] = []
        for index in range(self.item_list.count()):
            item = self.item_list.item(index)
            if str(item.data(Qt.UserRole + 1)) != "plan":
                continue
            if item.checkState() == Qt.Checked:
                selected_ids.append(str(item.data(Qt.UserRole)))
        return selected_ids

    def _refresh_selection_summary(self) -> None:
        if not self.session.plan:
            self.selection_summary_label.setText("No plan loaded.")
            return
        selected_ids = self._current_selected_ids()
        self.selection_summary_label.setText(summarize_selection(self.session.plan, selected_ids))

    def _sync_selection_state(self, _item: QListWidgetItem) -> None:
        self._refresh_selection_summary()

    def _set_status(self, message: str) -> None:
        self.status_label.setText(f"Status: {message}")
        from PySide6.QtWidgets import QApplication

        QApplication.processEvents()

    def _steam_api_key_value(self) -> str:
        explicit = str(self.field("steam_api_key")).strip()
        if explicit:
            return explicit
        try:
            stored = get_secret(STEAM_WEB_API_KEY_SECRET).strip()
            if stored:
                return stored
        except SecureStoreError:
            pass
        return os.environ.get("STEAM_WEB_API_KEY", "").strip()

    def _steam_id_value(self) -> str:
        explicit = str(self.field("steam_id")).strip()
        if explicit:
            return explicit
        stored = str(load_ui_state().get("steam_id", "")).strip()
        if stored:
            return stored
        return os.environ.get("STEAM_ID64", "").strip()

    def _save_extra_steam_libraries(self, library_paths: list[Path]) -> None:
        state = load_ui_state()
        state["steam_library"] = [str(path) for path in library_paths]
        save_ui_state(state)

    def _owned_games_cache_path(self) -> Path | None:
        steam_id = self._steam_id_value()
        if not steam_id:
            return None
        return owned_games_cache_path(steam_id)

    def _persist_owned_games_cache_metadata(self, cache_path: Path, fetched_at: str | None) -> None:
        state = load_ui_state()
        state["steam_id"] = self._steam_id_value()
        state["owned_games_cache_path"] = str(cache_path)
        state["owned_games_last_refreshed_at"] = fetched_at or ""
        save_ui_state(state)
        self.session.owned_games_cache_path = cache_path
        self.session.owned_games_last_refreshed_at = fetched_at or ""

    def _load_cached_owned_games_snapshot(self):
        cache_path = self._owned_games_cache_path()
        if cache_path is None or not cache_path.exists():
            return None
        snapshot = load_owned_games_snapshot(cache_path)
        self._persist_owned_games_cache_metadata(cache_path, snapshot.fetched_at)
        return snapshot

    def _reset_owned_audit_preview(self) -> None:
        steam_id = self._steam_id_value()
        api_key = self._steam_api_key_value()
        cached_snapshot = None
        cache_path = self._owned_games_cache_path()
        if cache_path and cache_path.exists():
            try:
                cached_snapshot = load_owned_games_snapshot(cache_path)
            except Exception:
                cached_snapshot = None

        if cached_snapshot is not None:
            cache_time = cached_snapshot.fetched_at or "unknown time"
            refresh_note = cache_refresh_recommendation(cached_snapshot.fetched_at)
            extra_line = f"\n{refresh_note}" if refresh_note else ""
            self.owned_audit_preview.setPlainText(
                "Owned library audit is ready to run from cached data.\n"
                f"Cached GetOwnedGames snapshot: {cache_time}\n"
                f"Cache file: {cache_path}\n"
                "Use 'Run Owned Steam Audit' to audit the cached snapshot, or 'Refresh Owned Steam Data' to fetch a new one."
                f"{extra_line}"
            )
        elif steam_id and api_key:
            self.owned_audit_preview.setPlainText(
                "Owned library audit is ready to run.\n"
                "No cached GetOwnedGames snapshot is stored yet.\n"
                "Use 'Run Owned Steam Audit' to fetch and cache your library, or 'Refresh Owned Steam Data' to force a fresh API refresh."
            )
        else:
            self.owned_audit_preview.setPlainText(
                "Owned library audit is optional.\n"
                "Add a SteamID64 and a stored, session, or environment Steam Web API key on the Source page advanced options to enable cache creation."
            )
        self.owned_audit_label.setText("Owned Steam Cloud audit")
        self.session.owned_audit_label = "Owned Steam Cloud audit"

    def _restore_owned_audit_preview(self) -> None:
        if self.session.owned_audit_markdown:
            self.owned_audit_preview.setPlainText(self.session.owned_audit_markdown)
            self.owned_audit_label.setText(self.session.owned_audit_label)
            return
        self._reset_owned_audit_preview()

    def _refresh_owned_audit(self) -> None:
        self._run_owned_audit(force_refresh=True)

    def _run_owned_audit(self, force_refresh: bool = False) -> None:
        steam_id = self._steam_id_value()
        api_key = self._steam_api_key_value()
        source_root = Path(self.field("source"))
        linux_home = Path(self.field("linux_home"))
        extra_steam_library_paths = list(self.session.extra_steam_library_paths or [])
        credential_issue = validate_steam_credentials(steam_id, api_key)
        if credential_issue:
            QMessageBox.warning(self, "Check Steam credentials", credential_issue)
            return
        try:
            snapshot = None
            cache_path = self._owned_games_cache_path()
            if cache_path and cache_path.exists() and not force_refresh:
                self._set_status("Loading cached owned Steam games...")
                snapshot = self._load_cached_owned_games_snapshot()
            else:
                if not steam_id or not api_key:
                    missing_parts: list[str] = []
                    if not steam_id:
                        missing_parts.append("SteamID64")
                    if not api_key:
                        missing_parts.append("Steam Web API key")
                    missing_text = " and ".join(missing_parts)
                    QMessageBox.information(
                        self,
                        "Steam audit needs credentials",
                        "\n".join(
                            [
                                f"Missing: {missing_text}.",
                                "",
                                f"SteamID64 found: {'yes' if bool(steam_id) else 'no'}",
                                f"Steam Web API key found: {'yes' if bool(api_key) else 'no'}",
                                "",
                                "Set them on the Source page advanced options first.",
                            ]
                        ),
                    )
                    return
                action = "Refreshing owned Steam games..." if force_refresh else "Fetching owned Steam games..."
                self._set_status(action)
                snapshot = refresh_owned_games_cache(api_key, steam_id, cache_path=cache_path)
                if cache_path is not None:
                    self._persist_owned_games_cache_metadata(cache_path, snapshot.fetched_at)

            owned_games = list(snapshot.games)
            self._set_status("Auditing owned Steam games against local save evidence...")
            audits = audit_owned_games(
                owned_games,
                linux_home=linux_home,
                extra_steam_library_paths=extra_steam_library_paths,
                windows_source_root=source_root,
            )
        except Exception as error:
            QMessageBox.warning(
                self,
                "Owned Steam audit failed",
                str(error),
            )
            self._reset_owned_audit_preview()
            self._set_status("Dry run complete.")
            return

        summary = summarize_owned_game_audits(audits)
        source_lines = []
        if snapshot is not None and snapshot.fetched_at:
            source_lines.append(f"Cached GetOwnedGames snapshot: {snapshot.fetched_at}")
        if snapshot is not None and snapshot.path:
            source_lines.append(f"Cache file: {snapshot.path}")
        refresh_note = cache_refresh_recommendation(snapshot.fetched_at if snapshot is not None else None)
        if refresh_note:
            source_lines.append(refresh_note)
        rendered_audit = render_owned_game_audits(audits)
        if source_lines:
            rendered_audit = "\n".join([*source_lines, "", rendered_audit])
        self.session.owned_audit_markdown = rendered_audit
        self.session.owned_game_audits = list(audits)
        self.session.owned_audit_source_root = source_root
        self.session.owned_audit_linux_home = linux_home
        self.session.owned_audit_extra_steam_library_paths = extra_steam_library_paths
        self.owned_audit_preview.setPlainText(self.session.owned_audit_markdown)
        self.session.owned_audit_label = (
            "Owned Steam Cloud audit "
            f"({summary['owned_games']} owned, {summary['cannot_rely_on_steam_cloud']} cannot rely on Steam Cloud)"
        )
        self.owned_audit_label.setText(self.session.owned_audit_label)
        if self.session.plan is not None:
            self._populate_review_list(
                self.session.plan,
                preserve_selected_ids=self._current_selected_ids(),
            )
            if self.item_list.count() and self.item_list.currentRow() < 0:
                self.item_list.setCurrentRow(0)
        self._set_status("Dry run complete.")

    def _update_item_detail(
        self,
        current: QListWidgetItem | None,
        _previous: QListWidgetItem | None,
    ) -> None:
        self.conflict_list.clear()
        if not self.session.plan or current is None:
            self.detail_preview.clear()
            self.steam_preview.clear()
            return

        entry_type = str(current.data(Qt.UserRole + 1) or "plan")
        if entry_type == "owned_audit":
            app_id = int(current.data(Qt.UserRole))
            audit = next(
                item for item in (self.session.owned_game_audits or []) if item.app_id == app_id
            )
            self.detail_preview.setPlainText(format_owned_game_audit_detail(audit))
            self.steam_preview.setPlainText(
                "Installed Steam game summary from the owned library check.\n\n"
                "These entries are informational. They are not direct migration actions."
            )
            self.steam_label.setText(f"Steam details for installed game (app {audit.app_id})")
            self.conflict_label.setText("Conflicts for selected item")
            self.conflict_list.addItem("Steam audit entries do not create apply-time conflicts on their own.")
            return

        definition_id = str(current.data(Qt.UserRole))
        plan_item = next(item for item in self.session.plan.items if item.definition_id == definition_id)
        self.detail_preview.setPlainText(format_item_detail(plan_item))
        self.steam_preview.setPlainText(format_steam_diagnostics(plan_item))
        if plan_item.steam_diagnostics:
            self.steam_label.setText(
                f"Steam diagnostics for selected item (app {plan_item.steam_diagnostics.app_id})"
            )
        else:
            self.steam_label.setText("Steam diagnostics for selected item")

        conflict_actions = [action for action in plan_item.file_actions if action.conflict]
        self.conflict_label.setText(
            f"Conflicts for selected item ({len(conflict_actions)})"
        )
        if not conflict_actions:
            self.conflict_list.addItem("No conflicting target files for this item.")
            return
        for action in conflict_actions[:50]:
            self.conflict_list.addItem(f"{action.relative_path} -> {action.target_path}")

    def _populate_review_list(
        self,
        plan: DryRunPlan,
        preserve_selected_ids: list[str] | None = None,
    ) -> None:
        self.item_list.clear()
        preserved = set(preserve_selected_ids or [])
        for item in plan.items:
            label = (
                f"{item.name} [{item.kind}] "
                f"{item.file_count} files, conflicts={item.conflict_count}, mode={item.apply_mode}"
            )
            widget_item = QListWidgetItem(label)
            widget_item.setFlags(widget_item.flags() | Qt.ItemIsUserCheckable)
            checked = item.default_selected
            if preserve_selected_ids is not None:
                checked = item.definition_id in preserved
            widget_item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            widget_item.setData(Qt.UserRole, item.definition_id)
            widget_item.setData(Qt.UserRole + 1, "plan")
            self.item_list.addItem(widget_item)

        installed_audits = [
            audit for audit in (self.session.owned_game_audits or []) if audit.installed_on_linux
        ]
        for audit in installed_audits:
            label = (
                f"{audit.name} [installed_steam_game] "
                f"category={audit.category}, userdata={audit.has_steam_userdata}, "
                f"autocloud={audit.has_steam_autocloud}"
            )
            widget_item = QListWidgetItem(label)
            widget_item.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
            widget_item.setData(Qt.UserRole, audit.app_id)
            widget_item.setData(Qt.UserRole + 1, "owned_audit")
            self.item_list.addItem(widget_item)

    def _owned_audit_context_changed(
        self,
        *,
        source_root: Path,
        linux_home: Path,
        extra_steam_library_paths: list[Path],
    ) -> bool:
        if self.session.owned_game_audits is None:
            return False
        return (
            self.session.owned_audit_source_root != source_root
            or self.session.owned_audit_linux_home != linux_home
            or (self.session.owned_audit_extra_steam_library_paths or []) != extra_steam_library_paths
        )


class ConfirmApplyPage(QWizardPage):
    def __init__(self, session: WizardSession) -> None:
        super().__init__()
        self.session = session
        self.setTitle("Confirm Apply")
        self.setSubTitle("Guided apply will back up conflicting target files before copying.")

        self.summary_label = QLabel()
        self.confirm_checkbox = QCheckBox("I want to apply the selected migration items")
        self.selection_hint = QLabel("Final selection. Untick anything you do not want to apply.")
        self.selection_hint.setWordWrap(True)
        self.selected_items_list = QListWidget()
        self.selected_items_list.itemChanged.connect(self._sync_selection_summary)

        layout = QVBoxLayout()
        layout.addWidget(self.summary_label)
        layout.addWidget(self.selection_hint)
        layout.addWidget(self.selected_items_list, 1)
        layout.addWidget(self.confirm_checkbox)
        self.setLayout(layout)

    def initializePage(self) -> None:
        selected = self.session.selected_definition_ids or []
        if self.session.plan:
            self.selected_items_list.clear()
            selected_set = set(selected)
            for item in self.session.plan.items:
                widget_item = QListWidgetItem(
                    f"{item.name} [{item.kind}] - {item.file_count} files, "
                    f"{format_bytes(item.total_bytes)}, conflicts={item.conflict_count}, "
                    f"mode={item.apply_mode}"
                )
                widget_item.setFlags(widget_item.flags() | Qt.ItemIsUserCheckable)
                widget_item.setCheckState(Qt.Checked if item.definition_id in selected_set else Qt.Unchecked)
                widget_item.setData(Qt.UserRole, item.definition_id)
                self.selected_items_list.addItem(widget_item)
            self._sync_selection_summary()
        else:
            self.summary_label.setText(
                f"Selected items: {len(selected)}\nOutput dir: {self.session.output_dir}"
            )
            self.selected_items_list.clear()
        self.confirm_checkbox.setChecked(False)

    def validatePage(self) -> bool:
        selected_ids: list[str] = []
        for index in range(self.selected_items_list.count()):
            item = self.selected_items_list.item(index)
            if item.checkState() == Qt.Checked:
                selected_ids.append(str(item.data(Qt.UserRole)))
        self.session.selected_definition_ids = selected_ids
        if not selected_ids:
            QMessageBox.warning(self, "No items selected", "Select at least one migration item to continue.")
            return False
        if not self.confirm_checkbox.isChecked():
            QMessageBox.warning(self, "Apply not confirmed", "Tick the confirmation box to continue.")
            return False
        return True

    def _sync_selection_summary(self, _item: QListWidgetItem | None = None) -> None:
        selected_ids: list[str] = []
        for index in range(self.selected_items_list.count()):
            item = self.selected_items_list.item(index)
            if item.checkState() == Qt.Checked:
                selected_ids.append(str(item.data(Qt.UserRole)))
        if self.session.plan:
            self.summary_label.setText(
                f"{summarize_selection(self.session.plan, selected_ids)}\nOutput dir: {self.session.output_dir}"
            )


class ResultPage(QWizardPage):
    def __init__(self, session: WizardSession) -> None:
        super().__init__()
        self.session = session
        self.setTitle("Results")
        self.setFinalPage(True)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.preview = QTextEdit()
        self.preview.setReadOnly(True)
        self._worker_thread: QThread | None = None
        self._worker: ApplyWorker | None = None
        self._apply_started = False
        self._apply_running = False
        self._progress_lines: list[str] = []
        layout = QVBoxLayout()
        layout.addWidget(self.status_label)
        layout.addWidget(self.preview)
        self.setLayout(layout)

    def _set_preview_text(self, text: str, *, follow_latest: bool = False) -> None:
        self.preview.setPlainText(text)
        if not follow_latest:
            return
        cursor = self.preview.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.preview.setTextCursor(cursor)
        self.preview.ensureCursorVisible()
        scrollbar = self.preview.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def initializePage(self) -> None:
        if not self.session.plan:
            self.status_label.setText("No plan was generated.")
            self.preview.setPlainText("No plan was generated.")
            return
        if self.session.report is not None and self.session.apply_markdown:
            self.status_label.setText("Apply complete.")
            self.preview.setPlainText(self.session.apply_markdown)
            self._set_running_state(False)
            self.completeChanged.emit()
            return

        self._apply_started = False
        self._apply_running = True
        self._progress_lines = []
        self.status_label.setText("Preparing apply...")
        self.preview.setPlainText(
            "Apply is starting in the background.\n\n"
            "Progress will appear here file by file."
        )
        self._set_running_state(True)
        self.completeChanged.emit()
        QTimer.singleShot(0, self._start_apply_worker)

    def isComplete(self) -> bool:
        return self.session.report is not None and not self._apply_running

    def is_apply_running(self) -> bool:
        return self._apply_running

    def _set_running_state(self, running: bool) -> None:
        wizard = self.wizard()
        if not isinstance(wizard, QWizard):
            return
        wizard.button(QWizard.BackButton).setEnabled(not running)
        wizard.button(QWizard.CancelButton).setEnabled(not running)
        wizard.button(QWizard.FinishButton).setEnabled(not running)

    def _start_apply_worker(self) -> None:
        if self._apply_started or self.session.plan is None:
            return
        self._apply_started = True
        self._worker_thread = QThread(self)
        self._worker = ApplyWorker(self.session.plan, self.session.selected_definition_ids)
        self._worker.moveToThread(self._worker_thread)
        self._worker_thread.started.connect(self._worker.run)
        self._worker.progress.connect(self._on_apply_progress)
        self._worker.finished.connect(self._on_apply_finished)
        self._worker.failed.connect(self._on_apply_failed)
        self._worker_thread.start()

    def _cleanup_worker(self) -> None:
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None
        if self._worker_thread is not None:
            self._worker_thread.deleteLater()
            self._worker_thread = None

    def _finalize_worker_thread(self) -> None:
        if self._worker_thread is not None:
            if self._worker_thread.isRunning():
                self._worker_thread.quit()
                self._worker_thread.wait()
            self._cleanup_worker()

    def _on_apply_progress(self, message: str) -> None:
        self.status_label.setText(message)
        self._progress_lines.append(message)
        if len(self._progress_lines) > 200:
            self._progress_lines = self._progress_lines[-200:]
        self._set_preview_text("\n".join(self._progress_lines), follow_latest=True)

    def _on_apply_finished(self, report: ApplyReport, markdown: str) -> None:
        self.session.report = report
        self.session.apply_markdown = markdown
        self._apply_running = False
        self._finalize_worker_thread()
        self.status_label.setText("Apply complete.")
        self.preview.setPlainText(markdown)
        self._set_running_state(False)
        self.completeChanged.emit()

    def _on_apply_failed(self, error_message: str) -> None:
        self._apply_running = False
        self._finalize_worker_thread()
        self.status_label.setText("Apply failed.")
        self.preview.setPlainText(f"Apply failed before a report could be written.\n\n{error_message}")
        self._set_running_state(False)
        self.completeChanged.emit()


class MigrationWizard(QWizard):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Windows to Linux Migration Wizard")
        self.resize(960, 720)
        self.session = WizardSession()
        self.addPage(SourcePage())
        self.addPage(ReviewPage(self.session))
        self.addPage(ConfirmApplyPage(self.session))
        self.addPage(ResultPage(self.session))

    def closeEvent(self, event: QCloseEvent) -> None:
        result_page = self.page(3)
        if isinstance(result_page, ResultPage) and result_page.is_apply_running():
            QMessageBox.information(
                self,
                "Apply still running",
                "The migration is still copying files. Please wait until the Results page says apply is complete.",
            )
            event.ignore()
            return
        super().closeEvent(event)


def launch_wizard() -> int:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    wizard = MigrationWizard()
    wizard.show()
    return app.exec()
