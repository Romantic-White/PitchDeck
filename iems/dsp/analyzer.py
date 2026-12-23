"""统一实时声学分析器：支持跟唱比对 / 清唱练音 / 乐器调音三大专业体系。"""

from __future__ import annotations

from collections import deque
import threading
import time
from typing import Optional

import numpy as np

from iems.dsp.key_detector import KeyDetector
from iems.dsp.pitch import (
    detect_instrument_pitch,
    detect_music_pitch,
    detect_vocal_pitch,
    make_pitch_estimate,
    midi_to_freq,
    midi_to_note_name,
)
from iems.dsp.vocal_fx import extract_isolated_vocal_frame
from iems.models import (
    AnalysisSnapshot,
    CompareSourceMode,
    INSTRUMENT_PRESETS,
    InstrumentPreset,
    KeyEstimate,
    PitchEstimate,
    PitchTrailPoint,
    PitchVerdict,
    VocalState,
    WorkMode,
)


TRAIL_WINDOW_SECONDS = 8.0
SCORE_WINDOW_SECONDS = 15.0
ON_PITCH_CENTS = 35.0
SLIGHT_OFF_CENTS = 85.0
ACAPPELLA_ON_CENTS = 20.0
ACAPPELLA_SLIGHT_CENTS = 45.0
INSTRUMENT_ON_CENTS = 5.0
INSTRUMENT_SLIGHT_CENTS = 15.0


class _AudioRingBuffer:
    """线程安全的固定长度浮点环形缓冲（支持 1 声道或 2 声道立体声）。"""

    def __init__(self, capacity: int, channels: int = 1) -> None:
        self._channels = channels
        self._cap = capacity
        shape = (capacity, channels) if channels > 1 else (capacity,)
        self._buf = np.zeros(shape, dtype=np.float32)
        self._write_pos = 0
        self._filled = 0
        self._sample_rate = 48000
        self._last_push_time = 0.0
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._buf.fill(0.0)
            self._write_pos = 0
            self._filled = 0
            self._last_push_time = 0.0

    def push(self, samples: np.ndarray, sample_rate: int) -> None:
        if len(samples) == 0:
            return
        if self._channels == 1:
            arr = samples.astype(np.float32, copy=False).ravel()
        else:
            arr = samples.astype(np.float32, copy=False)
            if arr.ndim == 1:
                arr = np.column_stack((arr, arr))
            elif arr.shape[1] != 2:
                arr = arr[:, :2]

        n = len(arr)
        now = time.monotonic()
        with self._lock:
            self._sample_rate = sample_rate
            self._last_push_time = now
            if n >= self._cap:
                self._buf[:] = arr[-self._cap :]
                self._write_pos = 0
                self._filled = self._cap
                return
            end = self._write_pos + n
            if end <= self._cap:
                self._buf[self._write_pos : end] = arr
            else:
                first = self._cap - self._write_pos
                self._buf[self._write_pos :] = arr[:first]
                self._buf[: n - first] = arr[first:]
            self._write_pos = end % self._cap
            self._filled = min(self._cap, self._filled + n)

    def read_latest(self, count: int, max_age_s: float = 0.35) -> tuple[Optional[np.ndarray], int]:
        now = time.monotonic()
        with self._lock:
            if self._filled < count or (now - self._last_push_time) > max_age_s:
                return None, self._sample_rate
            start = (self._write_pos - count) % self._cap
            if start < self._write_pos:
                out = self._buf[start : self._write_pos].copy()
            else:
                out = np.concatenate((self._buf[start:], self._buf[: self._write_pos]))
            return out, self._sample_rate


def _rms_to_meter(frame: Optional[np.ndarray]) -> float:
    if frame is None or len(frame) == 0:
        return 0.0
    rms = float(np.sqrt(np.mean(frame.astype(np.float64) ** 2) + 1e-12))
    db = 20.0 * np.log10(max(rms, 1e-6))
    return float(max(0.0, min(1.0, (db + 54.0) / 54.0)))


