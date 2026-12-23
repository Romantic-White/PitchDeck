"""实时零延迟人声直出噪声门、舞台立体声人声混响与频域原唱分析提取 DSP。"""

from __future__ import annotations

import numpy as np


class VocalChannelProcessor:
    """零延迟麦克风直出前置处理（门限=0 时 100% 纯直通，无任何 FIR/滤波群延迟）。"""

    def __init__(self, sample_rate: int = 48000) -> None:
        self._sr = max(8000, int(sample_rate))
        self.noise_gate_threshold: float = 0.0
        self._gate_gain: float = 1.0

    def reset(self) -> None:
        self._gate_gain = 1.0

    def process(self, mono_in: np.ndarray) -> np.ndarray:
        n = len(mono_in)
        if n == 0:
            return mono_in

        x = mono_in.astype(np.float32, copy=False)
        # 门限关闭（<= 0）时 100% 原样直通，零修改、零相位失真、零额外延迟
        if self.noise_gate_threshold <= 0.0:
            self._gate_gain = 1.0
            return x

        rms = float(np.sqrt(np.mean(x * x) + 1e-12))
        target_gate = 1.0 if rms >= self.noise_gate_threshold else 0.0
        # 3ms 短块下快起慢放，保证起音不丢字、停顿顺滑静音
        coeff = 0.78 if target_gate > self._gate_gain else 0.08
        next_gate = self._gate_gain + coeff * (target_gate - self._gate_gain)

        start_g = self._gate_gain
        self._gate_gain = next_gate
        if abs(next_gate - start_g) > 1e-5:
            env = np.linspace(start_g, next_gate, n, dtype=np.float32)
            return (x * env).astype(np.float32, copy=False)
        if next_gate >= 0.9999:
            return x
        if next_gate <= 1e-5:
            return np.zeros(n, dtype=np.float32)
        return (x * float(next_gate)).astype(np.float32, copy=False)


class _CombFilter:
    """块级向量化低通阻尼梳状滤波器（Freeverb 核心单元）。"""

    def __init__(self, delay_samples: int, damp: float = 0.28) -> None:
        self._delay = max(512, int(delay_samples))
        self._buf = np.zeros(self._delay, dtype=np.float32)
        self._pos = 0
        self._damp = float(damp)
        self._lp_state = 0.0

    def clear(self) -> None:
        self._buf.fill(0.0)
        self._pos = 0
        self._lp_state = 0.0

    def process_block(self, x: np.ndarray, feedback: float) -> np.ndarray:
        n = len(x)
        if n == 0:
            return x
        if n > self._delay:
            out = np.empty(n, dtype=np.float32)
            for start in range(0, n, self._delay):
                end = min(n, start + self._delay)
                out[start:end] = self.process_block(x[start:end], feedback)
            return out

        p = self._pos
        end = p + n
        if end <= self._delay:
            delayed = self._buf[p:end].copy()
        else:
            first = self._delay - p
            delayed = np.concatenate((self._buf[p:], self._buf[: n - first]))

        d = self._damp
        damped = np.empty_like(delayed)
        damped[0] = (1.0 - d) * delayed[0] + d * self._lp_state
        if n > 1:
            damped[1:] = (1.0 - d) * delayed[1:] + d * delayed[:-1]
        self._lp_state = float(damped[-1])

        write_val = x + damped * feedback
        if end <= self._delay:
            self._buf[p:end] = write_val
        else:
            first = self._delay - p
            self._buf[p:] = write_val[:first]
            self._buf[: n - first] = write_val[first:]
        self._pos = end % self._delay
        return delayed


class _AllpassFilter:
    """块级向量化全通扩散器。"""

    def __init__(self, delay_samples: int, gain: float = 0.5) -> None:
        self._delay = max(256, int(delay_samples))
        self._buf = np.zeros(self._delay, dtype=np.float32)
        self._pos = 0
        self._gain = float(gain)

    def clear(self) -> None:
        self._buf.fill(0.0)
        self._pos = 0

    def process_block(self, x: np.ndarray) -> np.ndarray:
        n = len(x)
        if n == 0:
            return x
        if n > self._delay:
            out = np.empty(n, dtype=np.float32)
            for start in range(0, n, self._delay):
                end = min(n, start + self._delay)
                out[start:end] = self.process_block(x[start:end])
            return out

        p = self._pos
        end = p + n
        if end <= self._delay:
            delayed = self._buf[p:end].copy()
        else:
            first = self._delay - p
            delayed = np.concatenate((self._buf[p:], self._buf[: n - first]))

        g = self._gain
        out = delayed - g * x
        write_val = x + g * delayed
        if end <= self._delay:
            self._buf[p:end] = write_val
        else:
            first = self._delay - p
            self._buf[p:] = write_val[:first]
            self._buf[: n - first] = write_val[first:]
        self._pos = end % self._delay
        return out


