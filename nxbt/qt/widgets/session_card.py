from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ...controller.input import packet_is_idle
from ..input_backends.keyboard import KEYBOARD_PROVIDER_ID, KeyboardInputBackend
from ..models import SessionRecord
from .controller_preview import ControllerPreviewWidget


class SessionCard(QWidget):
    provider_changed = pyqtSignal(int, object)
    run_macro_requested = pyqtSignal(int, str)
    stop_macro_requested = pyqtSignal(int)
    clear_macro_requested = pyqtSignal(int)
    remove_requested = pyqtSignal(int)

    def __init__(self, session: SessionRecord, parent=None):
        super().__init__(parent)
        self.session = session
        self.setObjectName("sessionCard")
        self.setMinimumWidth(480)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(10, 10, 10, 10)
        root_layout.setSpacing(8)

        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(0, 0, 0, 0)
        self.title_label = QLabel(f"Controller #{session.controller_index}", self)
        self.state_label = QLabel(self)
        self.remove_button = QPushButton("Remove", self)
        self.remove_button.clicked.connect(self._emit_remove_requested)
        header_layout.addWidget(self.title_label)
        header_layout.addStretch(1)
        header_layout.addWidget(self.state_label)
        header_layout.addWidget(self.remove_button)
        root_layout.addLayout(header_layout)

        content_layout = QHBoxLayout()
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(8)
        content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        preview_group = QGroupBox("Live Preview", self)
        preview_group_layout = QVBoxLayout(preview_group)
        preview_group_layout.setContentsMargins(8, 12, 8, 8)
        self.preview = ControllerPreviewWidget(self)
        self.preview.set_colors(session.body_color, session.button_color)
        preview_group_layout.addWidget(self.preview)
        self.motion_label = QLabel(self)
        self.motion_label.setWordWrap(True)
        preview_group_layout.addWidget(self.motion_label)
        self._set_motion_status("Motion Sensor: Default IMU", False)
        preview_group.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Fixed,
        )
        content_layout.addWidget(preview_group, 0)
        content_layout.setAlignment(preview_group, Qt.AlignmentFlag.AlignTop)

        controls_container = QWidget(self)
        controls_layout = QVBoxLayout(controls_container)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(8)

        info_group = QGroupBox("Session Details", self)
        info_layout = QGridLayout(info_group)
        info_layout.setContentsMargins(8, 12, 8, 8)
        self.adapter_label = QLabel(self)
        self.adapter_label.setWordWrap(True)
        self.connection_label = QLabel(self)
        self.connection_label.setWordWrap(True)
        self.input_combo = QComboBox(self)
        self.input_combo.currentIndexChanged.connect(self._emit_provider_changed)
        self.provider_note = QLabel(self)
        self.provider_note.setWordWrap(True)
        self.provider_note.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        info_layout.addWidget(QLabel("Adapter", self), 0, 0)
        info_layout.addWidget(self.adapter_label, 0, 1)
        info_layout.addWidget(QLabel("Connection", self), 1, 0)
        info_layout.addWidget(self.connection_label, 1, 1)
        info_layout.addWidget(QLabel("Input Backend", self), 2, 0)
        info_layout.addWidget(self.input_combo, 2, 1)
        info_layout.addWidget(self.provider_note, 3, 0, 1, 2)
        controls_layout.addWidget(info_group)

        self.keymap_group = self._build_keymap_group()
        self.keymap_group.setVisible(False)
        controls_layout.addWidget(self.keymap_group)

        macro_group = QGroupBox("Macros", self)
        macro_layout = QVBoxLayout(macro_group)
        macro_layout.setContentsMargins(8, 12, 8, 8)
        macro_layout.setSpacing(6)
        self.macro_editor = QPlainTextEdit(self)
        self.macro_editor.setPlaceholderText("Type a macro using the NXBT macro syntax.")
        self.macro_editor.setMinimumHeight(84)
        self.macro_editor.setMaximumHeight(110)
        macro_font = self.macro_editor.font()
        macro_font.setFamily("Consolas")
        macro_font.setPointSize(max(macro_font.pointSize() - 1, 8))
        self.macro_editor.setFont(macro_font)
        macro_actions = QHBoxLayout()
        macro_actions.setContentsMargins(0, 0, 0, 0)
        self.run_macro_button = QPushButton("Run Macro", self)
        self.run_macro_button.clicked.connect(self._emit_run_macro_requested)
        self.stop_macro_button = QPushButton("Stop Macro", self)
        self.stop_macro_button.setObjectName("stopMacroButton")
        self.stop_macro_button.clicked.connect(self._emit_stop_macro_requested)
        self.clear_macro_button = QPushButton("Clear Macros", self)
        self.clear_macro_button.clicked.connect(self._emit_clear_macro_requested)
        macro_actions.addWidget(self.run_macro_button)
        macro_actions.addWidget(self.stop_macro_button)
        macro_actions.addWidget(self.clear_macro_button)
        self.macro_status = QLabel(self)
        self.macro_status.setWordWrap(True)
        self.macro_status.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        macro_layout.addWidget(self.macro_editor)
        macro_layout.addLayout(macro_actions)
        macro_layout.addWidget(self.macro_status)
        controls_layout.addWidget(macro_group)

        controls_layout.addStretch(1)
        content_layout.addWidget(controls_container, 1)
        content_layout.setAlignment(controls_container, Qt.AlignmentFlag.AlignTop)

        root_layout.addLayout(content_layout)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Minimum,
        )
        self.update_session(session)

    def update_session(self, session: SessionRecord) -> None:
        self.session = session
        self.title_label.setText(f"Controller #{session.controller_index}")
        self.state_label.setText(f"State: {session.state.title()}")
        self.adapter_label.setText(session.adapter_path)
        if session.reconnect_target is None:
            self.connection_label.setText("New Pairing")
        elif isinstance(session.reconnect_target, list):
            self.connection_label.setText("Reconnect to saved Switches")
        else:
            self.connection_label.setText(f"Reconnect to {session.reconnect_target}")
        self.preview.set_colors(session.body_color, session.button_color)
        self.preview.set_packet(self.preview_packet(session))
        connected = session.state == "connected"
        macro_running = bool(session.current_macro_id)
        self.run_macro_button.setEnabled(connected)
        self.stop_macro_button.setEnabled(macro_running)
        if session.errors:
            self.macro_status.setText(session.errors)
        elif session.current_macro_id:
            self.macro_status.setText("A macro is currently running.")
        else:
            self.macro_status.setText("Direct input overrides macros while active.")

    def preview_packet(self, session: SessionRecord) -> dict:
        """Direct button and stick input wins. Otherwise show the macro step."""
        macro_packet = session.macro_input_packet
        if macro_packet and packet_is_idle(session.last_input_packet):
            return macro_packet
        return session.last_input_packet

    def set_provider_choices(self, providers, assigned_provider_id):
        provider_map = {provider.provider_id: provider for provider in providers}
        self.input_combo.blockSignals(True)
        self.input_combo.clear()
        self.input_combo.addItem("No Input Provider", None)
        for provider in providers:
            label = provider.display_name
            if provider.profile_label:
                label = f"{label} [{provider.profile_label}]"
            self.input_combo.addItem(label, provider.provider_id)
        index = self.input_combo.findData(assigned_provider_id)
        self.input_combo.setCurrentIndex(max(index, 0))
        self.input_combo.blockSignals(False)

        if assigned_provider_id is None:
            self.provider_note.setText(
                "Assign a unique keyboard or gamepad provider."
            )
            self._set_motion_status("Motion Sensor: Default IMU", False)
        else:
            provider = provider_map.get(assigned_provider_id)
            if provider is not None:
                if provider.details:
                    self.provider_note.setText(provider.details)
                else:
                    self.provider_note.setText(
                        "This input provider is reserved for this controller."
                    )
                self._set_motion_status(
                    provider.motion_status,
                    provider.motion_available,
                )
            else:
                self.provider_note.setText(
                    "This input provider is reserved for this controller."
                )
                self._set_motion_status("Motion Sensor: Default IMU", False)
        self.keymap_group.setVisible(assigned_provider_id == KEYBOARD_PROVIDER_ID)

    def _build_keymap_group(self) -> QWidget:
        group = QWidget(self)
        group.setObjectName("keymapGroup")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.keymap_toggle = QToolButton(group)
        self.keymap_toggle.setText("Key Mapping")
        self.keymap_toggle.setCheckable(True)
        self.keymap_toggle.setChecked(False)
        self.keymap_toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.keymap_toggle.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.keymap_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.keymap_toggle.setAutoRaise(True)
        self.keymap_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.keymap_toggle.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        toggle_font = self.keymap_toggle.font()
        toggle_font.setBold(True)
        self.keymap_toggle.setFont(toggle_font)
        self.keymap_toggle.toggled.connect(self._set_keymap_expanded)

        self.keymap_content = QWidget(group)
        content_layout = QGridLayout(self.keymap_content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setHorizontalSpacing(12)
        content_layout.setVerticalSpacing(2)
        self.keymap_entries = []
        for column_index, rows in enumerate(KeyboardInputBackend.legend_columns()):
            key_column = column_index * 2
            input_column = key_column + 1
            key_header = QLabel("Key", self.keymap_content)
            input_header = QLabel("Input", self.keymap_content)
            key_header.setStyleSheet("font-weight: 600;")
            input_header.setStyleSheet("font-weight: 600;")
            content_layout.addWidget(key_header, 0, key_column)
            content_layout.addWidget(input_header, 0, input_column)
            for row_index, (key_text, input_text) in enumerate(rows, start=1):
                key_label = QLabel(key_text, self.keymap_content)
                input_label = QLabel(input_text, self.keymap_content)
                key_label.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse
                )
                input_label.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse
                )
                content_layout.addWidget(key_label, row_index, key_column)
                content_layout.addWidget(input_label, row_index, input_column)
                self.keymap_entries.append((key_label, input_label))
            content_layout.setColumnStretch(input_column, 1)
        self.keymap_content.setVisible(False)

        layout.addWidget(self.keymap_toggle)
        layout.addWidget(self.keymap_content)
        return group

    def _set_keymap_expanded(self, expanded: bool) -> None:
        self.keymap_toggle.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.keymap_content.setVisible(expanded)

    def _set_motion_status(self, status: str, active: bool) -> None:
        color = "#84c97c" if active else "#9aa5b1"
        self.motion_label.setStyleSheet(f"color: {color}; font-weight: 600;")
        self.motion_label.setText(status)

    def _emit_provider_changed(self) -> None:
        provider_id = self.input_combo.currentData()
        self.provider_changed.emit(self.session.controller_index, provider_id)

    def _emit_run_macro_requested(self) -> None:
        macro_text = self.macro_editor.toPlainText().strip()
        self.run_macro_requested.emit(self.session.controller_index, macro_text)

    def _emit_stop_macro_requested(self) -> None:
        self.stop_macro_requested.emit(self.session.controller_index)

    def _emit_clear_macro_requested(self) -> None:
        self.clear_macro_requested.emit(self.session.controller_index)

    def _emit_remove_requested(self) -> None:
        self.remove_requested.emit(self.session.controller_index)
