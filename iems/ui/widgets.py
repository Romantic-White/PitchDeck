"""IEMS 录音棚声学仪器级自绘可视化与硬件交互控件集合。

包含：
- PitchRollWidget: 带微缩钢琴键导轨、调内微光带、雾银伴奏轨与发光播放头余量的实时音高舞台
- ArcTunerWidget: 220° 精密弧形音准表盘（无冗余重复读数）
- WaveformScopeWidget: 雾银伴奏 + 高明度人声双轨实时声波示波器
- ChromaBarWidget: 12 半音和声光谱柱状图
- SegmentedLedMeter: 20 段硬件风格 LED 峰值电平表（含琥珀/红过载预警段与 Peak Hold）
- CompactPitchBar: 迷你悬浮条专用水平音准刻度条
- ChevronComboBox: 带矢量抗锯齿细折角下拉箭头的组合框
- ToggleSwitch: 硬件拨动式平滑开关（替代无勾色块复选框）
- CalibratedSlider: 带中心 100% 刻度锚线（Unity Detent）的精密推子
"""

from __future__ import annotations

import math
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QAbstractButton, QComboBox, QSlider, QWidget

from iems.dsp.analyzer import (
    ACAPPELLA_ON_CENTS,
    INSTRUMENT_ON_CENTS,
    ON_PITCH_CENTS,
    TRAIL_WINDOW_SECONDS,
)
from iems.dsp.pitch import midi_to_note_name
from iems.models import (
    AnalysisSnapshot,
    CompareSourceMode,
    KeyEstimate,
    NOTE_NAMES_SHARP,
    PitchVerdict,
    VocalState,
    WorkMode,
)
from iems.ui.theme import (
    COLOR_BORDER,
    COLOR_KEY_GOLD,
    COLOR_MUSIC,
    COLOR_OFF_PITCH,
    COLOR_ON_PITCH,
    COLOR_SLIGHT,
    COLOR_SPEAKING,
    COLOR_TEXT,
    COLOR_TEXT_DIM,
    COLOR_TEXT_MUTED,
    COLOR_WELL,
    verdict_color_hex,
)


BLACK_KEY_PCS = frozenset({1, 3, 6, 8, 10})


def _mono_font(size_pt: int, bold: bool = False) -> QFont:
    font = QFont("Cascadia Mono", size_pt)
    font.setStyleHint(QFont.StyleHint.Monospace)
    if bold:
        font.setWeight(QFont.Weight.Bold)
    return font


def short_verdict_label(snapshot: AnalysisSnapshot) -> str:
    """生成不含重复音分数值的简洁主评语（音分由精密数字位单独展示）。"""
    if snapshot.work_mode == WorkMode.INSTRUMENT:
        if snapshot.vocal_pitch is None:
            return "请弹奏单音或拨弦"
        v = snapshot.verdict
        if v == PitchVerdict.ON_PITCH:
            return "音准精准 ✓"
        if v == PitchVerdict.SLIGHT_SHARP:
            return "略高 · 微松 ↓"
        if v == PitchVerdict.SHARP:
            return "偏高 · 放松 ↓"
        if v == PitchVerdict.SLIGHT_FLAT:
            return "略低 · 微紧 ↑"
        if v == PitchVerdict.FLAT:
            return "偏低 · 拧紧 ↑"
        return "正在检测..."

    if snapshot.vocal_state == VocalState.SILENT:
        return "等待清唱开口" if snapshot.work_mode == WorkMode.A_CAPPELLA else "等待人声输入"
    if snapshot.vocal_state == VocalState.SPEAKING:
        return "正在说话 · 实时耳返中"
    verdict = snapshot.verdict
    if verdict == PitchVerdict.ON_PITCH:
        return "音准极佳"
    if verdict == PitchVerdict.SLIGHT_SHARP:
        return "略偏高 ↑"
    if verdict == PitchVerdict.SHARP:
        return "偏高 ↑↑"
    if verdict == PitchVerdict.SLIGHT_FLAT:
        return "略偏低 ↓"
    if verdict == PitchVerdict.FLAT:
        return "偏低 ↓↓"
    if verdict == PitchVerdict.OUT_OF_KEY:
        if snapshot.key_estimate is not None:
            return f"偏离 {snapshot.key_estimate.label_zh} 调外"
        return "偏离调外"
    return "等待歌声"


