"""基于 12 维色度特征（Chroma）与 Krumhansl-Schmuckler 模板的歌曲调性（Key）识别器。"""

from __future__ import annotations

import math
from typing import Optional

import numpy as np

from iems.models import KeyEstimate


# Krumhansl-Schmuckler 大小调音阶认知权重模板（从主音 C 起顺次对应 12 个半音）
_MAJOR_PROFILE = np.array(
    [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88],
    dtype=np.float64,
)
_MINOR_PROFILE = np.array(
    [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17],
    dtype=np.float64,
)


def _normalize_profile(vec: np.ndarray) -> np.ndarray:
    centered = vec - np.mean(vec)
    norm = float(np.linalg.norm(centered))
    return centered / norm if norm > 1e-12 else centered


# 预计算 24 个大小调的归一化模板矩阵，运行时仅需一次矩阵乘法
_KEY_TEMPLATES: list[tuple[int, str, np.ndarray]] = []
for _root in range(12):
    _KEY_TEMPLATES.append((_root, "major", _normalize_profile(np.roll(_MAJOR_PROFILE, _root))))
    _KEY_TEMPLATES.append((_root, "minor", _normalize_profile(np.roll(_MINOR_PROFILE, _root))))


class KeyDetector:
    """跨帧平滑估计当前播放歌曲的主调（大调/小调）。"""

    def __init__(self, ema_alpha: float = 0.08, silence_reset_seconds: float = 2.5) -> None:
        self._ema_alpha = ema_alpha
        self._silence_reset_seconds = silence_reset_seconds
        self._accum_chroma = np.zeros(12, dtype=np.float64)
        self._active_frames = 0
        self._last_music_time: Optional[float] = None
        self._cached_bin_map_key: Optional[tuple[int, int]] = None
        self._bin_indices: Optional[np.ndarray] = None
        self._bin_pc_low: Optional[np.ndarray] = None
        self._bin_pc_high: Optional[np.ndarray] = None
        self._bin_w_low: Optional[np.ndarray] = None
        self._bin_w_high: Optional[np.ndarray] = None
        self._last_estimate: Optional[KeyEstimate] = None

    def reset(self) -> None:
        """清空历史累积，在手动切歌或重新校准调性时调用。"""
        self._accum_chroma.fill(0.0)
        self._active_frames = 0
        self._last_music_time = None
        self._last_estimate = None

    @property
    def current_estimate(self) -> Optional[KeyEstimate]:
        return self._last_estimate

    def _ensure_bin_map(self, fft_size: int, sample_rate: int) -> None:
        key = (fft_size, sample_rate)
        if self._cached_bin_map_key == key:
            return

        bin_hz = sample_rate / float(fft_size)
        n_bins = fft_size // 2 + 1
        freqs = np.arange(n_bins, dtype=np.float64) * bin_hz
        # 覆盖 65Hz (C2) ~ 2100Hz (C7) 的和声与旋律主体频段
        valid = np.where((freqs >= 65.0) & (freqs <= 2100.0))[0]
        midi_vals = 69.0 + 12.0 * np.log2(freqs[valid] / 440.0)
        low_midi = np.floor(midi_vals).astype(np.int32)
        frac = midi_vals - low_midi

        # 线性分配到相邻半音，减轻轻微定音偏差（如 A4=442Hz）造成的能量漏失
        self._bin_indices = valid
        self._bin_pc_low = low_midi % 12
        self._bin_pc_high = (low_midi + 1) % 12
        self._bin_w_low = 1.0 - frac
        self._bin_w_high = frac
        self._cached_bin_map_key = key

    def update(self, frame: np.ndarray, sample_rate: int, now: float) -> Optional[KeyEstimate]:
        """用一段音乐帧更新色度分布并返回最新调性估计。"""
        n = len(frame)
        if n < 2048 or sample_rate <= 0:
            return self._last_estimate

        x = frame.astype(np.float64, copy=False)
        x = x - np.mean(x)
        rms = float(np.sqrt(np.mean(x * x)))
        if rms < 0.007:
            return self._last_estimate

        # 如果中间停顿超过阈值（切歌或暂停后播放新歌），大幅衰减旧歌色度
        if self._last_music_time is not None and (now - self._last_music_time) >= self._silence_reset_seconds:
            self._accum_chroma *= 0.12
            self._active_frames = min(self._active_frames, 3)
        self._last_music_time = now

        fft_size = 8192 if n <= 8192 else (1 << (n - 1).bit_length())
        self._ensure_bin_map(fft_size, sample_rate)
        assert self._bin_indices is not None
        assert self._bin_pc_low is not None
        assert self._bin_pc_high is not None
        assert self._bin_w_low is not None
        assert self._bin_w_high is not None

        window = np.hanning(n)
        spec = np.abs(np.fft.rfft(x * window, n=fft_size))
        energy = spec[self._bin_indices] ** 1.5  # 介于幅值与功率之间，避免强鼓/低音淹没和弦

        chroma = np.zeros(12, dtype=np.float64)
        np.add.at(chroma, self._bin_pc_low, energy * self._bin_w_low)
        np.add.at(chroma, self._bin_pc_high, energy * self._bin_w_high)

        total = float(np.sum(chroma))
        if total <= 1e-12:
            return self._last_estimate
        chroma /= total

        if self._active_frames == 0:
            self._accum_chroma[:] = chroma
        else:
            # 初期快速收敛，稳定后用较慢 EMA 抵抗短暂离调或过门噪音
            alpha = max(self._ema_alpha, 1.0 / (self._active_frames + 1))
            self._accum_chroma = (1.0 - alpha) * self._accum_chroma + alpha * chroma
        self._active_frames += 1

        # 累积至少约 8 帧有效和声（约 1 秒）后再给出稳定判断
        if self._active_frames < 8:
            return self._last_estimate

        norm_chroma = _normalize_profile(self._accum_chroma)
        if float(np.linalg.norm(norm_chroma)) < 1e-6:
            return self._last_estimate

        scores: list[tuple[float, int, str]] = []
        for root_pc, mode, template in _KEY_TEMPLATES:
            corr = float(np.dot(norm_chroma, template))
            scores.append((corr, root_pc, mode))
        scores.sort(key=lambda item: item[0], reverse=True)

        best_corr, best_root, best_mode = scores[0]
        second_corr = scores[1][0]
        if best_corr < 0.22:
            return self._last_estimate

        # 综合绝对相关性与第一/第二名区分度折算置信度
        margin = max(0.0, best_corr - second_corr)
        confidence = min(1.0, max(0.0, 0.55 * best_corr + 1.8 * margin))

        max_c = float(np.max(self._accum_chroma))
        display_chroma = tuple(
            float(v / max_c) if max_c > 1e-12 else 0.0 for v in self._accum_chroma
        )
        self._last_estimate = KeyEstimate(
            root_pc=best_root,
            mode=best_mode,
            confidence=confidence,
            chroma=display_chroma,
        )
        return self._last_estimate