class StereoReverb:
    """实时舞台立体声大厅人声混响（Freeverb 拓扑：左右微差 4 Comb + 2 Allpass）。"""

    _COMB_BASE = (1217, 1381, 1559, 1747)
    _ALLPASS_BASE = (557, 419)
    _STEREO_SPREAD = 31

    def __init__(self, sample_rate: int = 48000) -> None:
        scale = float(sample_rate) / 48000.0
        self._combs_l = [_CombFilter(int(d * scale), damp=0.30) for d in self._COMB_BASE]
        self._combs_r = [_CombFilter(int((d + self._STEREO_SPREAD) * scale), damp=0.30) for d in self._COMB_BASE]
        self._aps_l = [_AllpassFilter(int(d * scale)) for d in self._ALLPASS_BASE]
        self._aps_r = [_AllpassFilter(int((d + self._STEREO_SPREAD // 2) * scale)) for d in self._ALLPASS_BASE]

    def clear(self) -> None:
        for flt in (*self._combs_l, *self._combs_r, *self._aps_l, *self._aps_r):
            flt.clear()

    def process_mono_to_stereo(self, mono: np.ndarray, wet: float, room_size: float = 0.78) -> np.ndarray:
        n = len(mono)
        if n == 0:
            return np.zeros((0, 2), dtype=np.float32)

        wet_c = max(0.0, min(1.0, float(wet)))
        if wet_c <= 1e-4:
            return np.column_stack((mono, mono))

        fb = max(0.35, min(0.91, float(room_size)))
        drive = mono * 0.28

        acc_l = np.zeros(n, dtype=np.float32)
        acc_r = np.zeros(n, dtype=np.float32)
        for cl, cr in zip(self._combs_l, self._combs_r):
            acc_l += cl.process_block(drive, fb)
            acc_r += cr.process_block(drive, fb)

        for al, ar in zip(self._aps_l, self._aps_r):
            acc_l = al.process_block(acc_l)
            acc_r = ar.process_block(acc_r)

        dry = 1.0 - 0.25 * wet_c
        out_l = dry * mono + wet_c * acc_l
        out_r = dry * mono + wet_c * acc_r
        return np.column_stack((out_l, out_r)).astype(np.float32, copy=False)


def extract_isolated_vocal_frame(
    left: np.ndarray,
    right: np.ndarray,
    sample_rate: int,
) -> np.ndarray:
    """基于频域中置声像软掩膜（Wiener Center Mask）剥离伴奏，仅用于只读音高比对分析。"""
    n = min(len(left), len(right))
    if n < 512 or sample_rate <= 0:
        return (0.5 * (left[:n] + right[:n])).astype(np.float32, copy=False)

    l_f = left[:n].astype(np.float64, copy=False)
    r_f = right[:n].astype(np.float64, copy=False)
    mid = 0.5 * (l_f + r_f)
    side = 0.5 * (l_f - r_f)

    side_energy = float(np.mean(side * side))
    mid_energy = float(np.mean(mid * mid)) + 1e-12
    is_stereo = (side_energy / mid_energy) > 1e-4

    window = np.hanning(n)
    spec_m = np.fft.rfft(mid * window)
    freqs = np.fft.rfftfreq(n, d=1.0 / float(sample_rate))

    low_pass = 1.0 / (1.0 + (freqs / 4200.0) ** 4)
    high_pass = 1.0 / (1.0 + (135.0 / np.maximum(freqs, 1.0)) ** 4)
    band_mask = low_pass * high_pass

    if is_stereo:
        spec_s = np.fft.rfft(side * window)
        mag_m2 = np.abs(spec_m) ** 2
        mag_s2 = np.abs(spec_s) ** 2
        center_mask = np.maximum(0.0, (mag_m2 - 1.35 * mag_s2) / (mag_m2 + 1e-12)) ** 0.85
        vocal_spec = spec_m * center_mask * band_mask
    else:
        vocal_spec = spec_m * band_mask

    isolated = np.fft.irfft(vocal_spec, n=n)
    return isolated.astype(np.float32, copy=False)
