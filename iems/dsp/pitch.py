"""音高提取（人声快速 YIN + 混音谐波求和）与音名换算工具。"""

from __future__ import annotations

import math
from typing import Optional

import numpy as np

from iems.models import NOTE_NAMES_SHARP, PitchEstimate


VOCAL_MIN_HZ = 75.0
VOCAL_MAX_HZ = 1100.0
INSTRUMENT_MIN_HZ = 38.0   # 覆盖 4 弦贝斯低音 E1 (41.2Hz) 与大提琴
INSTRUMENT_MAX_HZ = 2200.0 # 覆盖小提琴/长笛/钢琴高音区 C7 (2093Hz)
MUSIC_MIN_HZ = 95.0
MUSIC_MAX_HZ = 950.0


def freq_to_midi(freq_hz: float, a4_hz: float = 440.0) -> float:
    return 69.0 + 12.0 * math.log2(freq_hz / float(a4_hz))


def midi_to_freq(midi_value: float, a4_hz: float = 440.0) -> float:
    return float(a4_hz) * (2.0 ** ((midi_value - 69.0) / 12.0))


def midi_to_note_name(midi_value: float) -> str:
    nearest = int(round(midi_value))
    note = NOTE_NAMES_SHARP[nearest % 12]
    octave = (nearest // 12) - 1
    return f"{note}{octave}"


def make_pitch_estimate(freq_hz: float, confidence: float, a4_hz: float = 440.0) -> PitchEstimate:
    midi = freq_to_midi(freq_hz, a4_hz=a4_hz)
    nearest = round(midi)
    cents_off = (midi - nearest) * 100.0
    return PitchEstimate(
        frequency_hz=freq_hz,
        midi=midi,
        note_name=midi_to_note_name(midi),
        cents_off_nearest=cents_off,
        confidence=max(0.0, min(1.0, confidence)),
    )


def _parabolic_refine(values: np.ndarray, idx: int) -> float:
    """对离散极值点做三点抛物线插值，返回亚采样级精确下标。"""
    if idx <= 0 or idx >= len(values) - 1:
        return float(idx)
    y0 = float(values[idx - 1])
    y1 = float(values[idx])
    y2 = float(values[idx + 1])
    denom = y0 - 2.0 * y1 + y2
    if abs(denom) < 1e-12:
        return float(idx)
    delta = 0.5 * (y0 - y2) / denom
    return float(idx) + max(-0.5, min(0.5, delta))


def detect_vocal_pitch(
    frame: np.ndarray,
    sample_rate: int,
    rms_threshold: float = 0.008,
    yin_threshold: float = 0.18,
    min_hz: float = VOCAL_MIN_HZ,
    max_hz: float = VOCAL_MAX_HZ,
    a4_hz: float = 440.0,
) -> Optional[PitchEstimate]:
    """使用 FFT 加速的 YIN 算法提取人声或单音乐器基频（支持自定义频率范围与 A4 基准校准）。"""
    n = len(frame)
    if n < 512 or sample_rate <= 0:
        return None

    x = frame.astype(np.float64, copy=False)
    x = x - np.mean(x)
    rms = float(np.sqrt(np.mean(x * x)))
    if rms < rms_threshold:
        return None

    w = n // 2
    tau_min = max(2, int(sample_rate / max_hz))
    tau_max = min(w - 2, int(sample_rate / min_hz))
    if tau_max <= tau_min + 2:
        return None

    # FFT 快速计算前 W 点与滑移窗口的互相关 sum_{j=0}^{W-1} x[j] * x[j+tau]
    fft_size = 1 << (n - 1).bit_length()
    if fft_size < n + w:
        fft_size <<= 1
    fft_x = np.fft.rfft(x, n=fft_size)
    fft_prefix = np.fft.rfft(x[:w], n=fft_size)
    corr = np.fft.irfft(fft_x * np.conj(fft_prefix), n=fft_size)[:w]

    # 利用前缀和在 O(N) 内算出各滞后窗口能量
    sq_cumsum = np.empty(n + 1, dtype=np.float64)
    sq_cumsum[0] = 0.0
    np.cumsum(x * x, out=sq_cumsum[1:])
    energy_prefix = sq_cumsum[w]
    energy_shifted = sq_cumsum[w : w + w] - sq_cumsum[:w]

    diff = np.maximum(0.0, energy_prefix + energy_shifted - 2.0 * corr)
    diff[0] = 0.0

    # 累积均值归一化差分函数 (CMNDF)
    cmndf = np.ones(w, dtype=np.float64)
    running_sum = np.cumsum(diff[1:])
    lags = np.arange(1, w, dtype=np.float64)
    nonzero = running_sum > 1e-12
    cmndf[1:] = np.where(nonzero, diff[1:] * lags / np.where(nonzero, running_sum, 1.0), 1.0)

    # 寻找第一个低于阈值的局部谷底（避免误锁八度倍周期）
    search = cmndf[tau_min : tau_max + 1]
    below = np.where(search < yin_threshold)[0]
    if len(below) > 0:
        best_tau = tau_min + int(below[0])
        while best_tau + 1 <= tau_max and cmndf[best_tau + 1] < cmndf[best_tau]:
            best_tau += 1
    else:
        best_tau = tau_min + int(np.argmin(search))
        if cmndf[best_tau] > 0.28:
            return None

    refined_tau = _parabolic_refine(cmndf, best_tau)
    if refined_tau <= 0:
        return None

    freq_hz = sample_rate / refined_tau
    if not (min_hz <= freq_hz <= max_hz):
        return None

    confidence = 1.0 - float(cmndf[best_tau])
    return make_pitch_estimate(freq_hz, confidence, a4_hz=a4_hz)


def detect_instrument_pitch(
    frame: np.ndarray,
    sample_rate: int,
    rms_threshold: float = 0.005,
    a4_hz: float = 440.0,
) -> Optional[PitchEstimate]:
    """针对吉他/贝斯/钢琴/小提琴等乐器的宽频高精度基频提取（38Hz~2200Hz，需 4096 点长窗）。"""
    return detect_vocal_pitch(
        frame=frame,
        sample_rate=sample_rate,
        rms_threshold=rms_threshold,
        yin_threshold=0.14,
        min_hz=INSTRUMENT_MIN_HZ,
        max_hz=INSTRUMENT_MAX_HZ,
        a4_hz=a4_hz,
    )


def detect_music_pitch(
    frame: np.ndarray,
    sample_rate: int,
    rms_threshold: float = 0.005,
    prev_midi: Optional[float] = None,
    a4_hz: float = 440.0,
) -> Optional[PitchEstimate]:
    """从混音音乐帧中提取连贯的主旋律/人声主导音高（带帧间连续性先验与八度防跳）。

    相比逐帧独立盲搜，引入基于上一帧音高的高斯连续性加权，大幅压制八度误跳与
    低音贝斯/鼓点抢镜，让连贯演唱旋律轨迹平顺连续。
    """
    n = len(frame)
    if n < 2048 or sample_rate <= 0:
        return None

    x = frame.astype(np.float64, copy=False)
    x = x - np.mean(x)
    rms = float(np.sqrt(np.mean(x * x)))
    if rms < rms_threshold:
        return None

    window = np.hanning(n)
    fft_size = 8192 if n <= 4096 else (1 << (n - 1).bit_length())
    mag = np.abs(np.fft.rfft(x * window, n=fft_size))
    bin_hz = sample_rate / float(fft_size)

    log_mag = np.log1p(mag * 4.0)

    min_bin = max(2, int(math.floor(MUSIC_MIN_HZ / bin_hz)))
    max_bin = min(len(log_mag) // 5 - 1, int(math.ceil(MUSIC_MAX_HZ / bin_hz)))
    if max_bin <= min_bin + 4:
        return None

    candidate_bins = np.arange(min_bin, max_bin + 1)
    freqs = candidate_bins * bin_hz
    # 人声主旋律核心频段（150Hz~680Hz）加权，减弱低频底鼓/贝斯根音干扰
    vocal_band_weight = np.where(
        freqs < 145.0,
        0.58 + 0.42 * ((freqs - MUSIC_MIN_HZ) / max(1.0, 145.0 - MUSIC_MIN_HZ)),
        np.where(freqs > 700.0, 0.82, 1.0),
    )

    harmonic_weights = (1.0, 0.85, 0.70, 0.50, 0.35)
    raw_score = np.zeros(len(candidate_bins), dtype=np.float64)
    for h_idx, weight in enumerate(harmonic_weights, start=1):
        h_bins = candidate_bins * h_idx
        local_peak = (
            0.25 * log_mag[h_bins - 1]
            + 1.0 * log_mag[h_bins]
            + 0.25 * log_mag[h_bins + 1]
        )
        raw_score += weight * local_peak
    raw_score *= vocal_band_weight

    # 帧间连续性先验：偏向与上一帧相近的旋律线（±4.5 半音内平滑过渡），有效抑制八度乱跳
    if prev_midi is not None:
        cand_midis = 69.0 + 12.0 * np.log2(freqs / float(a4_hz))
        dist = cand_midis - prev_midi
        continuity_boost = 1.0 + 0.32 * np.exp(-0.5 * (dist / 4.0) ** 2)
        score = raw_score * continuity_boost
    else:
        score = raw_score

    peak_pos = int(np.argmax(score))
    raw_peak_val = float(raw_score[peak_pos])
    median_val = float(np.median(raw_score))
    if median_val <= 1e-9:
        return None

    salience = raw_peak_val / median_val
    if salience < 1.32:
        return None

    refined_pos = _parabolic_refine(score, peak_pos)
    freq_hz = (min_bin + refined_pos) * bin_hz
    if not (MUSIC_MIN_HZ <= freq_hz <= MUSIC_MAX_HZ):
        return None

    # 八度防跳纠偏：若与上一帧恰好相差整八度（±12 半音）且原八度位置仍有较强谐波能量，维持原八度
    if prev_midi is not None:
        cur_midi = freq_to_midi(freq_hz, a4_hz=a4_hz)
        for oct_shift in (-12.0, 12.0):
            if abs((cur_midi + oct_shift) - prev_midi) <= 3.0:
                alt_hz = freq_hz * (2.0 ** (oct_shift / 12.0))
                if MUSIC_MIN_HZ <= alt_hz <= MUSIC_MAX_HZ:
                    alt_bin = int(round(alt_hz / bin_hz)) - min_bin
                    if 1 <= alt_bin < len(raw_score) - 1:
                        alt_val = float(np.max(raw_score[alt_bin - 1 : alt_bin + 2]))
                        if alt_val >= raw_peak_val * 0.72:
                            freq_hz = alt_hz
                            break

    confidence = min(1.0, max(0.0, (salience - 1.25) / 1.35))
    return make_pitch_estimate(freq_hz, confidence, a4_hz=a4_hz)