def _downsample_wave(frame: Optional[np.ndarray], points: int = 84) -> tuple[float, ...]:
    if frame is None or len(frame) < points:
        return (0.0,) * points
    seg = frame[-2048:] if len(frame) >= 2048 else frame
    stride = max(1, len(seg) // points)
    trimmed = seg[: stride * points].reshape(points, stride)
    idx = np.argmax(np.abs(trimmed), axis=1)
    peaks = trimmed[np.arange(points), idx]
    return tuple(float(max(-1.0, min(1.0, v))) for v in peaks)


def _smooth_pitch(
    raw: Optional[PitchEstimate],
    history: deque[float],
    min_confidence: float,
    a4_hz: float = 440.0,
) -> Optional[PitchEstimate]:
    if raw is None or raw.confidence < min_confidence:
        if history:
            history.popleft()
        return None
    history.append(raw.frequency_hz)
    median_hz = float(np.median(np.array(history, dtype=np.float64)))
    return make_pitch_estimate(median_hz, raw.confidence, a4_hz=a4_hz)


def _fold_octave_diff(diff_semitones: float) -> float:
    return ((diff_semitones + 6.0) % 12.0) - 6.0


def _build_locked_key_estimate(root_pc: int, mode: str, pc_counts: np.ndarray) -> KeyEstimate:
    """将用户清唱锁定的调性构造为 KeyEstimate，并叠加真实唱到的 12 音分布用于光谱展示。"""
    max_v = float(np.max(pc_counts))
    chroma = tuple(float(v / max_v) if max_v > 1e-6 else 0.0 for v in pc_counts)
    return KeyEstimate(root_pc=root_pc, mode=mode, confidence=1.0, chroma=chroma)


class RealtimeAnalyzer:
    """支持跟唱比对、清唱练音与乐器调音三大模式的实时分析引擎。"""

    def __init__(self) -> None:
        self._music_ring = _AudioRingBuffer(capacity=16384, channels=2)
        self._mic_ring = _AudioRingBuffer(capacity=16384, channels=1)
        self._key_detector = KeyDetector()

        self._music_midi_hist: deque[float] = deque(maxlen=5)
        self._last_music_midi: Optional[float] = None
        self._last_music_est: Optional[PitchEstimate] = None
        self._pending_music_jump: Optional[PitchEstimate] = None
        self._music_hold_frames = 0
        self._music_silent_frames = 0
        self._vocal_pitch_hist: deque[float] = deque(maxlen=4)
        self._vocal_activity_hist: deque[tuple[float, bool, Optional[float], float]] = deque(maxlen=14)
        self._trail: deque[PitchTrailPoint] = deque(maxlen=320)
        self._score_events: deque[tuple[float, float]] = deque(maxlen=500)
        self._drift_events: deque[tuple[float, float]] = deque(maxlen=500)
        self._solo_pc_accum = np.zeros(12, dtype=np.float64)

        self._step_counter = 0
        self._vocal_state = VocalState.SILENT
        self._music_level_smooth = 0.0
        self._mic_level_smooth = 0.0

        # 用户可配置声学参数
        self.work_mode: WorkMode = WorkMode.FOLLOW_MUSIC
        self.compare_mode: CompareSourceMode = CompareSourceMode.DIRECT_MUSIC
        self.octave_tolerant: bool = True
        self.mic_activity_threshold: float = 0.010
        self.a4_hz: float = 440.0
        self.locked_key: Optional[tuple[int, str]] = None  # 清唱锁定调性，None 表示自由半音阶
        self.instrument_preset: InstrumentPreset = INSTRUMENT_PRESETS[0]

    def push_music(self, samples: np.ndarray, sample_rate: int) -> None:
        self._music_ring.push(samples, sample_rate)

    def push_mic(self, samples: np.ndarray, sample_rate: int) -> None:
        self._mic_ring.push(samples, sample_rate)

    def reset_key(self) -> None:
        self._key_detector.reset()
        self._solo_pc_accum.fill(0.0)
        self._drift_events.clear()
        self._score_events.clear()

    def _reset_music_tracker(self) -> None:
        self._music_midi_hist.clear()
        self._last_music_midi = None
        self._last_music_est = None
        self._pending_music_jump = None
        self._music_hold_frames = 0
        self._music_silent_frames = 0

    def clear_all(self) -> None:
        self._music_ring.clear()
        self._mic_ring.clear()
        self._key_detector.reset()
        self._reset_music_tracker()
        self._vocal_pitch_hist.clear()
        self._vocal_activity_hist.clear()
        self._trail.clear()
        self._score_events.clear()
        self._drift_events.clear()
        self._solo_pc_accum.fill(0.0)
        self._vocal_state = VocalState.SILENT
        self._music_level_smooth = 0.0
        self._mic_level_smooth = 0.0

    def step(self) -> AnalysisSnapshot:
        now = time.monotonic()
        self._step_counter += 1
        wmode = self.work_mode
        a4 = self.a4_hz

        # 乐器模式需 4096 点长窗以准确覆盖低至 38Hz 的贝斯/大提琴基频
        mic_win = 4096 if wmode == WorkMode.INSTRUMENT else 2048
        mic_frame, mic_sr = self._mic_ring.read_latest(mic_win)
        raw_mic_lvl = _rms_to_meter(mic_frame[-1024:] if mic_frame is not None else None)
        self._mic_level_smooth = (
            raw_mic_lvl if raw_mic_lvl > self._mic_level_smooth else self._mic_level_smooth * 0.80
        )

        mic_rms = 0.0
        if mic_frame is not None:
            centered = mic_frame - np.mean(mic_frame)
            mic_rms = float(np.sqrt(np.mean(centered.astype(np.float64) ** 2) + 1e-12))

        if wmode == WorkMode.INSTRUMENT:
            return self._step_instrument(now, mic_frame, mic_sr, mic_rms, a4)
        if wmode == WorkMode.A_CAPPELLA:
            return self._step_acappella(now, mic_frame, mic_sr, mic_rms, a4)
        return self._step_follow_music(now, mic_frame, mic_sr, mic_rms, a4)

    def _step_follow_music(
        self,
        now: float,
        mic_frame: Optional[np.ndarray],
        mic_sr: int,
        mic_rms: float,
        a4: float,
    ) -> AnalysisSnapshot:
        cmode = self.compare_mode
        music_stereo, music_sr = self._music_ring.read_latest(4096)
        music_mono: Optional[np.ndarray] = None
        if music_stereo is not None:
            music_mono = (0.5 * (music_stereo[:, 0] + music_stereo[:, 1])).astype(np.float32, copy=False)

        raw_music_lvl = _rms_to_meter(music_mono[-1024:] if music_mono is not None else None)
        self._music_level_smooth = (
            raw_music_lvl if raw_music_lvl > self._music_level_smooth else self._music_level_smooth * 0.82
        )

        if self._step_counter % 4 == 0:
            music_long, music_long_sr = self._music_ring.read_latest(8192)
            if music_long is not None:
                if cmode == CompareSourceMode.ACCOMPANIMENT_KEY:
                    side_acc = (0.5 * (music_long[:, 0] - music_long[:, 1])).astype(np.float32)
                    full_mid = (0.5 * (music_long[:, 0] + music_long[:, 1])).astype(np.float32)
                    key_src = side_acc if float(np.mean(side_acc * side_acc)) > 1e-5 else full_mid
                else:
                    key_src = (0.5 * (music_long[:, 0] + music_long[:, 1])).astype(np.float32)
                self._key_detector.update(key_src, music_long_sr, now)
        key_est: Optional[KeyEstimate] = self._key_detector.current_estimate

        music_pitch: Optional[PitchEstimate] = None
        scope_music_wave_src = music_mono
        if music_stereo is not None and music_mono is not None:
            music_rms = float(np.sqrt(np.mean(music_mono.astype(np.float64) ** 2) + 1e-12))
            music_active = music_rms >= 0.004
            if cmode == CompareSourceMode.VOCAL_ISOLATED:
                isolated = extract_isolated_vocal_frame(music_stereo[:, 0], music_stereo[:, 1], music_sr)
                scope_music_wave_src = isolated
                raw_mp = detect_vocal_pitch(
                    isolated[-2048:], music_sr, rms_threshold=0.004, yin_threshold=0.22, a4_hz=a4
                )
                if raw_mp is None or (
                    self._last_music_midi is not None
                    and abs(raw_mp.midi - self._last_music_midi) > 7.5
                ):
                    alt_mp = detect_music_pitch(
                        isolated,
                        music_sr,
                        rms_threshold=0.004,
                        prev_midi=self._last_music_midi,
                        a4_hz=a4,
                    )
                    if alt_mp is not None and (
                        raw_mp is None
                        or (
                            self._last_music_midi is not None
                            and abs(alt_mp.midi - self._last_music_midi)
                            < abs(raw_mp.midi - self._last_music_midi)
                        )
                    ):
                        raw_mp = alt_mp
                music_pitch = self._track_music_pitch(raw_mp, music_active, min_confidence=0.24, a4_hz=a4)
            elif cmode == CompareSourceMode.DIRECT_MUSIC:
                raw_mp = detect_music_pitch(
                    music_mono,
                    music_sr,
                    prev_midi=self._last_music_midi,
                    a4_hz=a4,
                )
                music_pitch = self._track_music_pitch(raw_mp, music_active, min_confidence=0.18, a4_hz=a4)
            else:
                self._reset_music_tracker()
        else:
            self._reset_music_tracker()

        mic_active = mic_rms >= self.mic_activity_threshold
        raw_vp = (
            detect_vocal_pitch(mic_frame, mic_sr, rms_threshold=self.mic_activity_threshold, a4_hz=a4)
            if mic_frame is not None and mic_active
            else None
        )
        vocal_pitch = _smooth_pitch(raw_vp, self._vocal_pitch_hist, min_confidence=0.68, a4_hz=a4)
        self._vocal_activity_hist.append((now, mic_active, vocal_pitch.midi if vocal_pitch else None, vocal_pitch.confidence if vocal_pitch else 0.0))
        self._vocal_state = self._classify_vocal_state(mic_active)

        in_key, diff_cents, verdict, feedback = self._compare_follow(vocal_pitch, music_pitch, key_est, self._vocal_state)
        accuracy = self._record_score(now, self._vocal_state == VocalState.SINGING, verdict, diff_cents, ON_PITCH_CENTS)

        self._append_trail(
            now,
            music_midi=music_pitch.midi if music_pitch else None,
            vocal_midi=vocal_pitch.midi if (vocal_pitch and self._vocal_state == VocalState.SINGING) else None,
            verdict=verdict,
        )

        return AnalysisSnapshot(
            timestamp=now,
            music_level=self._music_level_smooth,
            mic_level=self._mic_level_smooth,
            vocal_state=self._vocal_state,
            music_pitch=music_pitch,
            vocal_pitch=vocal_pitch,
            key_estimate=key_est,
            in_key=in_key,
            diff_cents=diff_cents,
            verdict=verdict,
            accuracy_score=accuracy,
            feedback_text=feedback,
            trail=tuple(self._trail),
            music_wave=_downsample_wave(scope_music_wave_src),
            mic_wave=_downsample_wave(mic_frame),
            compare_mode=cmode,
            work_mode=WorkMode.FOLLOW_MUSIC,
            target_note_label=music_pitch.note_name if music_pitch else None,
        )

    def _step_acappella(
        self,
        now: float,
        mic_frame: Optional[np.ndarray],
        mic_sr: int,
        mic_rms: float,
        a4: float,
    ) -> AnalysisSnapshot:
        """清唱模式（参考 Tunable / Vocal Pitch Monitor）：自由十二平均律或锁定调性 + 整体音准漂移追踪。"""
        self._music_level_smooth *= 0.8
        mic_active = mic_rms >= self.mic_activity_threshold
        raw_vp = (
            detect_vocal_pitch(mic_frame, mic_sr, rms_threshold=self.mic_activity_threshold, a4_hz=a4)
            if mic_frame is not None and mic_active
            else None
        )
        vocal_pitch = _smooth_pitch(raw_vp, self._vocal_pitch_hist, min_confidence=0.66, a4_hz=a4)
        self._vocal_activity_hist.append((now, mic_active, vocal_pitch.midi if vocal_pitch else None, vocal_pitch.confidence if vocal_pitch else 0.0))
        self._vocal_state = self._classify_vocal_state(mic_active)

        key_est: Optional[KeyEstimate] = None
        if self.locked_key is not None:
            key_est = _build_locked_key_estimate(self.locked_key[0], self.locked_key[1], self._solo_pc_accum)

        in_key: Optional[bool] = None
        diff_cents: Optional[float] = None
        verdict = PitchVerdict.IDLE
        feedback = "等待清唱开口..."
        target_midi: Optional[float] = None
        target_label: Optional[str] = None

        if self._vocal_state == VocalState.SPEAKING:
            feedback = "检测到说话声（实时耳返中）"
        elif self._vocal_state == VocalState.SINGING and vocal_pitch is not None:
            nearest_midi = int(round(vocal_pitch.midi))
            pc = nearest_midi % 12
            self._solo_pc_accum *= 0.992
            self._solo_pc_accum[pc] += 1.0
            if self.locked_key is not None:
                key_est = _build_locked_key_estimate(self.locked_key[0], self.locked_key[1], self._solo_pc_accum)

            target_midi = float(nearest_midi)
            target_label = midi_to_note_name(target_midi)
            diff_cents = vocal_pitch.cents_off_nearest
            abs_c = abs(diff_cents)

            if key_est is not None:
                in_key = pc in key_est.scale_pcs
                if not in_key:
                    verdict = PitchVerdict.OUT_OF_KEY
                    feedback = f"唱到 {key_est.label_zh} 调外音 ({target_label})"
                elif abs_c <= ACAPPELLA_ON_CENTS:
                    verdict = PitchVerdict.ON_PITCH
                    feedback = f"{target_label} 调内精准 ({diff_cents:+.0f} 音分)"
                elif abs_c <= ACAPPELLA_SLIGHT_CENTS:
                    verdict = PitchVerdict.SLIGHT_SHARP if diff_cents > 0 else PitchVerdict.SLIGHT_FLAT
                    feedback = f"{target_label} 略偏{'高 ↑' if diff_cents > 0 else '低 ↓'} ({diff_cents:+.0f} 音分)"
                else:
                    verdict = PitchVerdict.SHARP if diff_cents > 0 else PitchVerdict.FLAT
                    feedback = f"{target_label} 偏{'高 ↑↑' if diff_cents > 0 else '低 ↓↓'} ({diff_cents:+.0f} 音分)"
            else:
                if abs_c <= ACAPPELLA_ON_CENTS:
                    verdict = PitchVerdict.ON_PITCH
                    feedback = f"稳音精准 · {target_label} ({diff_cents:+.0f} 音分)"
                elif abs_c <= ACAPPELLA_SLIGHT_CENTS:
                    verdict = PitchVerdict.SLIGHT_SHARP if diff_cents > 0 else PitchVerdict.SLIGHT_FLAT
                    feedback = f"{target_label} 略偏{'高 ↑' if diff_cents > 0 else '低 ↓'} ({diff_cents:+.0f} 音分)"
                else:
                    verdict = PitchVerdict.SHARP if diff_cents > 0 else PitchVerdict.FLAT
                    feedback = f"{target_label} 偏{'高 ↑↑' if diff_cents > 0 else '低 ↓↓'} ({diff_cents:+.0f} 音分)"

            if verdict != PitchVerdict.OUT_OF_KEY:
                self._drift_events.append((now, diff_cents))

        while self._drift_events and (now - self._drift_events[0][0]) > SCORE_WINDOW_SECONDS:
            self._drift_events.popleft()
        drift_cents = float(np.mean([d for _, d in self._drift_events])) if len(self._drift_events) >= 6 else None
        accuracy = self._record_score(now, self._vocal_state == VocalState.SINGING, verdict, diff_cents, ACAPPELLA_ON_CENTS)

        self._append_trail(
            now,
            music_midi=target_midi,
            vocal_midi=vocal_pitch.midi if (vocal_pitch and self._vocal_state == VocalState.SINGING) else None,
            verdict=verdict,
        )

        return AnalysisSnapshot(
            timestamp=now,
            music_level=0.0,
            mic_level=self._mic_level_smooth,
            vocal_state=self._vocal_state,
            music_pitch=None,
            vocal_pitch=vocal_pitch,
            key_estimate=key_est,
            in_key=in_key,
            diff_cents=diff_cents,
            verdict=verdict,
            accuracy_score=accuracy,
            feedback_text=feedback,
            trail=tuple(self._trail),
            music_wave=(),
            mic_wave=_downsample_wave(mic_frame),
            compare_mode=self.compare_mode,
            work_mode=WorkMode.A_CAPPELLA,
            target_note_label=target_label,
            drift_cents=drift_cents,
        )

    def _step_instrument(
        self,
        now: float,
        mic_frame: Optional[np.ndarray],
        mic_sr: int,
        mic_rms: float,
        a4: float,
    ) -> AnalysisSnapshot:
        """乐器调音/弹奏模式（参考 Peterson / GuitarTuna / Boss TU-3）：38~2200Hz 宽频快速锁音与 ±5c 精密校音。"""
        self._music_level_smooth *= 0.8
        gate = max(0.004, self.mic_activity_threshold * 0.6)
        active = mic_rms >= gate
        raw_p = (
            detect_instrument_pitch(mic_frame, mic_sr, rms_threshold=gate, a4_hz=a4)
            if mic_frame is not None and active
            else None
        )
        # 乐器拨弦起音短，使用 3 帧短中值滤波既敏捷又稳定
        inst_pitch = _smooth_pitch(raw_p, self._vocal_pitch_hist, min_confidence=0.65, a4_hz=a4)
        self._vocal_state = VocalState.SINGING if inst_pitch is not None else VocalState.SILENT

        diff_cents: Optional[float] = None
        verdict = PitchVerdict.IDLE
        feedback = "请弹奏单音或拨动琴弦..."
        target_midi: Optional[float] = None
        target_label: Optional[str] = None
        active_str_idx: Optional[int] = None

        if inst_pitch is not None:
            preset = self.instrument_preset
            if preset.string_midis:
                # 锁定最接近的琴弦目标
                dists = [abs(inst_pitch.midi - float(m)) for m in preset.string_midis]
                best_idx = int(np.argmin(dists))
                active_str_idx = best_idx
                target_midi = float(preset.string_midis[best_idx])
                target_label = preset.string_labels[best_idx]
                diff_cents = (inst_pitch.midi - target_midi) * 100.0
            else:
                target_midi = float(round(inst_pitch.midi))
                target_label = midi_to_note_name(target_midi)
                diff_cents = inst_pitch.cents_off_nearest

            abs_c = abs(diff_cents)
            if abs_c <= INSTRUMENT_ON_CENTS:
                verdict = PitchVerdict.ON_PITCH
                feedback = f"音准精准 ✓ ({target_label})"
            elif abs_c <= INSTRUMENT_SLIGHT_CENTS:
                verdict = PitchVerdict.SLIGHT_SHARP if diff_cents > 0 else PitchVerdict.SLIGHT_FLAT
                action = "略高 · 微松 ↓" if diff_cents > 0 else "略低 · 微紧 ↑"
                feedback = f"{target_label} {action}"
            else:
                verdict = PitchVerdict.SHARP if diff_cents > 0 else PitchVerdict.FLAT
                action = "偏高 · 放松 ↓" if diff_cents > 0 else "偏低 · 拧紧 ↑"
                feedback = f"{target_label} {action}"

        accuracy = self._record_score(now, inst_pitch is not None, verdict, diff_cents, INSTRUMENT_ON_CENTS)
        self._append_trail(
            now,
            music_midi=target_midi,
            vocal_midi=inst_pitch.midi if inst_pitch else None,
            verdict=verdict,
        )

        return AnalysisSnapshot(
            timestamp=now,
            music_level=0.0,
            mic_level=self._mic_level_smooth,
            vocal_state=self._vocal_state,
            music_pitch=None,
            vocal_pitch=inst_pitch,
            key_estimate=None,
            in_key=None,
            diff_cents=diff_cents,
            verdict=verdict,
            accuracy_score=accuracy,
            feedback_text=feedback,
            trail=tuple(self._trail),
            music_wave=(),
            mic_wave=_downsample_wave(mic_frame),
            compare_mode=self.compare_mode,
            work_mode=WorkMode.INSTRUMENT,
            target_note_label=target_label,
            active_string_index=active_str_idx,
        )

    def _track_music_pitch(
        self,
        raw: Optional[PitchEstimate],
        music_active: bool,
        min_confidence: float,
        a4_hz: float,
    ) -> Optional[PitchEstimate]:
        """连贯旋律追踪器：过滤单帧大跳/八度毛刺、桥接瞬态断帧并平滑 MIDI 曲线。"""
        if raw is None or raw.confidence < min_confidence:
            self._pending_music_jump = None
            if music_active and self._last_music_est is not None and self._music_hold_frames < 2:
                self._music_hold_frames += 1
                return self._last_music_est
            self._music_silent_frames += 1
            if self._music_midi_hist:
                self._music_midi_hist.popleft()
            if self._music_silent_frames >= 12:
                self._reset_music_tracker()
            return None

        self._music_silent_frames = 0
        prev = self._last_music_midi

        # 大跳防误触（>5.5 半音）：要求连续 2 帧落在相近新音域才确认切段，单帧毛刺直接忽略
        if prev is not None and abs(raw.midi - prev) > 5.5:
            pending = self._pending_music_jump
            if pending is not None and abs(raw.midi - pending.midi) <= 2.5:
                self._music_midi_hist.clear()
                self._music_midi_hist.append(pending.midi)
                self._pending_music_jump = None
                prev = pending.midi
            else:
                self._pending_music_jump = raw
                if self._last_music_est is not None and self._music_hold_frames < 2:
                    self._music_hold_frames += 1
                    return self._last_music_est
                return None
        else:
            self._pending_music_jump = None

        self._music_hold_frames = 0
        self._music_midi_hist.append(raw.midi)
        med_midi = float(np.median(np.array(self._music_midi_hist, dtype=np.float64)))
        if prev is not None and abs(med_midi - prev) <= 4.5:
            smooth_midi = prev * 0.55 + med_midi * 0.45
        else:
            smooth_midi = med_midi

        est = make_pitch_estimate(midi_to_freq(smooth_midi, a4_hz=a4_hz), raw.confidence, a4_hz=a4_hz)
        self._last_music_midi = smooth_midi
        self._last_music_est = est
        return est

    def _record_score(
        self,
        now: float,
        is_active: bool,
        verdict: PitchVerdict,
        diff_cents: Optional[float],
        on_cents: float,
    ) -> Optional[float]:
        if is_active and verdict != PitchVerdict.IDLE:
            if verdict == PitchVerdict.OUT_OF_KEY:
                sc = 25.0
            elif diff_cents is None:
                sc = 75.0
            else:
                abs_c = abs(diff_cents)
                if abs_c <= on_cents:
                    sc = 100.0
                else:
                    sc = max(15.0, 100.0 - (abs_c - on_cents) * 0.85)
            self._score_events.append((now, sc))
        while self._score_events and (now - self._score_events[0][0]) > SCORE_WINDOW_SECONDS:
            self._score_events.popleft()
        return float(np.mean([s for _, s in self._score_events])) if len(self._score_events) >= 5 else None

    def _append_trail(
        self,
        now: float,
        music_midi: Optional[float],
        vocal_midi: Optional[float],
        verdict: PitchVerdict,
    ) -> None:
        self._trail.append(
            PitchTrailPoint(
                timestamp=now,
                music_midi=music_midi,
                vocal_midi=vocal_midi,
                verdict=verdict,
            )
        )
        while self._trail and (now - self._trail[0].timestamp) > TRAIL_WINDOW_SECONDS:
            self._trail.popleft()

    def _classify_vocal_state(self, mic_active_now: bool) -> VocalState:
        recent = list(self._vocal_activity_hist)
        active_frames = [item for item in recent[-6:] if item[1]]
        if not mic_active_now and len(active_frames) <= 1:
            return VocalState.SILENT

        pitched = [item for item in recent[-10:] if item[2] is not None and item[3] >= 0.68]
        if len(pitched) >= 4:
            midis = np.array([item[2] for item in pitched], dtype=np.float64)
            diffs = np.abs(np.diff(midis))
            median_jump = float(np.median(diffs)) if len(diffs) > 0 else 0.0
            if median_jump <= 1.6 and float(np.std(midis)) <= 3.0:
                return VocalState.SINGING

        return VocalState.SPEAKING if (mic_active_now or active_frames) else VocalState.SILENT

    def _compare_follow(
        self,
        vocal_pitch: Optional[PitchEstimate],
        music_pitch: Optional[PitchEstimate],
        key_est: Optional[KeyEstimate],
        vocal_state: VocalState,
    ) -> tuple[Optional[bool], Optional[float], PitchVerdict, str]:
        if vocal_state == VocalState.SILENT:
            return None, None, PitchVerdict.IDLE, "等待人声输入..."

        if vocal_state == VocalState.SPEAKING or vocal_pitch is None:
            return None, None, PitchVerdict.IDLE, "检测到说话声（实时耳返中）"

        vocal_pc = int(round(vocal_pitch.midi)) % 12
        in_key: Optional[bool] = (vocal_pc in key_est.scale_pcs) if key_est is not None else None

        if music_pitch is not None:
            raw_diff = vocal_pitch.midi - music_pitch.midi
            eff_diff = _fold_octave_diff(raw_diff) if self.octave_tolerant else raw_diff
            diff_cents = eff_diff * 100.0
            abs_c = abs(diff_cents)

            if abs_c <= ON_PITCH_CENTS:
                verdict = PitchVerdict.ON_PITCH
                text = f"音准极佳 ({diff_cents:+.0f} 音分)"
            elif abs_c <= SLIGHT_OFF_CENTS:
                verdict = PitchVerdict.SLIGHT_SHARP if diff_cents > 0 else PitchVerdict.SLIGHT_FLAT
                text = f"略偏高 ↑ ({diff_cents:+.0f} 音分)" if diff_cents > 0 else f"略偏低 ↓ ({diff_cents:+.0f} 音分)"
            else:
                if in_key is False:
                    verdict = PitchVerdict.OUT_OF_KEY
                    text = f"跑出调外 ({diff_cents:+.0f} 音分)"
                elif diff_cents > 0:
                    verdict = PitchVerdict.SHARP
                    text = f"偏高 ↑↑ ({diff_cents:+.0f} 音分)"
                else:
                    verdict = PitchVerdict.FLAT
                    text = f"偏低 ↓↓ ({diff_cents:+.0f} 音分)"
            return in_key, diff_cents, verdict, text

        if key_est is not None:
            cents_nearest = vocal_pitch.cents_off_nearest
            if in_key:
                if abs(cents_nearest) <= ON_PITCH_CENTS:
                    return True, cents_nearest, PitchVerdict.ON_PITCH, f"落在 {key_est.label_zh} 调内 · 音准稳"
                if cents_nearest > 0:
                    return True, cents_nearest, PitchVerdict.SLIGHT_SHARP, f"在调内，略偏高 ↑ ({cents_nearest:+.0f} 音分)"
                return True, cents_nearest, PitchVerdict.SLIGHT_FLAT, f"在调内，略偏低 ↓ ({cents_nearest:+.0f} 音分)"
            return False, cents_nearest, PitchVerdict.OUT_OF_KEY, f"偏离 {key_est.label_zh} 音阶 ({vocal_pitch.note_name} 为调外音)"

        cents_nearest = vocal_pitch.cents_off_nearest
        if abs(cents_nearest) <= ON_PITCH_CENTS:
            return None, cents_nearest, PitchVerdict.ON_PITCH, f"清唱参考：{vocal_pitch.note_name} 准 ({cents_nearest:+.0f} 分)"
        verdict = PitchVerdict.SLIGHT_SHARP if cents_nearest > 0 else PitchVerdict.SLIGHT_FLAT
        direction = "偏高 ↑" if cents_nearest > 0 else "偏低 ↓"
        return None, cents_nearest, verdict, f"清唱参考：{vocal_pitch.note_name} {direction} ({cents_nearest:+.0f} 分)"