class ChevronComboBox(QComboBox):
    """自带矢量抗锯齿细折角下拉箭头（∨）的下拉框，避免不同 DPI 下 QSS 箭头变形。"""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx = self.width() - 14.0
        cy = self.height() / 2.0
        pen = QPen(QColor(COLOR_TEXT_DIM), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath(QPointF(cx - 4.0, cy - 2.0))
        path.lineTo(QPointF(cx, cy + 2.2))
        path.lineTo(QPointF(cx + 4.0, cy - 2.0))
        painter.drawPath(path)


class ToggleSwitch(QAbstractButton):
    """硬件拨动开关（开启柔和薄荷绿，关闭深灰），直观且符合声学控制台语义。"""

    def __init__(self, checked: bool = False, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(36, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        on = self.isChecked()
        track_bg = QColor("#163B2F") if on else QColor("#22252E")
        track_bd = QColor(COLOR_ON_PITCH) if on else QColor("#383C49")
        painter.setPen(QPen(track_bd, 1.0))
        painter.setBrush(track_bg)
        painter.drawRoundedRect(rect, rect.height() / 2.0, rect.height() / 2.0)

        knob_d = rect.height() - 5.0
        kx = rect.right() - knob_d - 2.5 if on else rect.left() + 2.5
        ky = rect.top() + 2.5
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#E6FFF5") if on else QColor("#8D94A5"))
        painter.drawEllipse(QRectF(kx, ky, knob_d, knob_d))


class CalibratedSlider(QSlider):
    """支持在指定刻度值（如 100% 原始增益）绘制中心锚线的精密推子。"""

    def __init__(self, detent_value: Optional[int] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._detent_value = detent_value
        self.setFixedHeight(18)

    def paintEvent(self, event) -> None:
        if self._detent_value is not None and self.maximum() > self.minimum():
            ratio = (self._detent_value - self.minimum()) / float(self.maximum() - self.minimum())
            # 与 handle 居中行程对齐（左右各留 7px 滑块半径）
            x = 7.0 + ratio * max(1.0, self.width() - 14.0)
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(QColor("#5C6475"), 1.2))
            painter.drawLine(QPointF(x, 1.5), QPointF(x, 6.0))
            painter.drawLine(QPointF(x, self.height() - 6.0), QPointF(x, self.height() - 1.5))
            painter.end()
        super().paintEvent(event)


class PitchRollWidget(QWidget):
    """主舞台实时音高卷轴：微缩钢琴键纵轴 + 雾银伴奏轨 + 高明度人声曲线 + 播放头余量。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(310)
        self._snapshot: Optional[AnalysisSnapshot] = None
        self._center_midi: float = 60.0
        self._span_semitones: float = 24.0
        self._out_of_zone_frames: int = 0

    def set_center_midi(self, midi: float) -> None:
        self._center_midi = max(28.0, min(92.0, float(midi)))
        self._out_of_zone_frames = 0
        self.update()

    def update_snapshot(self, snapshot: AnalysisSnapshot) -> None:
        self._snapshot = snapshot
        # 优先锁定人声/乐器主音高，无演唱时再参考音乐旋律
        target: Optional[float] = None
        if snapshot.vocal_pitch is not None and (
            snapshot.work_mode == WorkMode.INSTRUMENT or snapshot.vocal_state == VocalState.SINGING
        ):
            target = snapshot.vocal_pitch.midi
        elif snapshot.music_pitch is not None:
            target = snapshot.music_pitch.midi

        if target is not None:
            # 24 半音视野中，中央 16 半音为完全锁定死区（0 移动）；仅连续越界时缓慢平移
            safe_half = (self._span_semitones * 0.5) - 4.0
            offset = target - self._center_midi
            if abs(offset) <= safe_half:
                self._out_of_zone_frames = 0
            else:
                self._out_of_zone_frames += 1
                if self._out_of_zone_frames >= 5:
                    desired = target - math.copysign(safe_half * 0.55, offset)
                    alpha = 0.06 if snapshot.work_mode == WorkMode.INSTRUMENT else 0.03
                    step = alpha * (desired - self._center_midi)
                    max_step = 0.45 if snapshot.work_mode == WorkMode.INSTRUMENT else 0.25
                    step = max(-max_step, min(max_step, step))
                    self._center_midi = max(28.0, min(92.0, self._center_midi + step))
        else:
            self._out_of_zone_frames = 0
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor(COLOR_BORDER), 1.0))
        painter.setBrush(QColor(COLOR_WELL))
        painter.drawRoundedRect(outer, 14.0, 14.0)

        clip_path = QPainterPath()
        clip_path.addRoundedRect(outer.adjusted(1.0, 1.0, -1.0, -1.0), 13.0, 13.0)
        painter.setClipPath(clip_path)

        piano_w = 56.0
        header_h = 34.0
        playhead_pad = 18.0  # 右侧为实时发光播放头预留余量，避免贴边裁切
        plot = QRectF(
            outer.left() + piano_w,
            outer.top() + header_h,
            max(20.0, outer.width() - piano_w - playhead_pad),
            max(20.0, outer.height() - header_h - 10.0),
        )
        full_plot_right = outer.right() - 2.0

        # 顶部舞台细条
        painter.fillRect(QRectF(outer.left(), outer.top(), outer.width(), header_h), QColor("#131419"))
        painter.setPen(QPen(QColor("#22242D"), 1.0))
        painter.drawLine(QPointF(outer.left(), outer.top() + header_h), QPointF(outer.right(), outer.top() + header_h))

        min_midi = self._center_midi - self._span_semitones / 2.0
        max_midi = self._center_midi + self._span_semitones / 2.0
        row_h = plot.height() / self._span_semitones

        def midi_to_y(midi_val: float) -> float:
            ratio = (midi_val - min_midi) / (max_midi - min_midi)
            return plot.bottom() - ratio * plot.height()

        key_est = self._snapshot.key_estimate if self._snapshot else None
        scale_pcs = key_est.scale_pcs if key_est else frozenset()
        root_pc = key_est.root_pc if key_est else -1

        # 1. 竖向时间网格线 + 右侧播放头参考线
        painter.setPen(QPen(QColor("#181A22"), 1.0, Qt.PenStyle.DashLine))
        for sec in range(1, int(TRAIL_WINDOW_SECONDS)):
            gx = plot.left() + (sec / TRAIL_WINDOW_SECONDS) * plot.width()
            painter.drawLine(QPointF(gx, plot.top()), QPointF(gx, plot.bottom()))

        painter.setPen(QPen(QColor(255, 255, 255, 22), 1.0))
        painter.drawLine(QPointF(plot.right(), plot.top()), QPointF(plot.right(), plot.bottom()))

        # 2. 左侧钢琴键导轨 + 水平网格 + 调内微光带
        painter.fillRect(QRectF(outer.left(), plot.top(), piano_w, outer.bottom() - plot.top()), QColor("#15161C"))
        painter.setPen(QPen(QColor("#252833"), 1.0))
        painter.drawLine(QPointF(plot.left(), plot.top()), QPointF(plot.left(), outer.bottom()))

        first_note = int(math.floor(min_midi))
        last_note = int(math.ceil(max_midi))
        painter.setFont(_mono_font(8, bold=True))

        for note_midi in range(first_note, last_note + 1):
            y = midi_to_y(float(note_midi))
            band_top = y - row_h * 0.5
            if band_top + row_h < plot.top() or band_top > plot.bottom():
                continue
            pc = note_midi % 12
            is_black = pc in BLACK_KEY_PCS

            clamped_top = max(plot.top(), band_top)
            clamped_bot = min(plot.bottom(), band_top + row_h)
            if clamped_bot > clamped_top:
                row_rect = QRectF(plot.left(), clamped_top, full_plot_right - plot.left(), clamped_bot - clamped_top)
                if pc == root_pc:
                    painter.fillRect(row_rect, QColor(245, 183, 73, 18))
                elif pc in scale_pcs:
                    painter.fillRect(row_rect, QColor(124, 168, 214, 9))
                elif is_black:
                    painter.fillRect(row_rect, QColor(0, 0, 0, 28))

            if pc == root_pc:
                line_col = QColor(245, 183, 73, 80)
            elif pc == 0:
                line_col = QColor("#292D3A")
            else:
                line_col = QColor("#181A22")
            painter.setPen(QPen(line_col, 1.0))
            painter.drawLine(QPointF(plot.left(), y), QPointF(full_plot_right, y))

            key_top = max(plot.top(), band_top + 1.0)
            key_bot = min(plot.bottom(), band_top + row_h - 1.0)
            if key_bot > key_top + 2.0:
                kh = key_bot - key_top
                painter.setPen(Qt.PenStyle.NoPen)
                if is_black:
                    painter.setBrush(QColor("#0A0B0E"))
                    painter.drawRoundedRect(QRectF(outer.left() + 2.0, key_top, piano_w * 0.62, kh), 2.5, 2.5)
                else:
                    painter.setBrush(QColor("#22252F") if pc in scale_pcs else QColor("#1A1C24"))
                    painter.drawRoundedRect(QRectF(outer.left() + 2.0, key_top, piano_w - 5.0, kh), 2.5, 2.5)

                if pc == root_pc:
                    painter.setBrush(QColor(COLOR_KEY_GOLD))
                    painter.drawRoundedRect(QRectF(outer.left() + 2.0, key_top + 1.0, 3.0, kh - 2.0), 1.5, 1.5)

                if (pc == 0 or pc == root_pc) and kh >= 8.5:
                    lbl_col = QColor(COLOR_KEY_GOLD) if pc == root_pc else (
                        QColor(COLOR_TEXT_DIM) if pc == 0 else QColor(COLOR_TEXT_MUTED)
                    )
                    painter.setPen(lbl_col)
                    painter.drawText(
                        QRectF(outer.left() + 6.0, key_top, piano_w - 11.0, kh),
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                        midi_to_note_name(float(note_midi)),
                    )

        # 3. 顶部精简色标图例（视觉一眼区分：雾银伴奏轨 vs 绿/金/红人声）
        ly = outer.top() + 8.0
        mid_hdr = outer.top() + 17.0
        painter.setFont(QFont("Microsoft YaHei UI", 9, QFont.Weight.DemiBold))
        painter.setPen(QColor(COLOR_TEXT_DIM))
        painter.drawText(QRectF(outer.left() + 14.0, ly, 100.0, 18.0), Qt.AlignmentFlag.AlignVCenter, "音高追踪舞台")

        painter.setFont(QFont("Microsoft YaHei UI", 8))
        cursor_x = plot.left() + 58.0

        # 伴奏/原唱/标准音参考轨色标（随当前工作模式动态切换说明）
        ref_label = "伴奏参考"
        if self._snapshot is not None:
            if self._snapshot.work_mode == WorkMode.A_CAPPELLA:
                ref_label = "目标音高"
            elif self._snapshot.work_mode == WorkMode.INSTRUMENT:
                ref_label = "标准定音"
            elif self._snapshot.compare_mode == CompareSourceMode.VOCAL_ISOLATED:
                ref_label = "原唱参考(已剥离)"
            elif self._snapshot.compare_mode == CompareSourceMode.ACCOMPANIMENT_KEY:
                ref_label = "仅调性比对"
        painter.setPen(QPen(QColor(COLOR_MUSIC), 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(cursor_x, mid_hdr), QPointF(cursor_x + 12.0, mid_hdr))
        painter.setPen(QColor(COLOR_TEXT_MUTED))
        ref_w = 104.0 if len(ref_label) > 5 else 62.0
        painter.drawText(QRectF(cursor_x + 18.0, ly, ref_w, 18.0), Qt.AlignmentFlag.AlignVCenter, ref_label)
        cursor_x += ref_w + 20.0

        # 三段人声状态色标
        for dot_hex, label_txt, span_w in (
            (COLOR_ON_PITCH, "准", 32.0),
            (COLOR_SLIGHT, "微偏", 42.0),
            (COLOR_OFF_PITCH, "跑调", 42.0),
        ):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(dot_hex))
            painter.drawEllipse(QPointF(cursor_x, mid_hdr), 3.2, 3.2)
            painter.setPen(QColor(COLOR_TEXT_MUTED))
            painter.drawText(QRectF(cursor_x + 7.0, ly, span_w, 18.0), Qt.AlignmentFlag.AlignVCenter, label_txt)
            cursor_x += span_w + 6.0

        if key_est is not None:
            painter.setFont(_mono_font(9, bold=True))
            painter.setPen(QColor(COLOR_KEY_GOLD))
            painter.drawText(
                QRectF(plot.left(), ly, full_plot_right - plot.left() - 10.0, 18.0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                f"KEY · {key_est.label_zh}",
            )

        if not self._snapshot or not self._snapshot.trail:
            painter.setFont(QFont("Microsoft YaHei UI", 10))
            painter.setPen(QColor(COLOR_TEXT_MUTED))
            painter.drawText(plot, Qt.AlignmentFlag.AlignCenter, "点击「开始运行」启动追踪")
            return

        now = self._snapshot.timestamp
        trail = self._snapshot.trail

        def time_to_x(ts: float) -> float:
            age = max(0.0, now - ts)
            ratio = 1.0 - (age / TRAIL_WINDOW_SECONDS)
            return plot.left() + max(0.0, min(1.0, ratio)) * plot.width()

        # 裁切区域向右放宽至 full_plot_right，保证播放头发光圆点完整呈现不被裁切
        painter.setClipRect(QRectF(plot.left(), plot.top(), full_plot_right - plot.left(), plot.height()))

        # 4. 伴奏参考轨迹：退居后景的雾银冰蓝半透明宽轨 + 细腻核心线
        music_segments: list[list[QPointF]] = []
        cur_seg: list[QPointF] = []
        prev_ts = 0.0
        prev_y = 0.0
        for pt in trail:
            if pt.music_midi is None:
                if cur_seg:
                    music_segments.append(cur_seg)
                    cur_seg = []
                continue
            x = time_to_x(pt.timestamp)
            y = midi_to_y(pt.music_midi)
            if cur_seg and ((pt.timestamp - prev_ts) >= 0.30 or abs(y - prev_y) >= row_h * 7.5):
                music_segments.append(cur_seg)
                cur_seg = []
            cur_seg.append(QPointF(x, y))
            prev_ts, prev_y = pt.timestamp, y
        if cur_seg:
            music_segments.append(cur_seg)

        band_music = QPen(QColor(124, 168, 214, 44), 11.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        core_music = QPen(QColor(152, 190, 230, 175), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        for seg in music_segments:
            if len(seg) == 1:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(152, 190, 230, 175))
                painter.drawEllipse(seg[0], 2.5, 2.5)
                continue
            path = QPainterPath(seg[0])
            for p in seg[1:]:
                path.lineTo(p)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(band_music)
            painter.drawPath(path)
            painter.setPen(core_music)
            painter.drawPath(path)

        # 5. 我的歌声轨迹：独占高明度功能色，置于最前层
        prev_vocal: Optional[tuple[float, float, float]] = None
        last_vocal_head: Optional[tuple[float, float, QColor]] = None
        for pt in trail:
            if pt.vocal_midi is None:
                prev_vocal = None
                continue
            x = time_to_x(pt.timestamp)
            y = midi_to_y(pt.vocal_midi)
            col = QColor(verdict_color_hex(pt.verdict))
            if (
                prev_vocal is not None
                and (pt.timestamp - prev_vocal[2]) < 0.22
                and abs(y - prev_vocal[1]) < plot.height() * 0.35
            ):
                glow_col = QColor(col)
                glow_col.setAlpha(72)
                painter.setPen(QPen(glow_col, 7.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.drawLine(QPointF(prev_vocal[0], prev_vocal[1]), QPointF(x, y))
                painter.setPen(QPen(col, 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.drawLine(QPointF(prev_vocal[0], prev_vocal[1]), QPointF(x, y))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(col)
                painter.drawEllipse(QPointF(x, y), 2.5, 2.5)
            prev_vocal = (x, y, pt.timestamp)
            last_vocal_head = (x, y, col)

        if last_vocal_head is not None:
            hx, hy, hcol = last_vocal_head
            grad = QRadialGradient(QPointF(hx, hy), 13.0)
            c_in = QColor(hcol)
            c_in.setAlpha(155)
            c_out = QColor(hcol)
            c_out.setAlpha(0)
            grad.setColorAt(0.0, c_in)
            grad.setColorAt(1.0, c_out)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(grad)
            painter.drawEllipse(QPointF(hx, hy), 13.0, 13.0)
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawEllipse(QPointF(hx, hy), 3.6, 3.6)


class ArcTunerWidget(QWidget):
    """右侧精密 220° 弧形音准表盘（读数去冗余，只保留单一数字位 + 简洁状态结论）。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(250, 178)
        self._snapshot: Optional[AnalysisSnapshot] = None
        self._display_cents: float = 0.0

    def update_snapshot(self, snapshot: AnalysisSnapshot) -> None:
        self._snapshot = snapshot
        if snapshot.diff_cents is not None:
            clamped = max(-100.0, min(100.0, snapshot.diff_cents))
            self._display_cents += 0.30 * (clamped - self._display_cents)
        else:
            self._display_cents *= 0.84
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        snap = self._snapshot

        # 内凹微暗表盘背板，区分仪表视窗与控制面板
        well = QRectF(2.0, 2.0, w - 4.0, h - 4.0)
        painter.setPen(QPen(QColor("#22252F"), 1.0))
        painter.setBrush(QColor(COLOR_WELL))
        painter.drawRoundedRect(well, 11.0, 11.0)

        radius = min(w * 0.33, h * 0.38)
        cx = w / 2.0
        cy = h * 0.54
        arc_rect = QRectF(cx - radius, cy - radius, radius * 2.0, radius * 2.0)

        start_deg = 200.0
        span_deg = -220.0

        # 1. 背景轨道弧
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#222530"), 7.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(arc_rect, int(start_deg * 16), int(span_deg * 16))

        # 2. 中央精准区弧（按模式自适应量程：乐器模式 ±50c 满量程 / ±5c 绿区，清唱 ±20c，跟唱 ±35c）
        is_inst = snap is not None and snap.work_mode == WorkMode.INSTRUMENT
        full_scale = 50.0 if is_inst else 100.0
        good_cents = (
            INSTRUMENT_ON_CENTS
            if is_inst
            else (ACAPPELLA_ON_CENTS if (snap and snap.work_mode == WorkMode.A_CAPPELLA) else ON_PITCH_CENTS)
        )
        good_half_deg = max(8.0, (good_cents / full_scale) * 110.0)
        painter.setPen(QPen(QColor(52, 211, 153, 55), 7.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(arc_rect, int((90.0 + good_half_deg) * 16), int((-good_half_deg * 2.0) * 16))

        # 3. 外圈 21 条精密刻度
        for i in range(-10, 11):
            norm = i / 10.0
            deg = 90.0 - norm * 110.0
            rad = math.radians(deg)
            is_major = (i % 5 == 0)
            r_in = radius + 7.5
            r_out = radius + (14.0 if is_major else 11.0)
            tick_color = QColor(COLOR_ON_PITCH) if i == 0 else (
                QColor("#5B6375") if is_major else QColor("#303442")
            )
            painter.setPen(QPen(tick_color, 1.8 if is_major else 1.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(
                QPointF(cx + math.cos(rad) * r_in, cy - math.sin(rad) * r_in),
                QPointF(cx + math.cos(rad) * r_out, cy - math.sin(rad) * r_out),
            )

        painter.setFont(_mono_font(9, bold=True))
        painter.setPen(QColor(COLOR_TEXT_MUTED))
        end_y = cy + radius * 0.16
        painter.drawText(QRectF(cx - radius - 26, end_y, 18, 16), Qt.AlignmentFlag.AlignCenter, "-")
        painter.drawText(QRectF(cx + radius + 8, end_y, 18, 16), Qt.AlignmentFlag.AlignCenter, "+")

        # 4. 激活偏差弧段 + 指针圆点
        has_diff = snap is not None and snap.diff_cents is not None and snap.vocal_state == VocalState.SINGING
        active_color = QColor(verdict_color_hex(snap.verdict)) if (snap and has_diff) else QColor(COLOR_TEXT_MUTED)
        if has_diff:
            norm_val = max(-1.0, min(1.0, self._display_cents / full_scale))
            sweep = -norm_val * 110.0
            painter.setPen(QPen(active_color, 7.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(arc_rect, int(90.0 * 16), int(sweep * 16))

            knob_rad = math.radians(90.0 + sweep)
            kx = cx + math.cos(knob_rad) * radius
            ky = cy - math.sin(knob_rad) * radius
            glow = QColor(active_color)
            glow.setAlpha(90)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(kx, ky), 10.0, 10.0)
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawEllipse(QPointF(kx, ky), 4.2, 4.2)

        # 5. 中心大字音名 + 频率 + 参考对比
        if snap and snap.vocal_pitch and snap.vocal_state == VocalState.SINGING:
            main_note = snap.vocal_pitch.note_name
            note_color = active_color
            sub_hz = f"{snap.vocal_pitch.frequency_hz:.1f} Hz"
        elif snap and snap.vocal_state == VocalState.SPEAKING:
            main_note = "TALK"
            note_color = QColor(COLOR_SPEAKING)
            sub_hz = "语音通道活跃"
        else:
            main_note = "--"
            note_color = QColor(COLOR_TEXT_MUTED)
            sub_hz = "等待乐器声" if is_inst else "等待人声"

        painter.setFont(_mono_font(24, bold=True))
        painter.setPen(note_color)
        painter.drawText(QRectF(cx - 80, cy - 32, 160, 38), Qt.AlignmentFlag.AlignCenter, main_note)

        painter.setFont(_mono_font(9))
        painter.setPen(QColor(COLOR_TEXT_DIM))
        painter.drawText(QRectF(cx - 80, cy + 5, 160, 18), Qt.AlignmentFlag.AlignCenter, sub_hz)

        ref_note = (snap.target_note_label if (snap and snap.target_note_label) else "--")
        ref_prefix = "目标" if (snap and snap.work_mode != WorkMode.FOLLOW_MUSIC) else "参考"
        cents_str = f"{snap.diff_cents:+.0f}c" if (snap and snap.diff_cents is not None and has_diff) else "--"
        painter.setFont(_mono_font(9, bold=True))
        painter.setPen(QColor(COLOR_MUSIC))
        painter.drawText(QRectF(cx - 98, cy + 26, 102, 20), Qt.AlignmentFlag.AlignCenter, f"{ref_prefix} {ref_note}")
        painter.setPen(note_color if has_diff else QColor(COLOR_TEXT_MUTED))
        painter.drawText(QRectF(cx + 2, cy + 26, 92, 20), Qt.AlignmentFlag.AlignCenter, f"偏差 {cents_str}")

        # 底部精炼主评语（不重复复述音分数值）
        fb_text = short_verdict_label(snap) if snap else "待机"
        painter.setFont(QFont("Microsoft YaHei UI", 10, QFont.Weight.DemiBold))
        fb_col = (
            QColor(COLOR_SPEAKING)
            if (snap and snap.vocal_state == VocalState.SPEAKING)
            else (active_color if has_diff else QColor(COLOR_TEXT_MUTED))
        )
        painter.setPen(fb_col)
        painter.drawText(QRectF(10.0, h - 24.0, w - 20.0, 20.0), Qt.AlignmentFlag.AlignCenter, fb_text)


class WaveformScopeWidget(QWidget):
    """实时双轨声波示波器：雾银冰蓝伴奏底波 + 高明度薄荷绿/紫人声主波。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(104)
        self._music_wave: tuple[float, ...] = ()
        self._mic_wave: tuple[float, ...] = ()
        self._vocal_state: VocalState = VocalState.SILENT

    def update_snapshot(self, snapshot: AnalysisSnapshot) -> None:
        self._music_wave = snapshot.music_wave
        self._mic_wave = snapshot.mic_wave
        self._vocal_state = snapshot.vocal_state
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor("#22252F"), 1.0))
        painter.setBrush(QColor(COLOR_WELL))
        painter.drawRoundedRect(rect, 10.0, 10.0)

        inner = rect.adjusted(10.0, 10.0, -10.0, -10.0)
        mid_y = inner.center().y()

        painter.setPen(QPen(QColor("#1F222C"), 1.0, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(inner.left(), mid_y), QPointF(inner.right(), mid_y))

        def build_path(samples: tuple[float, ...], amp_scale: float) -> QPainterPath:
            path = QPainterPath()
            step_x = inner.width() / (len(samples) - 1)
            half_h = inner.height() * 0.44 * amp_scale
            for i, val in enumerate(samples):
                x = inner.left() + i * step_x
                y = mid_y - max(-1.0, min(1.0, val * 1.8)) * half_h
                if i == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
            return path

        # 伴奏参考波：柔和雾银冰蓝半透明带，居于底层
        if len(self._music_wave) >= 2:
            m_path = build_path(self._music_wave, 0.90)
            fill_path = QPainterPath(m_path)
            fill_path.lineTo(inner.right(), mid_y)
            fill_path.lineTo(inner.left(), mid_y)
            fill_path.closeSubpath()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(124, 168, 214, 24))
            painter.drawPath(fill_path)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(124, 168, 214, 170), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawPath(m_path)

        # 麦克风人声波：高明度薄荷绿/说话紫，居于前景（波形区保持纯净无内嵌文字）
        mic_color = QColor(COLOR_SPEAKING if self._vocal_state == VocalState.SPEAKING else COLOR_ON_PITCH)
        if len(self._mic_wave) >= 2:
            v_path = build_path(self._mic_wave, 1.0)
            glow = QColor(mic_color)
            glow.setAlpha(60)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(glow, 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawPath(v_path)
            painter.setPen(QPen(mic_color, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawPath(v_path)


class ChromaBarWidget(QWidget):
    """12 半音和声光谱柱状图：主音琥珀金、调内雾银冰蓝、调外暗灰。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(88)
        self._key_estimate: Optional[KeyEstimate] = None

    def update_key(self, key_estimate: Optional[KeyEstimate]) -> None:
        self._key_estimate = key_estimate
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(self.rect())
        chroma = self._key_estimate.chroma if self._key_estimate else (0.0,) * 12
        scale_pcs = self._key_estimate.scale_pcs if self._key_estimate else frozenset()
        root_pc = self._key_estimate.root_pc if self._key_estimate else -1

        count = 12
        gap = 5.0
        bar_w = max(8.0, (rect.width() - gap * (count + 1)) / count)
        label_h = 18.0
        max_bar_h = max(14.0, rect.height() - label_h - 8.0)

        painter.setFont(_mono_font(8, bold=True))
        for idx in range(count):
            x = gap + idx * (bar_w + gap)
            val = max(0.0, min(1.0, chroma[idx]))
            bh = max(3.5, val * max_bar_h)
            y = rect.height() - label_h - bh

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#111318"))
            painter.drawRoundedRect(QRectF(x, 4.0, bar_w, max_bar_h), 3.0, 3.0)

            if idx == root_pc:
                bar_col = QColor(COLOR_KEY_GOLD)
            elif idx in scale_pcs:
                bar_col = QColor(COLOR_MUSIC)
            else:
                bar_col = QColor("#353946")

            body_col = QColor(bar_col)
            body_col.setAlpha(210)
            painter.setBrush(body_col)
            painter.drawRoundedRect(QRectF(x, y, bar_w, bh), 2.5, 2.5)

            if val > 0.08:
                painter.setBrush(bar_col.lighter(122))
                painter.drawRoundedRect(QRectF(x, y, bar_w, 2.5), 1.0, 1.0)

            text_col = QColor(COLOR_KEY_GOLD) if idx == root_pc else (
                QColor(COLOR_TEXT_DIM) if idx in scale_pcs else QColor(COLOR_TEXT_MUTED)
            )
            painter.setPen(text_col)
            painter.drawText(
                QRectF(x - 2.0, rect.height() - label_h, bar_w + 4.0, label_h),
                Qt.AlignmentFlag.AlignCenter,
                NOTE_NAMES_SHARP[idx],
            )


class SegmentedLedMeter(QWidget):
    """20 段硬件监听台 LED 峰值电平表：正常段 + 琥珀预警段 + 珊瑚红过载段 + Peak Hold。"""

    def __init__(self, base_color: str = COLOR_ON_PITCH, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._level = 0.0
        self._peak = 0.0
        self._base_color = base_color
        self._segments = 20
        self.setFixedHeight(12)

    def set_level(self, level: float) -> None:
        clamped = max(0.0, min(1.0, level))
        self._level = clamped
        if clamped >= self._peak:
            self._peak = clamped
        else:
            self._peak = max(clamped, self._peak - 0.025)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        gap = 2.5
        seg_w = max(2.0, (w - gap * (self._segments - 1)) / self._segments)
        lit_count = int(round(self._level * self._segments))
        peak_idx = int(round(self._peak * self._segments)) - 1

        painter.setPen(Qt.PenStyle.NoPen)
        for i in range(self._segments):
            x = i * (seg_w + gap)
            ratio = (i + 1) / self._segments
            if ratio <= 0.68:
                lit_col = QColor(self._base_color)
                dim_col = QColor("#1E222B")
            elif ratio <= 0.88:
                lit_col = QColor(COLOR_SLIGHT)
                dim_col = QColor("#24221C")
            else:
                lit_col = QColor(COLOR_OFF_PITCH)
                dim_col = QColor("#281D20")

            is_lit = i < lit_count
            is_peak = (i == peak_idx) and (self._peak > 0.05)
            painter.setBrush(lit_col if (is_lit or is_peak) else dim_col)
            painter.drawRoundedRect(QRectF(x, 1.0, seg_w, h - 2.0), 2.0, 2.0)


class CompactPitchBar(QWidget):
    """迷你悬浮条专用的精密水平音准偏移刻度条。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._diff_cents: Optional[float] = None
        self._display_cents: float = 0.0
        self._verdict: PitchVerdict = PitchVerdict.IDLE
        self.setFixedHeight(18)

    def update_value(self, diff_cents: Optional[float], verdict: PitchVerdict) -> None:
        self._diff_cents = diff_cents
        self._verdict = verdict
        if diff_cents is not None:
            clamped = max(-100.0, min(100.0, diff_cents))
            self._display_cents += 0.35 * (clamped - self._display_cents)
        else:
            self._display_cents *= 0.80
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        bar_h = 8.0
        bar_y = (h - bar_h) / 2.0
        margin_x = 18.0
        bar_w = max(20.0, w - margin_x * 2.0)
        bar_rect = QRectF(margin_x, bar_y, bar_w, bar_h)

        # 左右两端淡极性微标 (- / +)
        painter.setFont(_mono_font(9, bold=True))
        painter.setPen(QColor(COLOR_TEXT_MUTED))
        painter.drawText(QRectF(0.0, 0.0, margin_x - 3.0, h), Qt.AlignmentFlag.AlignCenter, "-")
        painter.drawText(QRectF(w - margin_x + 3.0, 0.0, margin_x - 3.0, h), Qt.AlignmentFlag.AlignCenter, "+")

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#1E212A"))
        painter.drawRoundedRect(bar_rect, 4.0, 4.0)

        cx = bar_rect.center().x()
        good_half = (ON_PITCH_CENTS / 100.0) * (bar_w / 2.0)
        painter.setBrush(QColor(52, 211, 153, 55))
        painter.drawRoundedRect(QRectF(cx - good_half, bar_y, good_half * 2.0, bar_h), 3.0, 3.0)

        painter.setPen(QPen(QColor("#5C6475"), 1.4))
        painter.drawLine(QPointF(cx, bar_y - 3.0), QPointF(cx, bar_y + bar_h + 3.0))

        if self._diff_cents is not None:
            norm = max(-1.0, min(1.0, self._display_cents / 100.0))
            kx = cx + norm * (bar_w / 2.0 - 4.0)
            col = QColor(verdict_color_hex(self._verdict))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(col)
            painter.drawEllipse(QPointF(kx, bar_y + bar_h / 2.0), 5.5, 5.5)
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawEllipse(QPointF(kx, bar_y + bar_h / 2.0), 2.0, 2.0)
