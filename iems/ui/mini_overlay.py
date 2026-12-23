"""极简置顶悬浮条（Mini Overlay）：同心药丸胶囊仪器风，定宽零截断读数。"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QCloseEvent, QColor, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from iems.models import AnalysisSnapshot, PitchVerdict, VocalState
from iems.ui.theme import (
    COLOR_BORDER,
    COLOR_KEY_GOLD,
    COLOR_MUSIC,
    COLOR_ON_PITCH,
    COLOR_SPEAKING,
    COLOR_TEXT,
    COLOR_TEXT_DIM,
    COLOR_TEXT_MUTED,
    MONO_FONT,
    verdict_color_hex,
)
from iems.ui.widgets import CompactPitchBar


def _compact_singing_readout(snapshot: AnalysisSnapshot) -> str:
    """将音准结果压缩为永不截断的定宽短读数，如 '准 +14c' / '高 +52c' / '调外 -120c'。"""
    cents = f"{snapshot.diff_cents:+.0f}c" if snapshot.diff_cents is not None else ""
    v = snapshot.verdict
    if v == PitchVerdict.ON_PITCH:
        return f"准 {cents}".strip()
    if v in (PitchVerdict.SLIGHT_SHARP, PitchVerdict.SHARP):
        return f"高 {cents}".strip()
    if v in (PitchVerdict.SLIGHT_FLAT, PitchVerdict.FLAT):
        return f"低 {cents}".strip()
    if v == PitchVerdict.OUT_OF_KEY:
        return f"调外 {cents}".strip()
    return "演唱中"


class MiniOverlayWindow(QWidget):
    """无边框半透明置顶同心药丸胶囊条（外圆角 26px，内边距 12px，按钮圆角 14px）。"""

    restore_requested = Signal()
    monitor_toggled = Signal(bool)

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(656, 52)
        self._drag_offset: Optional[QPoint] = None
        self._monitor_on = True

        layout = QHBoxLayout(self)
        # 对称内边距，严格保证末端按钮与外层药丸胶囊同心圆角 (26 - 12 = 14px)
        layout.setContentsMargins(18, 12, 12, 12)
        layout.setSpacing(10)

        self._key_lbl = QLabel("--")
        self._key_lbl.setFixedWidth(58)
        self._key_lbl.setStyleSheet(
            f"font-family: {MONO_FONT}; color: {COLOR_KEY_GOLD}; font-weight: 700; "
            "font-size: 13px; background: transparent;"
        )
        layout.addWidget(self._key_lbl)

        sep = QFrame()
        sep.setFixedSize(1, 18)
        sep.setStyleSheet("background-color: #2D313C;")
        layout.addWidget(sep)

        self._vocal_note_lbl = QLabel("我 --")
        self._vocal_note_lbl.setFixedWidth(48)
        self._vocal_note_lbl.setStyleSheet(
            f"font-family: {MONO_FONT}; color: {COLOR_TEXT}; font-weight: 700; "
            "font-size: 12px; background: transparent;"
        )
        layout.addWidget(self._vocal_note_lbl)

        self._music_note_lbl = QLabel("曲 --")
        self._music_note_lbl.setFixedWidth(48)
        self._music_note_lbl.setStyleSheet(
            f"font-family: {MONO_FONT}; color: {COLOR_MUSIC}; font-weight: 600; "
            "font-size: 12px; background: transparent;"
        )
        layout.addWidget(self._music_note_lbl)

        self._pitch_bar = CompactPitchBar(self)
        self._pitch_bar.setFixedWidth(164)
        layout.addWidget(self._pitch_bar)

        self._status_lbl = QLabel("待机")
        self._status_lbl.setFixedWidth(98)
        self._status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._status_lbl.setStyleSheet(
            f"font-family: {MONO_FONT}; color: {COLOR_TEXT_MUTED}; font-weight: 700; "
            "font-size: 12px; background: transparent;"
        )
        layout.addWidget(self._status_lbl)

        layout.addStretch(1)

        self._monitor_btn = QPushButton("耳返开")
        self._monitor_btn.setFixedSize(66, 28)
        self._monitor_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._monitor_btn.clicked.connect(self._on_toggle_monitor)
        layout.addWidget(self._monitor_btn)

        self._restore_btn = QPushButton("展开")
        self._restore_btn.setFixedSize(56, 28)
        self._restore_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._restore_btn.setStyleSheet(
            f"background-color: #20222A; border: 1px solid {COLOR_BORDER}; "
            f"border-radius: 14px; color: {COLOR_TEXT_DIM}; font-weight: 600; font-size: 11px;"
        )
        self._restore_btn.clicked.connect(self.restore_requested.emit)
        layout.addWidget(self._restore_btn)

        self._sync_monitor_button()

    def set_monitor_state(self, enabled: bool) -> None:
        self._monitor_on = enabled
        self._sync_monitor_button()

    def _on_toggle_monitor(self) -> None:
        self._monitor_on = not self._monitor_on
        self._sync_monitor_button()
        self.monitor_toggled.emit(self._monitor_on)

    def _sync_monitor_button(self) -> None:
        if self._monitor_on:
            self._monitor_btn.setText("耳返开")
            self._monitor_btn.setStyleSheet(
                f"background-color: #132B23; border: 1px solid {COLOR_ON_PITCH}; "
                "border-radius: 14px; color: #A7F3D0; font-weight: 700; font-size: 11px;"
            )
        else:
            self._monitor_btn.setText("耳返关")
            self._monitor_btn.setStyleSheet(
                f"background-color: #20222A; border: 1px solid {COLOR_BORDER}; "
                f"border-radius: 14px; color: {COLOR_TEXT_MUTED}; font-weight: 600; font-size: 11px;"
            )

    def update_snapshot(self, snapshot: AnalysisSnapshot) -> None:
        self._key_lbl.setText(snapshot.key_estimate.label_zh if snapshot.key_estimate else "听辨...")
        my_note = snapshot.vocal_pitch.note_name if snapshot.vocal_pitch else "--"
        cur_note = snapshot.music_pitch.note_name if snapshot.music_pitch else "--"
        self._vocal_note_lbl.setText(f"我 {my_note}")
        self._music_note_lbl.setText(f"曲 {cur_note}")
        self._pitch_bar.update_value(snapshot.diff_cents, snapshot.verdict)

        if snapshot.vocal_state == VocalState.SPEAKING:
            self._status_lbl.setText("● 说话中")
            self._status_lbl.setStyleSheet(
                f"font-family: {MONO_FONT}; color: {COLOR_SPEAKING}; font-weight: 700; "
                "font-size: 12px; background: transparent;"
            )
        elif snapshot.vocal_state == VocalState.SINGING:
            col = verdict_color_hex(snapshot.verdict)
            self._status_lbl.setText(_compact_singing_readout(snapshot))
            self._status_lbl.setStyleSheet(
                f"font-family: {MONO_FONT}; color: {col}; font-weight: 700; "
                "font-size: 12px; background: transparent;"
            )
        else:
            col = COLOR_MUSIC if snapshot.music_level > 0.08 else COLOR_TEXT_MUTED
            text = "监听中" if snapshot.music_level > 0.08 else "待机"
            self._status_lbl.setText(text)
            self._status_lbl.setStyleSheet(
                f"font-family: {MONO_FONT}; color: {col}; font-weight: 600; "
                "font-size: 12px; background: transparent;"
            )

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.setPen(QPen(QColor("#383C4A"), 1.2))
        painter.setBrush(QColor(17, 17, 20, 242))
        painter.drawRoundedRect(rect, 25, 25)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        self.restore_requested.emit()
        event.accept()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.isVisible():
            event.ignore()
            self.restore_requested.emit()
            return
        event.accept()
