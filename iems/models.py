"""跨模块共享的音频路由、双总线混音与声学分析数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


NOTE_NAMES_SHARP = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
MAJOR_SCALE_INTERVALS = (0, 2, 4, 5, 7, 9, 11)
MINOR_SCALE_INTERVALS = (0, 2, 3, 5, 7, 8, 10)


class WorkMode(str, Enum):
    """软件三大核心声学工作场景。"""

    FOLLOW_MUSIC = "follow_music"    # 跟唱比对（监听音乐软件 + 歌声对比）
    A_CAPPELLA = "a_capella"         # 清唱练音（无伴奏音准、调性锁定与音准漂移检测）
    INSTRUMENT = "instrument"        # 乐器调音/弹奏（40~2200Hz 宽频精密校音与琴弦引导）


class AudioSourceMode(str, Enum):
    """音乐监听来源模式。"""

    AUTO_PLAYER = "auto_player"          # 自动追踪当前正在播放的音乐软件
    SPECIFIC_PROCESS = "specific_proc"   # 锁定指定的某个音乐软件或浏览器进程
    SYSTEM = "system"                    # 系统全局播放音频


class CompareSourceMode(str, Enum):
    """歌声与音乐比对时的参考提取模式。"""

    DIRECT_MUSIC = "direct_music"        # 直接按完整音乐主旋律比对
    VOCAL_ISOLATED = "vocal_isolated"    # 频域剥离伴奏，专注追踪原唱人声比对
    ACCOMPANIMENT_KEY = "accomp_key"     # 剥离原唱，仅按歌曲伴奏调性判断调内音准


class VocalState(str, Enum):
    """麦克风发声状态。"""

    SILENT = "silent"
    SPEAKING = "speaking"
    SINGING = "singing"


class PitchVerdict(str, Enum):
    """歌声与音乐比对结论。"""

    IDLE = "idle"
    ON_PITCH = "on_pitch"
    SLIGHT_SHARP = "slight_sharp"
    SHARP = "sharp"
    SLIGHT_FLAT = "slight_flat"
    FLAT = "flat"
    OUT_OF_KEY = "out_of_key"


@dataclass(frozen=True)
class WasapiEndpointInfo:
    """Windows 原生 WASAPI 音频端点描述（含实测硬件最小周期）。"""

    endpoint_id: str
    name: str
    is_capture: bool
    sample_rate: int
    channels: int
    min_period_ms: float
    is_default: bool = False

    @property
    def may_be_bluetooth(self) -> bool:
        """仅识别明确的蓝牙低码率/无线通话端点，避免误判 2.4G USB 游戏耳麦（常带 HEADSET 字样）。"""
        low = self.name.lower()
        if self.sample_rate <= 16000:
            return True
        return any(k in low for k in ("hands-free", "bluetooth", "airpods", "bthhfenum"))


@dataclass
class BusMixConfig:
    """单路输出总线（耳机 IEM 或外放音响 FOH）的实时输出配置。"""

    enabled: bool = True
    vocal_gain: float = 1.0          # 人声增益 0.0 ~ 2.0
    music_gain: float = 0.0          # 原样音乐直出增益 0.0 ~ 1.5（仅用于耳机 IEM）
    reverb_wet: float = 0.0          # 歌手人声混响湿声比例 0.0 ~ 1.0
    reverb_room: float = 0.78        # 混响房间衰减大小 0.40 ~ 0.92


@dataclass(frozen=True)
class EngineTelemetry:
    """底层 WASAPI 引擎实时延迟与运行状态遥测。"""

    capture_period_ms: float = 0.0
    iem_period_ms: float = 0.0
    foh_period_ms: float = 0.0
    foh_active: bool = False

    @property
    def iem_roundtrip_ms(self) -> float:
        if self.capture_period_ms <= 0 or self.iem_period_ms <= 0:
            return 0.0
        return self.capture_period_ms + self.iem_period_ms


@dataclass(frozen=True)
class PitchEstimate:
    """单帧音高估计结果。"""

    frequency_hz: float
    midi: float
    note_name: str
    cents_off_nearest: float
    confidence: float


@dataclass(frozen=True)
class KeyEstimate:
    """歌曲整体调性估计结果。"""

    root_pc: int
    mode: str  # "major" 或 "minor"
    confidence: float
    chroma: tuple[float, ...] = field(default_factory=lambda: (0.0,) * 12)

    @property
    def label_zh(self) -> str:
        mode_zh = "大调" if self.mode == "major" else "小调"
        return f"{NOTE_NAMES_SHARP[self.root_pc]} {mode_zh}"

    @property
    def label_short(self) -> str:
        suffix = "Maj" if self.mode == "major" else "Min"
        return f"{NOTE_NAMES_SHARP[self.root_pc]} {suffix}"

    @property
    def scale_pcs(self) -> frozenset[int]:
        intervals = MAJOR_SCALE_INTERVALS if self.mode == "major" else MINOR_SCALE_INTERVALS
        return frozenset((self.root_pc + iv) % 12 for iv in intervals)

    @property
    def scale_note_names(self) -> tuple[str, ...]:
        intervals = MAJOR_SCALE_INTERVALS if self.mode == "major" else MINOR_SCALE_INTERVALS
        return tuple(NOTE_NAMES_SHARP[(self.root_pc + iv) % 12] for iv in intervals)


@dataclass(frozen=True)
class PitchTrailPoint:
    """用于实时音高卷轴绘制的历史采样点。"""

    timestamp: float
    music_midi: Optional[float]
    vocal_midi: Optional[float]
    verdict: PitchVerdict


@dataclass(frozen=True)
class InstrumentPreset:
    """成熟乐器定弦与音域预设。"""

    preset_id: str
    name: str
    # 目标弦 MIDI 列表（None 表示全音域半音阶自由识别）
    string_midis: tuple[int, ...] = ()
    string_labels: tuple[str, ...] = ()


INSTRUMENT_PRESETS: tuple[InstrumentPreset, ...] = (
    InstrumentPreset("chromatic", "全音域半音阶 (钢琴/管弦/通用)", (), ()),
    InstrumentPreset(
        "guitar_std",
        "吉他 6 弦标准 (EADGBE)",
        (40, 45, 50, 55, 59, 64),
        ("6弦 E2", "5弦 A2", "4弦 D3", "3弦 G3", "2弦 B3", "1弦 E4"),
    ),
    InstrumentPreset(
        "ukulele_std",
        "尤克里里 4 弦 (GCEA)",
        (67, 60, 64, 69),
        ("4弦 G4", "3弦 C4", "2弦 E4", "1弦 A4"),
    ),
    InstrumentPreset(
        "bass_std",
        "贝斯 4 弦 (EADG)",
        (28, 33, 38, 43),
        ("4弦 E1", "3弦 A1", "2弦 D2", "1弦 G2"),
    ),
    InstrumentPreset(
        "violin_std",
        "小提琴 4 弦 (GDAE)",
        (55, 62, 69, 76),
        ("4弦 G3", "3弦 D4", "2弦 A4", "1弦 E5"),
    ),
)


@dataclass(frozen=True)
class AnalysisSnapshot:
    """面向界面渲染的单帧完整状态快照。"""

    timestamp: float
    music_level: float
    mic_level: float
    vocal_state: VocalState
    music_pitch: Optional[PitchEstimate]
    vocal_pitch: Optional[PitchEstimate]
    key_estimate: Optional[KeyEstimate]
    in_key: Optional[bool]
    diff_cents: Optional[float]
    verdict: PitchVerdict
    accuracy_score: Optional[float]
    feedback_text: str
    trail: tuple[PitchTrailPoint, ...]
    music_wave: tuple[float, ...] = field(default_factory=tuple)
    mic_wave: tuple[float, ...] = field(default_factory=tuple)
    compare_mode: CompareSourceMode = CompareSourceMode.DIRECT_MUSIC
    work_mode: WorkMode = WorkMode.FOLLOW_MUSIC
    target_note_label: Optional[str] = None
    drift_cents: Optional[float] = None
    active_string_index: Optional[int] = None
