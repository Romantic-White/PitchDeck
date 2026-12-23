"""IEMS 录音棚参考监听台主窗口。

支持三大专业声学工作模式：
1. 跟唱比对（多音乐软件自动追踪 + 原曲 / 剥离原唱 / 伴奏调性比对）
2. 清唱练音（参考 Tunable / Vocal Pitch Monitor：调性锁定 + 漂移检测 + 起调参考音）
3. 乐器调音（参考 Peterson / GuitarTuna：38~2200Hz 宽频 ±5c 校音 + 琴弦引导与听音定弦）

并采用防挤压自适应布局：顶栏克制、主舞台自带场景上下文栏、右侧双总线通道条支持安全滚动容错。
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from iems.audio.process_finder import AudioAppInfo, discover_audio_apps, pick_best_auto_app
from iems.audio.stage_engine import StageAudioEngine, list_wasapi_endpoints
from iems.audio.wasapi_loopback import WasapiLoopbackCapturer
from iems.dsp.analyzer import RealtimeAnalyzer
from iems.dsp.pitch import midi_to_freq
from iems.models import (
    AnalysisSnapshot,
    AudioSourceMode,
    CompareSourceMode,
    INSTRUMENT_PRESETS,
    InstrumentPreset,
    NOTE_NAMES_SHARP,
    VocalState,
    WasapiEndpointInfo,
    WorkMode,
)
from iems.ui.mini_overlay import MiniOverlayWindow
from iems.ui.theme import (
    COLOR_ACCENT,
    COLOR_BORDER,
    COLOR_KEY_GOLD,
    COLOR_MUSIC,
    COLOR_OFF_PITCH,
    COLOR_ON_PITCH,
    COLOR_SLIGHT,
    COLOR_SPEAKING,
    COLOR_SURFACE_ALT,
    COLOR_TEXT_DIM,
    COLOR_TEXT_MUTED,
    MONO_FONT,
)
from iems.ui.widgets import (
    ArcTunerWidget,
    CalibratedSlider,
    ChevronComboBox,
    ChromaBarWidget,
    PitchRollWidget,
    SegmentedLedMeter,
    ToggleSwitch,
    WaveformScopeWidget,
)


A4_OPTIONS: tuple[tuple[str, float], ...] = (
    ("A4 = 440 Hz (国际标准)", 440.0),
    ("A4 = 442 Hz (管弦/钢琴)", 442.0),
    ("A4 = 432 Hz (柔和定音)", 432.0),
)


def _default_settings_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "iems_settings.json"
    return Path(__file__).resolve().parents[2] / "iems_settings.json"


class MainWindow(QMainWindow):
    """录音棚参考监听台主窗口。"""

    _async_error = Signal(str)
    _SETTINGS_PATH = _default_settings_path()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("PitchDeck · 音准台")
        self.resize(1240, 868)
        self.setMinimumSize(980, 720)

        self._analyzer = RealtimeAnalyzer()
        self._stage_engine = StageAudioEngine(
            on_mic_raw=self._analyzer.push_mic,
            on_error=self._emit_async_error,
        )
        self._loopback = WasapiLoopbackCapturer(
            on_audio=self._on_music_stereo_audio,
            on_error=self._emit_async_error,
        )

        self._running = False
        self._capture_endpoints: list[WasapiEndpointInfo] = []
        self._render_endpoints: list[WasapiEndpointInfo] = []
        self._audio_apps: list[AudioAppInfo] = []
        self._active_target_app: Optional[AudioAppInfo] = None
        self._active_capture_pid: Optional[int] = None
        self._string_buttons: list[QPushButton] = []
        self._last_highlighted_string: Optional[int] = None

        self._mini_overlay = MiniOverlayWindow()
        self._mini_overlay.restore_requested.connect(self._exit_mini_mode)
        self._mini_overlay.monitor_toggled.connect(self._set_iem_enabled)

        self._async_error.connect(self._show_error_banner)

        self._build_ui()
        self._on_gate_changed(self._gate_slider.value())
        self._loading_settings = True
        self._reload_devices()
        self._load_settings()
        self._loading_settings = False
        self._refresh_audio_apps()

        # 30Hz 驱动实时 DSP 分析与自绘仪表刷新
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(33)
        self._ui_timer.timeout.connect(self._on_tick)
        self._ui_timer.start()

        # 每 2.5 秒巡检音乐软件与活跃音频会话
        self._proc_timer = QTimer(self)
        self._proc_timer.setInterval(2500)
        self._proc_timer.timeout.connect(self._refresh_audio_apps)
        self._proc_timer.start()

    def _on_music_stereo_audio(self, stereo_lr, sample_rate: int) -> None:
        self._analyzer.push_music(stereo_lr, sample_rate)
        # 2 -> B + A 自动防叠音分发（仅送往非系统默认输出总线）
        self._stage_engine.push_music_stereo(stereo_lr, sample_rate)

    def _emit_async_error(self, message: str) -> None:
        self._async_error.emit(message)

    def _build_ui(self) -> None:
        root = QWidget(self)
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # --- 1. 顶部精简一体化控条（留白充裕，980px 也绝不拥挤） ---
        header = QFrame()
        header.setObjectName("HeaderBar")
        header.setFixedHeight(54)
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(16, 0, 16, 0)
        h_layout.setSpacing(10)

        self._rec_dot = QLabel("●")
        self._rec_dot.setStyleSheet(f"color: {COLOR_TEXT_MUTED}; font-size: 12px; background: transparent;")
        h_layout.addWidget(self._rec_dot)

        brand = QLabel("PitchDeck")
        brand.setObjectName("BrandWordmark")
        h_layout.addWidget(brand)

        h_layout.addSpacing(4)

        # 三大场景工作模式切换（跟唱比对 / 清唱练音 / 乐器调音）
        self._work_mode_group = QButtonGroup(self)
        self._work_mode_group.setExclusive(True)
        for text, wmode in (
            ("跟唱比对", WorkMode.FOLLOW_MUSIC),
            ("清唱练音", WorkMode.A_CAPPELLA),
            ("乐器调音", WorkMode.INSTRUMENT),
        ):
            btn = QPushButton(text)
            btn.setObjectName("SegBtn")
            btn.setCheckable(True)
            btn.setFixedHeight(28)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setProperty("work_mode", wmode)
            if wmode == WorkMode.FOLLOW_MUSIC:
                btn.setChecked(True)
            btn.clicked.connect(lambda _c, m=wmode: self._set_work_mode(m))
            self._work_mode_group.addButton(btn)
            h_layout.addWidget(btn)

        h_layout.addSpacing(6)

        self._app_pill = QLabel("检测音乐软件...")
        self._app_pill.setObjectName("PillBadge")
        self._app_pill.setFixedHeight(26)
        self._app_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_layout.addWidget(self._app_pill)

        self._latency_pill = QLabel("⚡ 待机")
        self._latency_pill.setObjectName("PillBadge")
        self._latency_pill.setFixedHeight(26)
        self._latency_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._latency_pill.setStyleSheet(
            f"font-family: {MONO_FONT}; padding: 0px 9px; border-radius: 13px; font-size: 11px; "
            f"font-weight: 600; background-color: {COLOR_SURFACE_ALT}; border: 1px solid {COLOR_BORDER}; "
            f"color: {COLOR_TEXT_MUTED};"
        )
        h_layout.addWidget(self._latency_pill)

        h_layout.addStretch(1)

        self._route_btn = QPushButton("音频路由 ▾")
        self._route_btn.setObjectName("GhostBtn")
        self._route_btn.setFixedHeight(28)
        self._route_btn.setCheckable(True)
        self._route_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._route_btn.toggled.connect(self._toggle_route_drawer)
        h_layout.addWidget(self._route_btn)

        self._mini_btn = QPushButton("悬浮条")
        self._mini_btn.setObjectName("GhostBtn")
        self._mini_btn.setFixedHeight(28)
        self._mini_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mini_btn.clicked.connect(self._enter_mini_mode)
        h_layout.addWidget(self._mini_btn)

        self._start_btn = QPushButton("● 开始运行")
        self._start_btn.setObjectName("RecordStartBtn")
        self._start_btn.setFixedSize(108, 30)
        self._start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._start_btn.clicked.connect(self._toggle_running)
        h_layout.addWidget(self._start_btn)

        outer.addWidget(header)

        # --- 2. 可折叠双总线音频路由抽屉 ---
        self._route_drawer = QFrame()
        self._route_drawer.setObjectName("DrawerBar")
        self._route_drawer.setVisible(False)
        drawer_v = QVBoxLayout(self._route_drawer)
        drawer_v.setContentsMargins(16, 10, 16, 10)
        drawer_v.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(6)
        src_lbl = QLabel("音乐源")
        src_lbl.setObjectName("Eyebrow")
        src_lbl.setFixedWidth(54)
        row1.addWidget(src_lbl)

        self._source_combo = ChevronComboBox()
        self._source_combo.addItem("自动追踪音乐软件", (AudioSourceMode.AUTO_PLAYER, None))
        self._source_combo.addItem("系统全局音频", (AudioSourceMode.SYSTEM, None))
        self._source_combo.setMinimumWidth(220)
        self._source_combo.currentIndexChanged.connect(self._on_source_changed)
        row1.addWidget(self._source_combo, 1)

        row1.addSpacing(14)

        mic_lbl = QLabel("麦克风")
        mic_lbl.setObjectName("Eyebrow")
        mic_lbl.setFixedWidth(54)
        row1.addWidget(mic_lbl)

        self._mic_combo = ChevronComboBox()
        self._mic_combo.setMinimumWidth(220)
        self._mic_combo.currentIndexChanged.connect(self._on_device_changed)
        row1.addWidget(self._mic_combo, 1)

        row1.addSpacing(10)
        refresh_btn = QPushButton("刷新列表")
        refresh_btn.setFixedHeight(28)
        refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        refresh_btn.clicked.connect(self._on_refresh_all)
        row1.addWidget(refresh_btn)
        drawer_v.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(6)
        iem_lbl = QLabel("耳机 IEM")
        iem_lbl.setObjectName("Eyebrow")
        iem_lbl.setFixedWidth(54)
        row2.addWidget(iem_lbl)

        self._iem_combo = ChevronComboBox()
        self._iem_combo.setMinimumWidth(220)
        self._iem_combo.currentIndexChanged.connect(self._on_device_changed)
        row2.addWidget(self._iem_combo, 1)

        row2.addSpacing(14)

        foh_lbl = QLabel("音响 FOH")
        foh_lbl.setObjectName("Eyebrow")
        foh_lbl.setFixedWidth(54)
        row2.addWidget(foh_lbl)

        self._foh_combo = ChevronComboBox()
        self._foh_combo.setMinimumWidth(220)
        self._foh_combo.currentIndexChanged.connect(self._on_device_changed)
        row2.addWidget(self._foh_combo, 1)

        row2.addSpacing(10)
        stage_preset_btn = QPushButton("舞台双路预设")
        stage_preset_btn.setObjectName("GhostBtn")
        stage_preset_btn.setFixedHeight(28)
        stage_preset_btn.setToolTip("耳机：耳返+直出音乐；音响：混响人声")
        stage_preset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        stage_preset_btn.clicked.connect(self._apply_stage_preset)
        row2.addWidget(stage_preset_btn)
        drawer_v.addLayout(row2)

        self._bt_hint_lbl = QLabel("")
        self._bt_hint_lbl.setStyleSheet(f"color: {COLOR_SLIGHT}; font-size: 11px; background: transparent;")
        self._bt_hint_lbl.setVisible(False)
        drawer_v.addWidget(self._bt_hint_lbl)

        outer.addWidget(self._route_drawer)

        # --- 3. 主体非对称工作区：左主舞台 + 右侧通道条 ---
        body = QWidget()
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(16, 12, 16, 8)
        body_layout.setSpacing(14)

        left_col = QVBoxLayout()
        left_col.setSpacing(10)

        # 场景专属上下文工具条（随 跟唱 / 清唱 / 乐器 自动切换，彻底释放顶栏拥挤）
        self._context_bar = self._build_context_bar()
        left_col.addWidget(self._context_bar)

        self._pitch_roll = PitchRollWidget(self)
        self._pitch_roll.setMinimumHeight(250)
        left_col.addWidget(self._pitch_roll, 1)

        # 舞台下方双仪表带：左双轨示波器，右智能面板（调性光谱 / 清唱稳音 / 乐器琴弦板）
        lower_strip = QHBoxLayout()
        lower_strip.setSpacing(12)

        scope_panel = QFrame()
        scope_panel.setObjectName("Panel")
        scope_panel.setFixedHeight(148)
        scope_layout = QVBoxLayout(scope_panel)
        scope_layout.setContentsMargins(14, 10, 14, 10)
        scope_layout.setSpacing(6)

        scope_head = QHBoxLayout()
        scope_head.setSpacing(10)
        scope_title = QLabel("实时示波器")
        scope_title.setObjectName("Eyebrow")
        scope_head.addWidget(scope_title)
        scope_head.addStretch(1)
        self._scope_music_lbl = QLabel("● 音乐 --")
        self._scope_music_lbl.setStyleSheet(
            f"font-family: {MONO_FONT}; font-size: 11px; font-weight: 600; color: {COLOR_MUSIC}; background: transparent;"
        )
        self._scope_mic_lbl = QLabel("● 输入 --")
        self._scope_mic_lbl.setStyleSheet(
            f"font-family: {MONO_FONT}; font-size: 11px; font-weight: 600; color: {COLOR_ON_PITCH}; background: transparent;"
        )
        scope_head.addWidget(self._scope_music_lbl)
        scope_head.addWidget(self._scope_mic_lbl)
        scope_layout.addLayout(scope_head)

        self._wave_scope = WaveformScopeWidget(self)
        self._wave_scope.setMinimumHeight(94)
        scope_layout.addWidget(self._wave_scope)
        lower_strip.addWidget(scope_panel, 10)

        # 右下智能信息面板（跟唱/清唱显示 12 音色度光谱，乐器模式显示交互式琴弦调音板）
        self._lower_right_stack = QStackedWidget()
        self._lower_right_stack.setFixedHeight(148)
        self._lower_right_stack.addWidget(self._build_key_chroma_panel())
        self._lower_right_stack.addWidget(self._build_instrument_strings_panel())
        lower_strip.addWidget(self._lower_right_stack, 11)

        left_col.addLayout(lower_strip)
        body_layout.addLayout(left_col, 1)

        # --- 右侧精密通道条（固定宽 332px + 底部防挤压安全滚动区） ---
        channel_strip = QFrame()
        channel_strip.setObjectName("Panel")
        channel_strip.setFixedWidth(332)
        cs_layout = QVBoxLayout(channel_strip)
        cs_layout.setContentsMargins(14, 12, 14, 10)
        cs_layout.setSpacing(8)

        tuner_head = QHBoxLayout()
        tuner_title = QLabel("精密音准表")
        tuner_title.setObjectName("Eyebrow")
        tuner_head.addWidget(tuner_title)
        tuner_head.addStretch(1)
        self._score_pill = QLabel("准度 --")
        self._score_pill.setFixedHeight(22)
        self._score_pill.setStyleSheet(
            f"font-family: {MONO_FONT}; padding: 0px 10px; border-radius: 10px; "
            f"font-size: 11px; font-weight: 700; background-color: {COLOR_SURFACE_ALT}; "
            f"border: 1px solid {COLOR_BORDER}; color: {COLOR_TEXT_DIM};"
        )
        tuner_head.addWidget(self._score_pill)
        cs_layout.addLayout(tuner_head)

        self._arc_tuner = ArcTunerWidget(self)
        self._arc_tuner.setFixedHeight(182)
        cs_layout.addWidget(self._arc_tuner)

        div1 = QFrame()
        div1.setObjectName("Divider")
        cs_layout.addWidget(div1)

        mon_head = QHBoxLayout()
        mon_title = QLabel("双总线人声输出")
        mon_title.setObjectName("Eyebrow")
        mon_head.addWidget(mon_title)
        mon_head.addStretch(1)
        self._vocal_state_pill = QLabel("○ 静音")
        self._vocal_state_pill.setObjectName("PillBadge")
        self._vocal_state_pill.setFixedHeight(22)
        mon_head.addWidget(self._vocal_state_pill)
        cs_layout.addLayout(mon_head)

        m_meter_row = QHBoxLayout()
        m_meter_row.setSpacing(8)
        ml = QLabel("MUS")
        ml.setFixedWidth(28)
        ml.setStyleSheet(f"font-family: {MONO_FONT}; font-size: 10px; color: {COLOR_MUSIC}; background: transparent;")
        self._music_meter = SegmentedLedMeter(base_color=COLOR_MUSIC, parent=self)
        m_meter_row.addWidget(ml)
        m_meter_row.addWidget(self._music_meter, 1)
        cs_layout.addLayout(m_meter_row)

        v_meter_row = QHBoxLayout()
        v_meter_row.setSpacing(8)
        vl = QLabel("MIC")
        vl.setFixedWidth(28)
        vl.setStyleSheet(f"font-family: {MONO_FONT}; font-size: 10px; color: {COLOR_ON_PITCH}; background: transparent;")
        self._mic_meter = SegmentedLedMeter(base_color=COLOR_ON_PITCH, parent=self)
        v_meter_row.addWidget(vl)
        v_meter_row.addWidget(self._mic_meter, 1)
        cs_layout.addLayout(v_meter_row)

        tab_row = QHBoxLayout()
        tab_row.setSpacing(8)
        self._bus_tab_group = QButtonGroup(self)
        self._bus_tab_group.setExclusive(True)
        self._tab_iem_btn = QPushButton("耳机 IEM · 人声耳返")
        self._tab_iem_btn.setObjectName("BusTabBtn")
        self._tab_iem_btn.setFixedHeight(30)
        self._tab_iem_btn.setCheckable(True)
        self._tab_iem_btn.setChecked(True)
        self._tab_iem_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self._tab_foh_btn = QPushButton("音响 FOH · 人声混响")
        self._tab_foh_btn.setObjectName("BusTabBtn")
        self._tab_foh_btn.setFixedHeight(30)
        self._tab_foh_btn.setCheckable(True)
        self._tab_foh_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self._bus_tab_group.addButton(self._tab_iem_btn, 0)
        self._bus_tab_group.addButton(self._tab_foh_btn, 1)
        tab_row.addWidget(self._tab_iem_btn, 1)
        tab_row.addWidget(self._tab_foh_btn, 1)
        cs_layout.addLayout(tab_row)

        # 用无边框透明滚动容器承载双总线参数，彻底杜绝任何缩放/展开抽屉下的叠字挤压
        self._bus_stack = QStackedWidget()
        self._bus_stack.addWidget(self._build_iem_tab())
        self._bus_stack.addWidget(self._build_foh_tab())
        self._bus_tab_group.idClicked.connect(self._bus_stack.setCurrentIndex)

        bus_scroll = QScrollArea()
        bus_scroll.setObjectName("CleanScroll")
        bus_scroll.setWidgetResizable(True)
        bus_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        bus_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        bus_scroll.setWidget(self._bus_stack)
        cs_layout.addWidget(bus_scroll, 1)

        body_layout.addWidget(channel_strip)
        outer.addWidget(body, 1)

        # --- 4. 底部极简状态条 ---
        footer = QWidget()
        f_layout = QHBoxLayout(footer)
        f_layout.setContentsMargins(16, 0, 16, 8)
        self._status_bar_lbl = QLabel("就绪")
        self._status_bar_lbl.setObjectName("MutedText")
        f_layout.addWidget(self._status_bar_lbl)
        outer.addWidget(footer)

    def _build_context_bar(self) -> QFrame:
        """主舞台上方的场景专属上下文工具条（跟唱比对 / 清唱练音 / 乐器调音）。"""
        frame = QFrame()
        frame.setObjectName("Panel")
        frame.setFixedHeight(42)
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(12, 0, 12, 0)

        self._ctx_stack = QStackedWidget()
        self._ctx_stack.setStyleSheet("background: transparent;")

        # 页 0：跟唱比对上下文（原曲 / 剥离原唱 / 伴奏调性）
        p_follow = QWidget()
        p_follow.setStyleSheet("background: transparent;")
        fl = QHBoxLayout(p_follow)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(8)
        fl_cap = QLabel("音乐比对方式")
        fl_cap.setObjectName("Eyebrow")
        fl.addWidget(fl_cap)

        self._compare_group = QButtonGroup(self)
        self._compare_group.setExclusive(True)
        for text, mode in (
            ("原曲直接比", CompareSourceMode.DIRECT_MUSIC),
            ("剥离原唱比", CompareSourceMode.VOCAL_ISOLATED),
            ("伴奏调性比", CompareSourceMode.ACCOMPANIMENT_KEY),
        ):
            btn = QPushButton(text)
            btn.setObjectName("SegBtn")
            btn.setCheckable(True)
            btn.setFixedHeight(26)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setProperty("compare_mode", mode)
            if mode == CompareSourceMode.DIRECT_MUSIC:
                btn.setChecked(True)
            btn.clicked.connect(lambda _c, m=mode: self._on_compare_mode_selected(m))
            self._compare_group.addButton(btn)
            fl.addWidget(btn)

        fl.addStretch(1)
        fl_hint = QLabel("QQ音乐 / 网易云 / 酷狗 / 酷我")
        fl_hint.setObjectName("MutedText")
        fl.addWidget(fl_hint)
        self._ctx_stack.addWidget(p_follow)

        # 页 1：清唱练音上下文（调性锁定 + A4 基准 + 起调参考音）
        p_aca = QWidget()
        p_aca.setStyleSheet("background: transparent;")
        al = QHBoxLayout(p_aca)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(8)
        al_cap = QLabel("清唱参考调性")
        al_cap.setObjectName("Eyebrow")
        al.addWidget(al_cap)

        self._aca_key_combo = ChevronComboBox()
        self._aca_key_combo.setFixedHeight(26)
        self._aca_key_combo.setMinimumWidth(148)
        self._aca_key_combo.addItem("自由十二平均律", None)
        for pc, note in enumerate(NOTE_NAMES_SHARP):
            self._aca_key_combo.addItem(f"{note} 大调 ({note} Maj)", (pc, "major"))
        for pc, note in enumerate(NOTE_NAMES_SHARP):
            self._aca_key_combo.addItem(f"{note} 小调 ({note} Min)", (pc, "minor"))
        self._aca_key_combo.currentIndexChanged.connect(self._on_acappella_key_changed)
        al.addWidget(self._aca_key_combo)

        self._aca_a4_combo = ChevronComboBox()
        self._aca_a4_combo.setFixedHeight(26)
        self._aca_a4_combo.setMinimumWidth(148)
        for label, hz in A4_OPTIONS:
            self._aca_a4_combo.addItem(label, hz)
        self._aca_a4_combo.currentIndexChanged.connect(self._on_a4_changed)
        al.addWidget(self._aca_a4_combo)

        al.addStretch(1)
        pitch_pipe_btn = QPushButton("♪ 试听起调音")
        pitch_pipe_btn.setObjectName("GhostBtn")
        pitch_pipe_btn.setFixedHeight(26)
        pitch_pipe_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        pitch_pipe_btn.clicked.connect(self._play_acappella_root_tone)
        al.addWidget(pitch_pipe_btn)
        self._ctx_stack.addWidget(p_aca)

        # 页 2：乐器调音上下文（乐器定弦预设 + A4 基准 + 试听 A4）
        p_inst = QWidget()
        p_inst.setStyleSheet("background: transparent;")
        il = QHBoxLayout(p_inst)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(8)
        il_cap = QLabel("乐器定弦预设")
        il_cap.setObjectName("Eyebrow")
        il.addWidget(il_cap)

        self._inst_preset_combo = ChevronComboBox()
        self._inst_preset_combo.setFixedHeight(26)
        self._inst_preset_combo.setMinimumWidth(196)
        for preset in INSTRUMENT_PRESETS:
            self._inst_preset_combo.addItem(preset.name, preset.preset_id)
        self._inst_preset_combo.currentIndexChanged.connect(self._on_instrument_preset_changed)
        il.addWidget(self._inst_preset_combo)

        self._inst_a4_combo = ChevronComboBox()
        self._inst_a4_combo.setFixedHeight(26)
        self._inst_a4_combo.setMinimumWidth(148)
        for label, hz in A4_OPTIONS:
            self._inst_a4_combo.addItem(label, hz)
        self._inst_a4_combo.currentIndexChanged.connect(self._on_a4_changed)
        il.addWidget(self._inst_a4_combo)

        il.addStretch(1)
        a4_tone_btn = QPushButton("♪ 试听 A4 基准")
        a4_tone_btn.setObjectName("GhostBtn")
        a4_tone_btn.setFixedHeight(26)
        a4_tone_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        a4_tone_btn.clicked.connect(lambda: self._play_ref_tone(self._analyzer.a4_hz, f"A4 ({self._analyzer.a4_hz:.0f} Hz)"))
        il.addWidget(a4_tone_btn)
        self._ctx_stack.addWidget(p_inst)

        lay.addWidget(self._ctx_stack)
        return frame

    def _build_key_chroma_panel(self) -> QFrame:
        key_panel = QFrame()
        key_panel.setObjectName("Panel")
        key_layout = QVBoxLayout(key_panel)
        key_layout.setContentsMargins(14, 10, 14, 8)
        key_layout.setSpacing(6)

        key_head = QHBoxLayout()
        key_head.setSpacing(8)
        self._key_lbl = QLabel("听辨调性...")
        self._key_lbl.setStyleSheet(
            f"font-family: {MONO_FONT}; color: {COLOR_KEY_GOLD}; font-size: 18px; "
            "font-weight: 700; background: transparent;"
        )
        key_head.addWidget(self._key_lbl)

        self._key_conf_lbl = QLabel("等待音乐")
        self._key_conf_lbl.setObjectName("MutedText")
        key_head.addWidget(self._key_conf_lbl)
        key_head.addStretch(1)

        self._in_key_pill = QLabel("等待比对")
        self._in_key_pill.setObjectName("PillBadge")
        self._in_key_pill.setFixedHeight(22)
        key_head.addWidget(self._in_key_pill)

        reset_key_btn = QPushButton("重置")
        reset_key_btn.setObjectName("GhostBtn")
        reset_key_btn.setFixedHeight(22)
        reset_key_btn.setStyleSheet("padding: 0px 9px; font-size: 11px;")
        reset_key_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_key_btn.clicked.connect(self._analyzer.reset_key)
        key_head.addWidget(reset_key_btn)
        key_layout.addLayout(key_head)

        self._chroma_bar = ChromaBarWidget(self)
        self._chroma_bar.setMinimumHeight(88)
        key_layout.addWidget(self._chroma_bar)
        return key_panel

    def _build_instrument_strings_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("Panel")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(14, 10, 14, 12)
        lay.setSpacing(10)

        head = QHBoxLayout()
        self._inst_panel_title = QLabel("琴弦引导（点击试听）")
        self._inst_panel_title.setObjectName("Eyebrow")
        head.addWidget(self._inst_panel_title)
        head.addStretch(1)
        self._inst_tol_lbl = QLabel("±5c 精准 · 38~2200Hz")
        self._inst_tol_lbl.setObjectName("MonoReadout")
        head.addWidget(self._inst_tol_lbl)
        lay.addLayout(head)

        self._strings_row = QHBoxLayout()
        self._strings_row.setSpacing(8)
        lay.addLayout(self._strings_row, 1)

        self._rebuild_string_buttons(INSTRUMENT_PRESETS[0])
        return panel

    def _rebuild_string_buttons(self, preset: InstrumentPreset) -> None:
        while self._strings_row.count():
            item = self._strings_row.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._string_buttons.clear()
        self._last_highlighted_string = None

        a4 = self._analyzer.a4_hz
        if preset.string_midis:
            items = list(zip(preset.string_labels, preset.string_midis))
        else:
            # 全音域半音阶下提供 5 个常用标准听音锚点
            items = [("E2", 40), ("A2", 45), ("C4", 60), ("G4", 67), ("A4", 69)]

        for label, midi_val in items:
            hz = midi_to_freq(float(midi_val), a4_hz=a4)
            btn = QPushButton(f"{label}\n{hz:.1f} Hz")
            btn.setObjectName("StringBtn")
            btn.setMinimumHeight(62)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c, m=midi_val, lb=label: self._play_ref_tone(midi_to_freq(float(m), self._analyzer.a4_hz), lb))
            self._strings_row.addWidget(btn, 1)
            self._string_buttons.append(btn)

    def _build_iem_tab(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 2, 4)
        lay.setSpacing(8)

        self._iem_toggle_btn = QPushButton("● 耳机耳返：已开启")
        self._iem_toggle_btn.setObjectName("MonitorOnBtn")
        self._iem_toggle_btn.setFixedHeight(34)
        self._iem_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._iem_toggle_btn.clicked.connect(lambda: self._set_iem_enabled(not self._stage_engine.iem_config.enabled))
        lay.addWidget(self._iem_toggle_btn)

        self._iem_vocal_lbl = self._add_slider_row(lay, "耳返人声增益 (0~200%)", "100%")
        self._iem_vocal_slider = CalibratedSlider(detent_value=100, parent=page)
        self._iem_vocal_slider.setRange(0, 200)
        self._iem_vocal_slider.setValue(100)
        self._iem_vocal_slider.valueChanged.connect(self._on_iem_vocal_changed)
        lay.addWidget(self._iem_vocal_slider)

        self._iem_music_lbl = self._add_slider_row(lay, "耳机音乐直出 (0~150%)", "0%")
        self._iem_music_slider = CalibratedSlider(detent_value=100, parent=page)
        self._iem_music_slider.setRange(0, 150)
        self._iem_music_slider.setValue(0)
        self._iem_music_slider.valueChanged.connect(self._on_iem_music_changed)
        lay.addWidget(self._iem_music_slider)

        self._iem_rev_lbl = self._add_slider_row(lay, "耳机人声轻混响", "0%")
        self._iem_rev_slider = CalibratedSlider(detent_value=None, parent=page)
        self._iem_rev_slider.setRange(0, 60)
        self._iem_rev_slider.setValue(0)
        self._iem_rev_slider.valueChanged.connect(self._on_iem_reverb_changed)
        lay.addWidget(self._iem_rev_slider)

        self._gate_val_lbl = self._add_slider_row(lay, "麦克风防底噪门限", "关闭")
        self._gate_slider = CalibratedSlider(detent_value=None, parent=page)
        self._gate_slider.setObjectName("WarmSlider")
        self._gate_slider.setRange(0, 100)
        self._gate_slider.setValue(0)
        self._gate_slider.valueChanged.connect(self._on_gate_changed)
        lay.addWidget(self._gate_slider)

        opt_row = QHBoxLayout()
        opt_row.setSpacing(6)
        self._octave_chk = ToggleSwitch(checked=True, parent=page)
        self._octave_chk.setToolTip("换八度跟唱按同音判定")
        self._octave_chk.toggled.connect(self._on_octave_toggled)
        oct_lbl = QLabel("八度宽容")
        oct_lbl.setStyleSheet(f"color: {COLOR_TEXT_DIM}; font-size: 12px; background: transparent;")
        opt_row.addWidget(self._octave_chk)
        opt_row.addWidget(oct_lbl)
        opt_row.addStretch(1)
        lay.addLayout(opt_row)
        lay.addStretch(1)
        return page

    def _build_foh_tab(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 2, 4)
        lay.setSpacing(8)

        self._foh_toggle_btn = QPushButton("○ 外放音响 FOH：未启用")
        self._foh_toggle_btn.setObjectName("MonitorOffBtn")
        self._foh_toggle_btn.setFixedHeight(34)
        self._foh_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._foh_toggle_btn.clicked.connect(self._on_foh_toggle_clicked)
        lay.addWidget(self._foh_toggle_btn)

        self._foh_vocal_lbl = self._add_slider_row(lay, "音响歌手人声 (0~200%)", "100%")
        self._foh_vocal_slider = CalibratedSlider(detent_value=100, parent=page)
        self._foh_vocal_slider.setRange(0, 200)
        self._foh_vocal_slider.setValue(100)
        self._foh_vocal_slider.valueChanged.connect(self._on_foh_vocal_changed)
        lay.addWidget(self._foh_vocal_slider)

        self._foh_music_lbl = self._add_slider_row(lay, "音响音乐直出 (0~150%)", "85%")
        self._foh_music_slider = CalibratedSlider(detent_value=100, parent=page)
        self._foh_music_slider.setRange(0, 150)
        self._foh_music_slider.setValue(85)
        self._foh_music_slider.valueChanged.connect(self._on_foh_music_changed)
        lay.addWidget(self._foh_music_slider)

        self._foh_rev_lbl = self._add_slider_row(lay, "歌手人声混响", "38%")
        self._foh_rev_slider = CalibratedSlider(detent_value=None, parent=page)
        self._foh_rev_slider.setObjectName("WarmSlider")
        self._foh_rev_slider.setRange(0, 100)
        self._foh_rev_slider.setValue(38)
        self._foh_rev_slider.valueChanged.connect(self._on_foh_reverb_changed)
        lay.addWidget(self._foh_rev_slider)

        self._foh_room_lbl = self._add_slider_row(lay, "大厅空间感", "82%")
        self._foh_room_slider = CalibratedSlider(detent_value=None, parent=page)
        self._foh_room_slider.setObjectName("WarmSlider")
        self._foh_room_slider.setRange(40, 92)
        self._foh_room_slider.setValue(82)
        self._foh_room_slider.valueChanged.connect(self._on_foh_room_changed)
        lay.addWidget(self._foh_room_slider)

        foh_note = QLabel("混响仅作用于歌手人声")
        foh_note.setObjectName("MutedText")
        lay.addWidget(foh_note)
        lay.addStretch(1)
        return page

    @staticmethod
    def _add_slider_row(parent_layout: QVBoxLayout, title: str, initial_val: str) -> QLabel:
        row = QHBoxLayout()
        lbl = QLabel(title)
        lbl.setObjectName("Eyebrow")
        lbl.setMinimumHeight(16)
        val_lbl = QLabel(initial_val)
        val_lbl.setObjectName("MonoReadout")
        val_lbl.setMinimumHeight(16)
        row.addWidget(lbl)
        row.addStretch(1)
        row.addWidget(val_lbl)
        parent_layout.addLayout(row)
        return val_lbl

    # --- 三大工作模式切换与清唱/乐器参数回调 ---
    def _set_work_mode(self, mode: WorkMode) -> None:
        self._analyzer.work_mode = mode
        self._analyzer.reset_key()

        if mode == WorkMode.FOLLOW_MUSIC:
            self._ctx_stack.setCurrentIndex(0)
            self._lower_right_stack.setCurrentIndex(0)
            self._scope_music_lbl.setVisible(True)
            self._pitch_roll.set_center_midi(60.0)
            self._set_status_message("跟唱比对模式", is_error=False)
        elif mode == WorkMode.A_CAPPELLA:
            self._ctx_stack.setCurrentIndex(1)
            self._lower_right_stack.setCurrentIndex(0)
            self._scope_music_lbl.setVisible(False)
            self._pitch_roll.set_center_midi(60.0)
            self._set_status_message("清唱练音模式", is_error=False)
        else:
            self._ctx_stack.setCurrentIndex(2)
            self._lower_right_stack.setCurrentIndex(1)
            self._scope_music_lbl.setVisible(False)
            preset = self._analyzer.instrument_preset
            center = (sum(preset.string_midis) / len(preset.string_midis)) if preset.string_midis else 60.0
            self._pitch_roll.set_center_midi(center)
            self._set_status_message("乐器调音模式", is_error=False)

        self._update_top_status_pill()
        self._save_settings()

    def _on_acappella_key_changed(self) -> None:
        self._analyzer.locked_key = self._aca_key_combo.currentData()
        self._analyzer.reset_key()
        self._save_settings()

    def _on_instrument_preset_changed(self) -> None:
        pid = self._inst_preset_combo.currentData()
        preset = next((p for p in INSTRUMENT_PRESETS if p.preset_id == pid), INSTRUMENT_PRESETS[0])
        self._analyzer.instrument_preset = preset
        self._rebuild_string_buttons(preset)
        if self._analyzer.work_mode == WorkMode.INSTRUMENT:
            center = (sum(preset.string_midis) / len(preset.string_midis)) if preset.string_midis else 60.0
            self._pitch_roll.set_center_midi(center)
        self._save_settings()

    def _on_a4_changed(self) -> None:
        sender = self.sender()
        hz = float(sender.currentData() or 440.0) if isinstance(sender, QComboBox) else 440.0
        self._analyzer.a4_hz = hz
        # 同步清唱与乐器两个 A4 下拉框
        for cb in (self._aca_a4_combo, self._inst_a4_combo):
            cb.blockSignals(True)
            self._select_combo_by_data(cb, hz)
            cb.blockSignals(False)
        self._rebuild_string_buttons(self._analyzer.instrument_preset)
        self._update_top_status_pill()
        self._save_settings()

    def _play_acappella_root_tone(self) -> None:
        lk = self._analyzer.locked_key
        if lk is not None:
            midi = 60 + lk[0]  # 中央八度主音（C4..B4）
            label = f"{NOTE_NAMES_SHARP[lk[0]]}4"
        else:
            midi = 69  # A4
            label = "A4"
        hz = midi_to_freq(float(midi), a4_hz=self._analyzer.a4_hz)
        self._play_ref_tone(hz, label)

    def _play_ref_tone(self, freq_hz: float, label: str) -> None:
        if self._stage_engine.play_reference_tone(freq_hz, duration_s=1.6):
            self._set_status_message(f"参考音：{label} ({freq_hz:.1f} Hz)", is_error=False)
        else:
            self._set_status_message("请先点击「开始运行」", is_error=False)

    def _toggle_route_drawer(self, checked: bool) -> None:
        self._route_drawer.setVisible(checked)
        self._route_btn.setText("音频路由 ▴" if checked else "音频路由 ▾")

    def _reload_devices(self) -> None:
        prev_mic = self._mic_combo.currentData()
        prev_iem = self._iem_combo.currentData()
        prev_foh = self._foh_combo.currentData()

        for cb in (self._mic_combo, self._iem_combo, self._foh_combo):
            cb.blockSignals(True)
        try:
            captures, renders = list_wasapi_endpoints()
            self._capture_endpoints = captures
            self._render_endpoints = renders

            self._mic_combo.clear()
            for ep in captures:
                def_tag = " [默认]" if ep.is_default else ""
                lat_tag = " [蓝牙]" if ep.may_be_bluetooth else f" [{ep.min_period_ms:.0f}ms]"
                self._mic_combo.addItem(f"{ep.name}{def_tag}{lat_tag}", ep.endpoint_id)
            if not captures:
                self._mic_combo.addItem("未检测到麦克风", None)

            self._iem_combo.clear()
            self._foh_combo.clear()
            self._foh_combo.addItem("未启用音响", None)
            for ep in renders:
                def_tag = " [默认]" if ep.is_default else ""
                lat_tag = " [蓝牙]" if ep.may_be_bluetooth else f" [{ep.min_period_ms:.1f}ms]"
                label = f"{ep.name}{def_tag}{lat_tag}"
                self._iem_combo.addItem(label, ep.endpoint_id)
                self._foh_combo.addItem(label, ep.endpoint_id)
            if not renders:
                self._iem_combo.addItem("未检测到播放设备", None)

            default_mic = self._pick_system_default(captures)
            default_iem = self._pick_system_default(renders)

            self._select_combo_by_data(self._mic_combo, prev_mic or default_mic)
            self._select_combo_by_data(self._iem_combo, prev_iem or default_iem)
            self._select_combo_by_data(self._foh_combo, prev_foh)
            self._update_bt_hint()
            self._sync_bus_music_routing_ui()
            self._sync_foh_button()
        except Exception as exc:
            self._show_error_banner(f"枚举 WASAPI 音频设备失败：{exc}")
        finally:
            for cb in (self._mic_combo, self._iem_combo, self._foh_combo):
                cb.blockSignals(False)

    @staticmethod
    def _pick_system_default(endpoints: list[WasapiEndpointInfo]) -> Optional[str]:
        if not endpoints:
            return None
        for ep in endpoints:
            if ep.is_default:
                return ep.endpoint_id
        return endpoints[0].endpoint_id

    def _load_settings(self) -> None:
        if not self._SETTINGS_PATH.exists():
            return
        try:
            data = json.loads(self._SETTINGS_PATH.read_text(encoding="utf-8"))
        except Exception:
            return

        for cb in (self._mic_combo, self._iem_combo, self._foh_combo):
            cb.blockSignals(True)
        try:
            if data.get("mic_id"):
                self._select_combo_by_data(self._mic_combo, data["mic_id"])
            if data.get("iem_id"):
                self._select_combo_by_data(self._iem_combo, data["iem_id"])
            if "foh_id" in data:
                self._select_combo_by_data(self._foh_combo, data["foh_id"])
        finally:
            for cb in (self._mic_combo, self._iem_combo, self._foh_combo):
                cb.blockSignals(False)

        if isinstance(data.get("iem_vocal"), int):
            self._iem_vocal_slider.setValue(data["iem_vocal"])
        if isinstance(data.get("iem_music"), int):
            self._iem_music_slider.setValue(data["iem_music"])
        if isinstance(data.get("iem_reverb"), int):
            self._iem_rev_slider.setValue(data["iem_reverb"])
        if isinstance(data.get("gate"), int):
            self._gate_slider.setValue(data["gate"])
        if isinstance(data.get("octave_tolerant"), bool):
            self._octave_chk.setChecked(data["octave_tolerant"])
        if isinstance(data.get("foh_vocal"), int):
            self._foh_vocal_slider.setValue(data["foh_vocal"])
        if isinstance(data.get("foh_music"), int):
            self._foh_music_slider.setValue(data["foh_music"])
        if isinstance(data.get("foh_reverb"), int):
            self._foh_rev_slider.setValue(data["foh_reverb"])
        if isinstance(data.get("foh_room"), int):
            self._foh_room_slider.setValue(data["foh_room"])
        if isinstance(data.get("foh_enabled"), bool):
            self._stage_engine.foh_config.enabled = data["foh_enabled"]

        saved_a4 = data.get("a4_hz")
        if isinstance(saved_a4, (int, float)) and 415.0 <= float(saved_a4) <= 466.0:
            self._analyzer.a4_hz = float(saved_a4)
            for cb in (self._aca_a4_combo, self._inst_a4_combo):
                cb.blockSignals(True)
                self._select_combo_by_data(cb, float(saved_a4))
                cb.blockSignals(False)

        saved_preset = data.get("instrument_preset")
        if saved_preset:
            self._inst_preset_combo.blockSignals(True)
            self._select_combo_by_data(self._inst_preset_combo, saved_preset)
            self._inst_preset_combo.blockSignals(False)
            preset = next((p for p in INSTRUMENT_PRESETS if p.preset_id == saved_preset), INSTRUMENT_PRESETS[0])
            self._analyzer.instrument_preset = preset
            self._rebuild_string_buttons(preset)

        saved_cmp = data.get("compare_mode")
        if saved_cmp:
            for btn in self._compare_group.buttons():
                mode = btn.property("compare_mode")
                if isinstance(mode, CompareSourceMode) and mode.value == saved_cmp:
                    btn.setChecked(True)
                    self._analyzer.compare_mode = mode
                    break

        saved_wm = data.get("work_mode")
        if saved_wm:
            for btn in self._work_mode_group.buttons():
                wm = btn.property("work_mode")
                if isinstance(wm, WorkMode) and wm.value == saved_wm:
                    btn.setChecked(True)
                    self._set_work_mode(wm)
                    break

        self._update_bt_hint()
        self._sync_bus_music_routing_ui()
        self._sync_foh_button()

    def _save_settings(self) -> None:
        if getattr(self, "_loading_settings", False):
            return
        payload = {
            "mic_id": self._mic_combo.currentData(),
            "iem_id": self._iem_combo.currentData(),
            "foh_id": self._foh_combo.currentData(),
            "iem_vocal": self._iem_vocal_slider.value(),
            "iem_music": self._iem_music_slider.value(),
            "iem_reverb": self._iem_rev_slider.value(),
            "gate": self._gate_slider.value(),
            "octave_tolerant": self._octave_chk.isChecked(),
            "foh_enabled": self._stage_engine.foh_config.enabled,
            "foh_vocal": self._foh_vocal_slider.value(),
            "foh_music": self._foh_music_slider.value(),
            "foh_reverb": self._foh_rev_slider.value(),
            "foh_room": self._foh_room_slider.value(),
            "compare_mode": self._analyzer.compare_mode.value,
            "work_mode": self._analyzer.work_mode.value,
            "a4_hz": self._analyzer.a4_hz,
            "instrument_preset": self._analyzer.instrument_preset.preset_id,
        }
        try:
            self._SETTINGS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    @staticmethod
    def _select_combo_by_data(combo: QComboBox, target_data) -> None:
        if target_data is None:
            return
        for idx in range(combo.count()):
            if combo.itemData(idx) == target_data:
                combo.setCurrentIndex(idx)
                return

    def _update_bt_hint(self) -> None:
        selected_ids = {self._mic_combo.currentData(), self._iem_combo.currentData()}
        all_eps = self._capture_endpoints + self._render_endpoints
        has_bt = any(ep.endpoint_id in selected_ids and ep.may_be_bluetooth for ep in all_eps)
        if has_bt:
            self._bt_hint_lbl.setText("蓝牙通道延迟较高，建议改用 2.4G 或有线")
            self._bt_hint_lbl.setVisible(True)
        else:
            self._bt_hint_lbl.setVisible(False)

    def _apply_stage_preset(self) -> None:
        iem_id = self._iem_combo.currentData()
        alt_speaker = next(
            (ep for ep in self._render_endpoints if ep.endpoint_id != iem_id and not ep.may_be_bluetooth),
            next((ep for ep in self._render_endpoints if ep.endpoint_id != iem_id), None),
        )
        if alt_speaker is None:
            self._set_status_message("仅检测到 1 台播放设备", is_error=False)
            return

        self._foh_combo.blockSignals(True)
        self._select_combo_by_data(self._foh_combo, alt_speaker.endpoint_id)
        self._foh_combo.blockSignals(False)

        # 非系统默认输出端自动开启音乐直出，系统默认端由播放器直出防叠音
        iem_ep = next((ep for ep in self._render_endpoints if ep.endpoint_id == iem_id), None)
        is_iem_default = bool(iem_ep and iem_ep.is_default)
        self._iem_music_slider.setValue(0 if is_iem_default else 85)

        self._stage_engine.foh_config.enabled = True
        self._foh_vocal_slider.setValue(100)
        self._foh_music_slider.setValue(85)
        self._foh_rev_slider.setValue(40)
        self._sync_bus_music_routing_ui()
        self._sync_foh_button()
        self._tab_foh_btn.setChecked(True)
        self._bus_stack.setCurrentIndex(1)
        self._save_settings()

        if self._running:
            self._restart_stage_audio()
        self._set_status_message(f"双路已启用：音响「{alt_speaker.name}」", is_error=False)

    def _on_refresh_all(self) -> None:
        self._reload_devices()
        self._refresh_audio_apps()

    def _selected_source_spec(self) -> tuple[AudioSourceMode, Optional[str]]:
        data = self._source_combo.currentData()
        if isinstance(data, tuple) and len(data) == 2 and isinstance(data[0], AudioSourceMode):
            return data[0], data[1]
        return AudioSourceMode.AUTO_PLAYER, None

    def _resolve_target_app(self) -> Optional[AudioAppInfo]:
        mode, target_exe = self._selected_source_spec()
        if mode == AudioSourceMode.SYSTEM:
            return None
        if mode == AudioSourceMode.SPECIFIC_PROCESS and target_exe:
            return next((a for a in self._audio_apps if a.exe_name == target_exe), None)
        return pick_best_auto_app(self._audio_apps)

    def _update_top_status_pill(self) -> None:
        wm = self._analyzer.work_mode
        if wm != WorkMode.FOLLOW_MUSIC:
            tag = "清唱" if wm == WorkMode.A_CAPPELLA else "乐器"
            self._app_pill.setText(f"● {tag} · A4={self._analyzer.a4_hz:.0f}Hz")
            self._app_pill.setStyleSheet(
                f"font-family: {MONO_FONT}; padding: 0px 10px; border-radius: 13px; font-weight: 600; font-size: 11px; "
                f"background-color: #241F13; border: 1px solid {COLOR_KEY_GOLD}; color: {COLOR_KEY_GOLD};"
            )
            return

        mode, _ = self._selected_source_spec()
        target = self._active_target_app
        if mode == AudioSourceMode.SYSTEM:
            self._app_pill.setText("● 系统全局音频")
            self._app_pill.setStyleSheet(
                f"font-family: {MONO_FONT}; padding: 0px 10px; border-radius: 13px; font-weight: 600; font-size: 11px; "
                f"background-color: #162230; border: 1px solid {COLOR_MUSIC}; color: #CFE4F7;"
            )
        elif target is not None:
            if target.is_active:
                self._app_pill.setText(f"● {target.display_name} · 播放中")
                self._app_pill.setStyleSheet(
                    f"font-family: {MONO_FONT}; padding: 0px 10px; border-radius: 13px; font-weight: 700; font-size: 11px; "
                    f"background-color: #132B23; border: 1px solid {COLOR_ON_PITCH}; color: #A7F3D0;"
                )
            else:
                self._app_pill.setText(f"● {target.display_name}")
                self._app_pill.setStyleSheet(
                    f"font-family: {MONO_FONT}; padding: 0px 10px; border-radius: 13px; font-weight: 600; font-size: 11px; "
                    f"background-color: #162230; border: 1px solid {COLOR_MUSIC}; color: #CFE4F7;"
                )
        else:
            self._app_pill.setText("○ 未检测到音乐软件")
            self._app_pill.setStyleSheet(
                f"padding: 0px 10px; border-radius: 13px; font-weight: 600; font-size: 11px; "
                f"background-color: {COLOR_SURFACE_ALT}; border: 1px solid {COLOR_BORDER}; color: {COLOR_TEXT_MUTED};"
            )

    def _refresh_audio_apps(self) -> None:
        apps = discover_audio_apps()
        self._audio_apps = apps

        cur_spec = self._selected_source_spec()
        self._source_combo.blockSignals(True)
        try:
            self._source_combo.clear()
            self._source_combo.addItem("自动追踪音乐软件", (AudioSourceMode.AUTO_PLAYER, None))
            for app in apps:
                self._source_combo.addItem(app.label, (AudioSourceMode.SPECIFIC_PROCESS, app.exe_name))
            self._source_combo.addItem("系统全局音频", (AudioSourceMode.SYSTEM, None))
            self._select_combo_by_data(self._source_combo, cur_spec)
        finally:
            self._source_combo.blockSignals(False)

        target = self._resolve_target_app()
        self._active_target_app = target
        self._update_top_status_pill()

        mode, _ = self._selected_source_spec()
        if mode == AudioSourceMode.SYSTEM:
            return
        if target is not None:
            if self._running and target.root_pid != self._active_capture_pid:
                self._analyzer.reset_key()
                self._start_music_capture()
        elif self._running and self._active_capture_pid is not None:
            self._loopback.stop()
            self._active_capture_pid = None

    def _on_compare_mode_selected(self, mode: CompareSourceMode) -> None:
        self._analyzer.compare_mode = mode
        self._save_settings()
        if mode == CompareSourceMode.VOCAL_ISOLATED:
            self._set_status_message("比对方式：剥离原唱", is_error=False)
        elif mode == CompareSourceMode.ACCOMPANIMENT_KEY:
            self._set_status_message("比对方式：伴奏调性", is_error=False)
        else:
            self._set_status_message("比对方式：原曲", is_error=False)

    def _toggle_running(self) -> None:
        if self._running:
            self._stop_engines()
        else:
            self._start_engines()

    def _start_engines(self) -> None:
        self._analyzer.clear_all()
        self._refresh_audio_apps()
        try:
            self._restart_stage_audio()
        except Exception as exc:
            self._show_error_banner(f"启动超低延迟音频引擎失败：{exc}")
            return

        self._running = True
        self._rec_dot.setStyleSheet(f"color: {COLOR_ACCENT}; font-size: 12px; background: transparent;")
        self._start_btn.setText("■ 停止运行")
        self._start_btn.setObjectName("RecordStopBtn")
        self._repolish(self._start_btn)
        self._start_music_capture()

    def _default_render_id(self) -> Optional[str]:
        return next((ep.endpoint_id for ep in self._render_endpoints if ep.is_default), None)

    def _sync_bus_music_routing_ui(self) -> None:
        """按系统默认播放设备自动防叠音：默认设备由播放器直出音乐，另一路才启用软件音乐直出。"""
        def_id = self._default_render_id()
        iem_is_def = bool(def_id and self._iem_combo.currentData() == def_id)
        foh_is_def = bool(def_id and self._foh_combo.currentData() == def_id)

        self._iem_music_slider.setEnabled(not iem_is_def)
        if iem_is_def:
            self._iem_music_lbl.setText("播放器直出")
            self._stage_engine.iem_config.music_gain = 0.0
        else:
            val = self._iem_music_slider.value()
            self._iem_music_lbl.setText(f"{val}%")
            self._stage_engine.iem_config.music_gain = val / 100.0

        self._foh_music_slider.setEnabled(not foh_is_def)
        if foh_is_def:
            self._foh_music_lbl.setText("播放器直出")
            self._stage_engine.foh_config.music_gain = 0.0
        else:
            val = self._foh_music_slider.value()
            self._foh_music_lbl.setText(f"{val}%")
            self._stage_engine.foh_config.music_gain = val / 100.0

    def _restart_stage_audio(self) -> None:
        mic_id = self._mic_combo.currentData()
        iem_id = self._iem_combo.currentData()
        foh_id = self._foh_combo.currentData()
        if foh_id == iem_id:
            foh_id = None
        self._sync_bus_music_routing_ui()
        self._stage_engine.start(mic_id, iem_id, foh_id, default_render_id=self._default_render_id())
        self._update_latency_badge()

    def _update_latency_badge(self) -> None:
        tel = self._stage_engine.telemetry
        rt = tel.iem_roundtrip_ms
        if not self._running and rt <= 0:
            self._latency_pill.setText("⚡ 待机")
            self._latency_pill.setStyleSheet(
                f"font-family: {MONO_FONT}; padding: 0px 9px; border-radius: 13px; font-size: 11px; "
                f"font-weight: 600; background-color: {COLOR_SURFACE_ALT}; border: 1px solid {COLOR_BORDER}; "
                f"color: {COLOR_TEXT_MUTED};"
            )
            return

        foh_tag = " · 双路" if tel.foh_active else ""
        if rt > 0:
            col = COLOR_ON_PITCH if rt <= 14.0 else COLOR_SLIGHT
            self._latency_pill.setText(f"⚡ {rt:.1f}ms{foh_tag}")
            self._latency_pill.setStyleSheet(
                f"font-family: {MONO_FONT}; padding: 0px 9px; border-radius: 13px; font-size: 11px; "
                f"font-weight: 700; background-color: #132B23; border: 1px solid {col}; color: {col};"
            )

    def _start_music_capture(self) -> None:
        mode, _ = self._selected_source_spec()
        if mode == AudioSourceMode.SYSTEM:
            self._active_capture_pid = None
            self._loopback.start(None)
            self._set_status_message("捕获源：系统全局音频", is_error=False)
            return

        target = self._resolve_target_app()
        if target is None:
            self._loopback.stop()
            self._active_capture_pid = None
            if self._analyzer.work_mode == WorkMode.FOLLOW_MUSIC:
                self._set_status_message("等待音乐软件播放", is_error=False)
            return

        self._active_capture_pid = target.root_pid
        self._loopback.start(self._active_capture_pid)
        if self._analyzer.work_mode == WorkMode.FOLLOW_MUSIC:
            self._set_status_message(f"正在捕获：{target.display_name} (PID {target.root_pid})", is_error=False)

    def _stop_engines(self) -> None:
        self._running = False
        self._active_capture_pid = None
        self._loopback.stop()
        self._stage_engine.stop()
        self._rec_dot.setStyleSheet(f"color: {COLOR_TEXT_MUTED}; font-size: 12px; background: transparent;")
        self._start_btn.setText("● 开始运行")
        self._start_btn.setObjectName("RecordStartBtn")
        self._repolish(self._start_btn)
        self._update_latency_badge()
        self._set_status_message("已停止", is_error=False)

    def _on_source_changed(self) -> None:
        self._active_target_app = self._resolve_target_app()
        self._update_top_status_pill()
        if not self._running:
            return
        self._analyzer.reset_key()
        self._start_music_capture()

    def _on_device_changed(self) -> None:
        self._update_bt_hint()
        foh_id = self._foh_combo.currentData()
        iem_id = self._iem_combo.currentData()
        if foh_id is not None and foh_id == iem_id:
            self._set_status_message("音响设备不能与耳机相同", is_error=True)
        elif foh_id is not None:
            self._stage_engine.foh_config.enabled = True
        else:
            self._stage_engine.foh_config.enabled = False
        self._sync_bus_music_routing_ui()
        self._sync_foh_button()
        self._save_settings()

        if not self._running:
            return
        try:
            self._restart_stage_audio()
        except Exception as exc:
            self._show_error_banner(f"切换音频设备失败：{exc}")

    # --- 双总线参数回调 ---
    def _set_iem_enabled(self, enabled: bool) -> None:
        self._stage_engine.iem_config.enabled = enabled
        self._mini_overlay.set_monitor_state(enabled)
        if enabled:
            self._iem_toggle_btn.setText("● 耳机耳返：已开启")
            self._iem_toggle_btn.setObjectName("MonitorOnBtn")
        else:
            self._iem_toggle_btn.setText("○ 耳机耳返：已关闭")
            self._iem_toggle_btn.setObjectName("MonitorOffBtn")
        self._repolish(self._iem_toggle_btn)

    def _on_iem_vocal_changed(self, value: int) -> None:
        self._stage_engine.iem_config.vocal_gain = value / 100.0
        self._iem_vocal_lbl.setText(f"{value}%")

    def _on_iem_music_changed(self, value: int) -> None:
        if not self._iem_music_slider.isEnabled():
            return
        self._stage_engine.iem_config.music_gain = value / 100.0
        self._iem_music_lbl.setText(f"{value}%")

    def _on_iem_reverb_changed(self, value: int) -> None:
        self._stage_engine.iem_config.reverb_wet = value / 100.0
        self._iem_rev_lbl.setText(f"{value}%")

    def _on_gate_changed(self, value: int) -> None:
        if value <= 0:
            self._stage_engine.noise_gate_threshold = 0.0
            self._analyzer.mic_activity_threshold = 0.008
            self._gate_val_lbl.setText("关闭")
            return
        threshold = (value / 100.0) * 0.060
        self._stage_engine.noise_gate_threshold = threshold
        self._analyzer.mic_activity_threshold = max(0.008, threshold * 0.85)
        self._gate_val_lbl.setText(f"{value}%")

    def _on_octave_toggled(self, checked: bool) -> None:
        self._analyzer.octave_tolerant = checked

    def _on_foh_toggle_clicked(self) -> None:
        foh_id = self._foh_combo.currentData()
        if foh_id is None or foh_id == self._iem_combo.currentData():
            self._route_btn.setChecked(True)
            self._set_status_message("请先在音频路由选择音响设备", is_error=False)
            return
        self._stage_engine.foh_config.enabled = not self._stage_engine.foh_config.enabled
        self._sync_foh_button()
        self._update_latency_badge()
        self._save_settings()

    def _sync_foh_button(self) -> None:
        foh_id = self._foh_combo.currentData()
        has_dev = foh_id is not None and foh_id != self._iem_combo.currentData()
        if has_dev and self._stage_engine.foh_config.enabled:
            self._foh_toggle_btn.setText("● 外放音响 FOH：已开启")
            self._foh_toggle_btn.setObjectName("MonitorOnBtn")
        elif has_dev:
            self._foh_toggle_btn.setText("○ 外放音响 FOH：已静音")
            self._foh_toggle_btn.setObjectName("MonitorOffBtn")
        else:
            self._foh_toggle_btn.setText("○ 请先在音频路由选择音响")
            self._foh_toggle_btn.setObjectName("MonitorOffBtn")
        self._repolish(self._foh_toggle_btn)

    def _on_foh_vocal_changed(self, value: int) -> None:
        self._stage_engine.foh_config.vocal_gain = value / 100.0
        self._foh_vocal_lbl.setText(f"{value}%")

    def _on_foh_music_changed(self, value: int) -> None:
        if not self._foh_music_slider.isEnabled():
            return
        self._stage_engine.foh_config.music_gain = value / 100.0
        self._foh_music_lbl.setText(f"{value}%")

    def _on_foh_reverb_changed(self, value: int) -> None:
        self._stage_engine.foh_config.reverb_wet = value / 100.0
        self._foh_rev_lbl.setText(f"{value}%")

    def _on_foh_room_changed(self, value: int) -> None:
        self._stage_engine.foh_config.reverb_room = value / 100.0
        self._foh_room_lbl.setText(f"{value}%")

    def _enter_mini_mode(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = geo.right() - self._mini_overlay.width() - 28
            y = geo.bottom() - self._mini_overlay.height() - 48
            self._mini_overlay.move(x, y)
        self._mini_overlay.set_monitor_state(self._stage_engine.iem_config.enabled)
        self._mini_overlay.show()
        self.hide()

    def _exit_mini_mode(self) -> None:
        self._mini_overlay.hide()
        self.show()
        self.raise_()
        self.activateWindow()

    def _show_error_banner(self, message: str) -> None:
        self._set_status_message(f"异常：{message}", is_error=True)

    def _set_status_message(self, text: str, is_error: bool) -> None:
        self._status_bar_lbl.setText(text)
        color = COLOR_OFF_PITCH if is_error else COLOR_TEXT_MUTED
        self._status_bar_lbl.setStyleSheet(f"color: {color}; font-size: 11px; background: transparent;")

    @staticmethod
    def _repolish(widget: QWidget) -> None:
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)

    def _on_tick(self) -> None:
        if not self._running:
            return
        self._update_latency_badge()
        snap = self._analyzer.step()
        self._render_snapshot(snap)
        if self._mini_overlay.isVisible():
            self._mini_overlay.update_snapshot(snap)

    def _render_snapshot(self, snap: AnalysisSnapshot) -> None:
        self._pitch_roll.update_snapshot(snap)
        self._arc_tuner.update_snapshot(snap)
        self._wave_scope.update_snapshot(snap)
        self._chroma_bar.update_key(snap.key_estimate)
        self._music_meter.set_level(snap.music_level)
        self._mic_meter.set_level(snap.mic_level)

        m_prefix = "原唱" if snap.compare_mode == CompareSourceMode.VOCAL_ISOLATED else "音乐"
        m_hz = f"{snap.music_pitch.frequency_hz:.0f}Hz" if snap.music_pitch else "--"
        v_prefix = "乐器" if snap.work_mode == WorkMode.INSTRUMENT else "人声"
        v_hz = f"{snap.vocal_pitch.frequency_hz:.1f}Hz" if (snap.vocal_pitch and snap.vocal_state == VocalState.SINGING) else "--"
        self._scope_music_lbl.setText(f"● {m_prefix} {m_hz}")
        mic_lbl_col = COLOR_SPEAKING if snap.vocal_state == VocalState.SPEAKING else COLOR_ON_PITCH
        self._scope_mic_lbl.setText(f"● {v_prefix} {v_hz}")
        self._scope_mic_lbl.setStyleSheet(
            f"font-family: {MONO_FONT}; font-size: 11px; font-weight: 600; color: {mic_lbl_col}; background: transparent;"
        )

        if snap.accuracy_score is not None:
            sc = snap.accuracy_score
            sc_col = COLOR_ON_PITCH if sc >= 80 else (COLOR_KEY_GOLD if sc >= 60 else COLOR_OFF_PITCH)
            self._score_pill.setText(f"准度 {sc:.0f}%")
            self._score_pill.setStyleSheet(
                f"font-family: {MONO_FONT}; padding: 0px 10px; border-radius: 10px; "
                f"font-size: 11px; font-weight: 700; background-color: {COLOR_SURFACE_ALT}; "
                f"border: 1px solid {sc_col}; color: {sc_col};"
            )
        else:
            self._score_pill.setText("准度 --")

        # 右下模块数据更新（跟唱 / 清唱 vs 乐器琴弦高亮）
        if snap.work_mode == WorkMode.INSTRUMENT:
            active_idx = snap.active_string_index
            if active_idx != self._last_highlighted_string:
                self._last_highlighted_string = active_idx
                for i, btn in enumerate(self._string_buttons):
                    btn.setObjectName("StringBtnActive" if (active_idx is not None and i == active_idx) else "StringBtn")
                    self._repolish(btn)
        elif snap.work_mode == WorkMode.A_CAPPELLA:
            if snap.key_estimate is not None:
                self._key_lbl.setText(snap.key_estimate.label_zh)
            else:
                self._key_lbl.setText("十二平均律")
            if snap.drift_cents is not None:
                drift = snap.drift_cents
                tag = "稳" if abs(drift) <= 10 else ("偏高趋势" if drift > 0 else "掉调趋势")
                self._key_conf_lbl.setText(f"整体漂移 {drift:+.0f}c · {tag}")
            else:
                self._key_conf_lbl.setText("等待清唱")
        else:
            if snap.key_estimate is not None:
                ke = snap.key_estimate
                self._key_lbl.setText(ke.label_zh)
                self._key_conf_lbl.setText(f"置信 {ke.confidence * 100:.0f}%")
            else:
                self._key_lbl.setText("听辨调性...")
                self._key_conf_lbl.setText("播放 2 秒锁定")

        if snap.in_key is True:
            self._in_key_pill.setText("调内 ✓")
            self._in_key_pill.setStyleSheet(
                f"padding: 0px 9px; border-radius: 10px; font-weight: 600; font-size: 11px; "
                f"background-color: #132B23; border: 1px solid {COLOR_ON_PITCH}; color: #A7F3D0;"
            )
        elif snap.in_key is False:
            self._in_key_pill.setText("调外 ✗")
            self._in_key_pill.setStyleSheet(
                f"padding: 0px 9px; border-radius: 10px; font-weight: 600; font-size: 11px; "
                f"background-color: #31151B; border: 1px solid {COLOR_OFF_PITCH}; color: #FDA4AF;"
            )
        else:
            self._in_key_pill.setText("等待比对")
            self._in_key_pill.setStyleSheet(
                f"padding: 0px 9px; border-radius: 10px; font-weight: 600; font-size: 11px; "
                f"background-color: {COLOR_SURFACE_ALT}; border: 1px solid {COLOR_BORDER}; color: {COLOR_TEXT_MUTED};"
            )

        if snap.work_mode == WorkMode.INSTRUMENT:
            if snap.vocal_pitch is not None:
                self._vocal_state_pill.setText("● 检测到乐音")
                self._vocal_state_pill.setStyleSheet(
                    f"padding: 0px 10px; border-radius: 10px; font-weight: 600; font-size: 11px; "
                    f"background-color: #132B23; border: 1px solid {COLOR_ON_PITCH}; color: #A7F3D0;"
                )
            else:
                self._vocal_state_pill.setText("○ 等待弹奏")
                self._vocal_state_pill.setStyleSheet(
                    f"padding: 0px 10px; border-radius: 10px; font-weight: 600; font-size: 11px; "
                    f"background-color: {COLOR_SURFACE_ALT}; border: 1px solid {COLOR_BORDER}; color: {COLOR_TEXT_MUTED};"
                )
        elif snap.vocal_state == VocalState.SINGING:
            self._vocal_state_pill.setText("● 正在唱歌")
            self._vocal_state_pill.setStyleSheet(
                f"padding: 0px 10px; border-radius: 10px; font-weight: 600; font-size: 11px; "
                f"background-color: #132B23; border: 1px solid {COLOR_ON_PITCH}; color: #A7F3D0;"
            )
        elif snap.vocal_state == VocalState.SPEAKING:
            self._vocal_state_pill.setText("● 正在说话")
            self._vocal_state_pill.setStyleSheet(
                f"padding: 0px 10px; border-radius: 10px; font-weight: 600; font-size: 11px; "
                f"background-color: #251B3D; border: 1px solid {COLOR_SPEAKING}; color: #DDD6FE;"
            )
        else:
            self._vocal_state_pill.setText("○ 静音")
            self._vocal_state_pill.setStyleSheet(
                f"padding: 0px 10px; border-radius: 10px; font-weight: 600; font-size: 11px; "
                f"background-color: {COLOR_SURFACE_ALT}; border: 1px solid {COLOR_BORDER}; color: {COLOR_TEXT_MUTED};"
            )

    def closeEvent(self, event: QCloseEvent) -> None:
        self._save_settings()
        self._ui_timer.stop()
        self._proc_timer.stop()
        self._stop_engines()
        self._mini_overlay.hide()
        self._mini_overlay.close()
        event.accept()
