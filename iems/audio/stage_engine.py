"""Windows 原生 WASAPI IAudioClient3 共享低延迟采集与双总线舞台输出引擎。

特点：
- 统一采用 Windows 10/11 原生 IAudioClient3 事件驱动共享模式 + MMCSS Pro Audio 实时调度；
- 实现 1 -> A + B（麦克风直出至耳机耳返与音响混响）与 2 -> B + A（原样无变调音乐直出至非默认总线）；
- 环形缓冲严格保持 1:1 原始播放速度，不做变速重采样，彻底杜绝音乐变音变调。
"""

from __future__ import annotations

import ctypes
from ctypes import (
    POINTER,
    Structure,
    byref,
    c_int32,
    c_int64,
    c_uint16,
    c_uint32,
    c_uint64,
    c_void_p,
    c_wchar_p,
)
import math
import threading
from typing import Callable, Optional

import numpy as np

from iems.audio.wasapi_loopback import (
    AUDCLNT_BUFFERFLAGS_SILENT,
    AUDCLNT_SHAREMODE_SHARED,
    CLSCTX_ALL,
    CLSID_MM_DEVICE_ENUMERATOR,
    COINIT_MULTITHREADED,
    GUID,
    IID_IAUDIO_CAPTURE_CLIENT,
    IID_IMM_DEVICE_ENUMERATOR,
    KSDATAFORMAT_SUBTYPE_IEEE_FLOAT,
    WAVE_FORMAT_EXTENSIBLE,
    WAVE_FORMAT_IEEE_FLOAT,
    WAVE_FORMAT_PCM,
    WAVEFORMATEX,
    WAVEFORMATEXTENSIBLE,
    _check_hr,
    _com_release,
    _vtable_func,
)
from iems.dsp.vocal_fx import StereoReverb, VocalChannelProcessor
from iems.models import BusMixConfig, EngineTelemetry, WasapiEndpointInfo


# --- WASAPI / MMCSS 常量 ---
AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
DEVICE_STATE_ACTIVE = 0x00000001
E_RENDER = 0
E_CAPTURE = 1
E_CONSOLE = 0

IID_IAUDIO_CLIENT3 = GUID.from_str("7ED4EE07-8E67-4CD4-8C1A-2B7A5987AD42")
IID_IAUDIO_RENDER_CLIENT = GUID.from_str("F294ACFC-3146-4483-A7BF-ADDCA7C260E2")
PKEY_DEVICE_FRIENDLY_NAME_FMTID = GUID.from_str("A45C254E-DF1C-4EFD-8020-67D146A850E0")


class _PROPERTYKEY(Structure):
    _fields_ = [("fmtid", GUID), ("pid", c_uint32)]


class _PROPVARIANT_LPWSTR(Structure):
    _fields_ = [
        ("vt", c_uint16),
        ("r1", c_uint16),
        ("r2", c_uint16),
        ("r3", c_uint16),
        ("pwszVal", c_wchar_p),
        ("pad", c_void_p),
    ]


def _enter_pro_audio() -> Optional[int]:
    try:
        avrt = ctypes.WinDLL("avrt")
        set_char = avrt.AvSetMmThreadCharacteristicsW
        set_char.argtypes = [c_wchar_p, POINTER(c_uint32)]
        set_char.restype = c_void_p
        task_idx = c_uint32(0)
        handle = set_char("Pro Audio", byref(task_idx))
        return int(handle) if handle else None
    except Exception:
        return None


def _leave_pro_audio(handle: Optional[int]) -> None:
    if not handle:
        return
    try:
        avrt = ctypes.WinDLL("avrt")
        revert = avrt.AvRevertMmThreadCharacteristics
        revert.argtypes = [c_void_p]
        revert.restype = c_int32
        revert(c_void_p(handle))
    except Exception:
        pass


def _parse_mix_format(wfx_ptr: int) -> tuple[int, int, int, bool]:
    wfx = WAVEFORMATEX.from_address(wfx_ptr)
    sr = int(wfx.nSamplesPerSec)
    ch = int(wfx.nChannels)
    bits = int(wfx.wBitsPerSample)
    if wfx.wFormatTag == WAVE_FORMAT_IEEE_FLOAT:
        is_float = True
    elif wfx.wFormatTag == WAVE_FORMAT_PCM:
        is_float = False
    elif wfx.wFormatTag == WAVE_FORMAT_EXTENSIBLE:
        ext = WAVEFORMATEXTENSIBLE.from_address(wfx_ptr)
        is_float = ext.SubFormat.to_bytes() == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT
    else:
        is_float = True
    return sr, ch, bits, is_float


def _resample_1d(samples: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or len(samples) == 0:
        return samples
    dst_len = max(1, int(round(len(samples) * dst_sr / float(src_sr))))
    x_old = np.linspace(0.0, 1.0, len(samples), endpoint=False, dtype=np.float32)
    x_new = np.linspace(0.0, 1.0, dst_len, endpoint=False, dtype=np.float32)
    return np.interp(x_new, x_old, samples).astype(np.float32)


def _resample_2d(stereo: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or len(stereo) == 0:
        return stereo
    l_rs = _resample_1d(stereo[:, 0], src_sr, dst_sr)
    r_rs = _resample_1d(stereo[:, 1], src_sr, dst_sr)
    return np.column_stack((l_rs, r_rs)).astype(np.float32, copy=False)


def _get_device_friendly_name(device_ptr: c_void_p, fallback: str, ole32) -> str:
    open_ps = _vtable_func(device_ptr, 4, c_int32, c_uint32, POINTER(c_void_p))
    ps = c_void_p()
    if open_ps(device_ptr, 0, byref(ps)) < 0:
        return fallback
    try:
        get_val = _vtable_func(ps, 5, c_int32, POINTER(_PROPERTYKEY), POINTER(_PROPVARIANT_LPWSTR))
        pkey = _PROPERTYKEY(PKEY_DEVICE_FRIENDLY_NAME_FMTID, 14)
        pv = _PROPVARIANT_LPWSTR()
        if get_val(ps, byref(pkey), byref(pv)) >= 0 and pv.vt == 31 and pv.pwszVal:
            name = str(pv.pwszVal)
            ole32.PropVariantClear(byref(pv))
            return name
    finally:
        _com_release(ps)
    return fallback


def list_wasapi_endpoints() -> tuple[list[WasapiEndpointInfo], list[WasapiEndpointInfo]]:
    """枚举本机所有活动的原生 Windows WASAPI 麦克风与播放设备。"""
    ole32 = ctypes.WinDLL("ole32")
    co_init = ole32.CoInitializeEx
    co_init.argtypes = [c_void_p, c_uint32]
    co_init.restype = c_int32
    co_task_free = ole32.CoTaskMemFree
    co_task_free.argtypes = [c_void_p]

    hr_init = co_init(None, COINIT_MULTITHREADED)
    should_uninit = hr_init >= 0

    enum = c_void_p()
    captures: list[WasapiEndpointInfo] = []
    renders: list[WasapiEndpointInfo] = []

    try:
        co_create = ole32.CoCreateInstance
        co_create.argtypes = [POINTER(GUID), c_void_p, c_uint32, POINTER(GUID), POINTER(c_void_p)]
        co_create.restype = c_int32
        _check_hr(
            co_create(
                byref(CLSID_MM_DEVICE_ENUMERATOR),
                None,
                CLSCTX_ALL,
                byref(IID_IMM_DEVICE_ENUMERATOR),
                byref(enum),
            ),
            "创建 IMMDeviceEnumerator",
        )

        get_default = _vtable_func(enum, 4, c_int32, c_uint32, c_uint32, POINTER(c_void_p))
        enum_endpoints = _vtable_func(enum, 3, c_int32, c_uint32, c_uint32, POINTER(c_void_p))

        def _default_id(flow: int) -> Optional[str]:
            dev = c_void_p()
            if get_default(enum, flow, E_CONSOLE, byref(dev)) < 0:
                return None
            try:
                id_ptr = c_void_p()
                if _vtable_func(dev, 5, c_int32, POINTER(c_void_p))(dev, byref(id_ptr)) >= 0:
                    val = ctypes.wstring_at(id_ptr.value)
                    co_task_free(id_ptr)
                    return val
            finally:
                _com_release(dev)
            return None

        def _scan(flow: int, is_capture: bool) -> list[WasapiEndpointInfo]:
            default_id = _default_id(flow)
            coll = c_void_p()
            if enum_endpoints(enum, flow, DEVICE_STATE_ACTIVE, byref(coll)) < 0:
                return []
            items: list[WasapiEndpointInfo] = []
            try:
                cnt = c_uint32(0)
                _vtable_func(coll, 3, c_int32, POINTER(c_uint32))(coll, byref(cnt))
                get_item = _vtable_func(coll, 4, c_int32, c_uint32, POINTER(c_void_p))
                for idx in range(cnt.value):
                    dev = c_void_p()
                    if get_item(coll, idx, byref(dev)) < 0:
                        continue
                    try:
                        id_ptr = c_void_p()
                        if _vtable_func(dev, 5, c_int32, POINTER(c_void_p))(dev, byref(id_ptr)) < 0:
                            continue
                        dev_id = ctypes.wstring_at(id_ptr.value)
                        co_task_free(id_ptr)
                        name = _get_device_friendly_name(dev, dev_id, ole32)

                        sr, ch, min_ms = 48000, (1 if is_capture else 2), 10.0
                        ac3 = c_void_p()
                        act = _vtable_func(dev, 3, c_int32, POINTER(GUID), c_uint32, c_void_p, POINTER(c_void_p))
                        if act(dev, byref(IID_IAUDIO_CLIENT3), CLSCTX_ALL, None, byref(ac3)) >= 0:
                            try:
                                wfx_p = c_void_p()
                                if _vtable_func(ac3, 8, c_int32, POINTER(c_void_p))(ac3, byref(wfx_p)) >= 0:
                                    try:
                                        sr, ch, _, _ = _parse_mix_format(wfx_p.value)
                                        dp, fp, mp, xp = c_uint32(), c_uint32(), c_uint32(), c_uint32()
                                        get_p = _vtable_func(
                                            ac3,
                                            18,
                                            c_int32,
                                            c_void_p,
                                            POINTER(c_uint32),
                                            POINTER(c_uint32),
                                            POINTER(c_uint32),
                                            POINTER(c_uint32),
                                        )
                                        if get_p(ac3, wfx_p, byref(dp), byref(fp), byref(mp), byref(xp)) >= 0 and sr > 0:
                                            min_ms = (mp.value * 1000.0) / float(sr)
                                    finally:
                                        co_task_free(wfx_p)
                            finally:
                                _com_release(ac3)

                        items.append(
                            WasapiEndpointInfo(
                                endpoint_id=dev_id,
                                name=name,
                                is_capture=is_capture,
                                sample_rate=sr,
                                channels=ch,
                                min_period_ms=round(min_ms, 2),
                                is_default=(dev_id == default_id),
                            )
                        )
                    finally:
                        _com_release(dev)
            finally:
                _com_release(coll)
            return items

        captures = _scan(E_CAPTURE, is_capture=True)
        renders = _scan(E_RENDER, is_capture=False)
    finally:
        _com_release(enum)
        if should_uninit:
            ole32.CoUninitialize()

    return captures, renders


def _activate_audio_client3_by_id(endpoint_id: str) -> c_void_p:
    ole32 = ctypes.WinDLL("ole32")
    co_create = ole32.CoCreateInstance
    co_create.argtypes = [POINTER(GUID), c_void_p, c_uint32, POINTER(GUID), POINTER(c_void_p)]
    co_create.restype = c_int32

    enum = c_void_p()
    _check_hr(
        co_create(
            byref(CLSID_MM_DEVICE_ENUMERATOR),
            None,
            CLSCTX_ALL,
            byref(IID_IMM_DEVICE_ENUMERATOR),
            byref(enum),
        ),
        "创建 IMMDeviceEnumerator",
    )

    dev = c_void_p()
    ac3 = c_void_p()
    try:
        get_device = _vtable_func(enum, 5, c_int32, c_wchar_p, POINTER(c_void_p))
        _check_hr(get_device(enum, endpoint_id, byref(dev)), f"打开音频设备({endpoint_id})")

        activate = _vtable_func(dev, 3, c_int32, POINTER(GUID), c_uint32, c_void_p, POINTER(c_void_p))
        _check_hr(
            activate(dev, byref(IID_IAUDIO_CLIENT3), CLSCTX_ALL, None, byref(ac3)),
            "激活 IAudioClient3",
        )
        return ac3
    finally:
        _com_release(dev)
        _com_release(enum)


def _init_shared_client(ac3: c_void_p) -> tuple[int, int, int, bool, int, float]:
    """用 IAudioClient3::InitializeSharedAudioStream 激活共享模式最小引擎周期。"""
    ole32 = ctypes.WinDLL("ole32")
    co_task_free = ole32.CoTaskMemFree
    co_task_free.argtypes = [c_void_p]

    wfx_ptr = c_void_p()
    _check_hr(_vtable_func(ac3, 8, c_int32, POINTER(c_void_p))(ac3, byref(wfx_ptr)), "GetMixFormat")
    try:
        sr, ch, bits, is_float = _parse_mix_format(wfx_ptr.value)
        dp, fp, mp, xp = c_uint32(), c_uint32(), c_uint32(), c_uint32()
        get_period = _vtable_func(
            ac3,
            18,
            c_int32,
            c_void_p,
            POINTER(c_uint32),
            POINTER(c_uint32),
            POINTER(c_uint32),
            POINTER(c_uint32),
        )
        hr_p = get_period(ac3, wfx_ptr, byref(dp), byref(fp), byref(mp), byref(xp))
        period_frames = int(mp.value) if hr_p >= 0 and mp.value > 0 else max(128, sr // 100)

        init_shared = _vtable_func(ac3, 20, c_int32, c_uint32, c_uint32, c_void_p, c_void_p)
        hr_init = init_shared(ac3, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, period_frames, wfx_ptr, None)
        if hr_init < 0:
            init_legacy = _vtable_func(
                ac3, 3, c_int32, c_uint32, c_uint32, c_int64, c_int64, c_void_p, c_void_p
            )
            _check_hr(
                init_legacy(ac3, AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_EVENTCALLBACK, 100_000, 0, wfx_ptr, None),
                "初始化 WASAPI 共享流",
            )
            period_frames = max(128, sr // 100)

        period_ms = (period_frames * 1000.0) / float(sr)
        return sr, ch, bits, is_float, period_frames, period_ms
    finally:
        co_task_free(wfx_ptr)


class _ConstantRateAudioFifo:
    """严格 1:1 定速原样播放环形队列（永不变速重采样，绝不造成音乐变音变调）。

    - 启动预充至 target_lead 防止周期抖动欠载；
    - 极端系统卡顿导致积压超过 max_buffered 时，做一次短交叉淡化追齐到 target_lead，
      平时保持 100% 原始样点逐帧直出；
    - 极端欠载尾部余弦淡出、恢复淡入，避免咔哒脉冲。
    """

    def __init__(self, channels: int, capacity: int, target_lead: int, max_buffered: int) -> None:
        self._channels = channels
        self._cap = max(2048, capacity)
        self._target_lead = max(128, target_lead)
        self._max_buffered = max(self._target_lead + 960, max_buffered)
        shape = (self._cap, channels) if channels > 1 else (self._cap,)
        self._buf = np.zeros(shape, dtype=np.float32)
        self._read = 0
        self._write = 0
        self._count = 0
        self._primed = False
        self._need_fade_in = True
        self._lock = threading.Lock()

    def configure_watermarks(self, target_lead: int, max_buffered: int) -> None:
        with self._lock:
            self._target_lead = max(128, min(self._cap // 2, int(target_lead)))
            self._max_buffered = max(self._target_lead + 960, min(self._cap, int(max_buffered)))

    def clear(self) -> None:
        with self._lock:
            self._read = 0
            self._write = 0
            self._count = 0
            self._primed = False
            self._need_fade_in = True

    def push(self, data: np.ndarray) -> None:
        n = len(data)
        if n == 0:
            return
        with self._lock:
            if n >= self._cap:
                data = data[-self._cap :]
                n = self._cap
                self._read = 0
                self._write = 0
                self._count = 0

            # 若发生极端堆积超过上限，回落到安全目标水线（只在严重卡顿时偶尔触发，平时绝不改动样点）
            if self._count + n > self._max_buffered:
                keep = min(self._count, self._target_lead)
                drop = self._count - keep
                self._read = (self._read + drop) % self._cap
                self._count = keep
                self._need_fade_in = True

            end = self._write + n
            if end <= self._cap:
                self._buf[self._write : end] = data
            else:
                first = self._cap - self._write
                self._buf[self._write :] = data[:first]
                self._buf[: n - first] = data[first:]
            self._write = end % self._cap
            self._count = min(self._cap, self._count + n)

    def _read_raw_locked(self, count: int) -> np.ndarray:
        end = self._read + count
        if end <= self._cap:
            chunk = self._buf[self._read : end].copy()
        else:
            first = self._cap - self._read
            chunk = np.concatenate((self._buf[self._read :], self._buf[: count - first]))
        self._read = end % self._cap
        self._count -= count
        return chunk

    def pop(self, frames: int) -> np.ndarray:
        if frames <= 0:
            return np.zeros((0, self._channels) if self._channels > 1 else (0,), dtype=np.float32)

        with self._lock:
            if not self._primed:
                if self._count < max(frames, self._target_lead):
                    return np.zeros((frames, self._channels) if self._channels > 1 else (frames,), dtype=np.float32)
                self._primed = True
                self._need_fade_in = True

            take = min(self._count, frames)
            if take == 0:
                self._primed = False
                self._need_fade_in = True
                return np.zeros((frames, self._channels) if self._channels > 1 else (frames,), dtype=np.float32)

            chunk = self._read_raw_locked(take)
            fade_in = self._need_fade_in
            self._need_fade_in = False
            underrun = take < frames
            if underrun:
                self._primed = False
                self._need_fade_in = True

        if underrun:
            fade_n = min(48, take)
            if fade_n > 1:
                ramp = np.linspace(1.0, 0.0, fade_n, dtype=np.float32)
                if self._channels > 1:
                    chunk[-fade_n:] *= ramp[:, np.newaxis]
                else:
                    chunk[-fade_n:] *= ramp
            out = np.zeros((frames, self._channels) if self._channels > 1 else (frames,), dtype=np.float32)
            out[:take] = chunk
        else:
            out = chunk

        if fade_in:
            fade_n = min(32, frames)
            if fade_n > 1:
                ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
                if self._channels > 1:
                    out[:fade_n] *= ramp[:, np.newaxis]
                else:
                    out[:fade_n] *= ramp
        return out


class _OutputBusWorker:
    """单路原生 WASAPI IAudioClient3 共享事件驱动输出总线线程。"""

    def __init__(
        self,
        name: str,
        endpoint_id: str,
        config: BusMixConfig,
        allow_software_music: bool = True,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._name = name
        self._endpoint_id = endpoint_id
        self._config = config
        self.allow_software_music = allow_software_music
        self._on_error = on_error

        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._sample_rate = 48000
        self._period_frames = 480
        self._period_ms = 0.0
        self._startup_error: Optional[str] = None

        # 严格 1:1 定速缓冲：人声 12ms 起步(上限 50ms)，音乐 30ms 起步(上限 140ms)，绝不变音变调
        self._vocal_fifo = _ConstantRateAudioFifo(channels=1, capacity=8192, target_lead=576, max_buffered=2400)
        self._music_fifo = _ConstantRateAudioFifo(channels=2, capacity=16384, target_lead=1440, max_buffered=6720)
        self._reverb = StereoReverb(48000)

        self._tone_lock = threading.Lock()
        self._tone_freq: float = 0.0
        self._tone_phase: float = 0.0
        self._tone_remaining: int = 0
        self._tone_total: int = 1

    @property
    def period_ms(self) -> float:
        return self._period_ms

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def trigger_reference_tone(self, freq_hz: float, duration_s: float = 1.6) -> None:
        with self._tone_lock:
            self._tone_freq = max(35.0, min(3000.0, float(freq_hz)))
            self._tone_phase = 0.0
            self._tone_total = max(1, int(self._sample_rate * duration_s))
            self._tone_remaining = self._tone_total

    def _render_tone_chunk(self, frames: int) -> Optional[np.ndarray]:
        with self._tone_lock:
            if self._tone_remaining <= 0 or self._tone_freq <= 0.0:
                return None
            n = min(frames, self._tone_remaining)
            sr = float(self._sample_rate)
            idx = np.arange(n, dtype=np.float64)
            phases = self._tone_phase + 2.0 * math.pi * self._tone_freq * (idx / sr)
            self._tone_phase = float((phases[-1] + 2.0 * math.pi * self._tone_freq / sr) % (2.0 * math.pi))
            elapsed = (self._tone_total - self._tone_remaining) + idx
            self._tone_remaining -= n

        wave = np.sin(phases) + 0.22 * np.sin(2.0 * phases) + 0.06 * np.sin(3.0 * phases)
        attack = np.minimum(1.0, elapsed / max(1.0, sr * 0.02))
        decay = np.exp(-2.2 * (elapsed / max(1.0, float(self._tone_total))))
        tone = (0.18 * wave * attack * decay).astype(np.float32)
        if n < frames:
            out = np.zeros(frames, dtype=np.float32)
            out[:n] = tone
            return out
        return tone

    def push_vocal(self, mono: np.ndarray, src_sr: int) -> None:
        if not self._config.enabled or self._config.vocal_gain <= 1e-4:
            return
        data = _resample_1d(mono, src_sr, self._sample_rate) if src_sr != self._sample_rate else mono
        self._vocal_fifo.push(data)

    def push_music(self, stereo: np.ndarray, src_sr: int) -> None:
        if (not self.allow_software_music) or (not self._config.enabled) or self._config.music_gain <= 1e-4:
            return
        data = _resample_2d(stereo, src_sr, self._sample_rate) if src_sr != self._sample_rate else stereo
        self._music_fifo.push(data)

    def start(self) -> None:
        self.stop()
        self._stop_event.clear()
        self._ready_event.clear()
        self._startup_error = None
        self._vocal_fifo.clear()
        self._music_fifo.clear()
        self._thread = threading.Thread(
            target=self._run,
            name=f"IEMS-Bus-{self._name}",
            daemon=True,
        )
        self._thread.start()
        self._ready_event.wait(timeout=3.0)
        if self._startup_error:
            raise RuntimeError(self._startup_error)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self._period_ms = 0.0

    def _run(self) -> None:
        ole32 = ctypes.WinDLL("ole32")
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.CreateEventW.argtypes = [c_void_p, c_int32, c_int32, c_wchar_p]
        kernel32.CreateEventW.restype = c_void_p
        kernel32.WaitForSingleObject.argtypes = [c_void_p, c_uint32]
        kernel32.WaitForSingleObject.restype = c_uint32
        kernel32.CloseHandle.argtypes = [c_void_p]

        hr_co = ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        should_uninit = hr_co >= 0
        mmcss_handle = _enter_pro_audio()

        ac3 = c_void_p()
        render_client = c_void_p()
        win_event = None
        started = False

        try:
            ac3 = _activate_audio_client3_by_id(self._endpoint_id)
            sr, ch, bits, is_float, period_frames, period_ms = _init_shared_client(ac3)
            self._sample_rate = sr
            self._period_frames = period_frames
            self._period_ms = period_ms
            self._vocal_fifo.configure_watermarks(int(sr * 0.012), int(sr * 0.050))
            self._music_fifo.configure_watermarks(int(sr * 0.030), int(sr * 0.140))
            self._reverb = StereoReverb(sr)

            win_event = kernel32.CreateEventW(None, 0, 0, None)
            if not win_event:
                raise OSError("创建音频渲染事件句柄失败")
            _check_hr(_vtable_func(ac3, 13, c_int32, c_void_p)(ac3, win_event), "SetEventHandle(Render)")

            get_service = _vtable_func(ac3, 14, c_int32, POINTER(GUID), POINTER(c_void_p))
            _check_hr(get_service(ac3, byref(IID_IAUDIO_RENDER_CLIENT), byref(render_client)), "获取 IAudioRenderClient")

            buf_size_c = c_uint32(0)
            _check_hr(_vtable_func(ac3, 4, c_int32, POINTER(c_uint32))(ac3, byref(buf_size_c)), "GetBufferSize")
            buf_size = int(buf_size_c.value)

            get_padding = _vtable_func(ac3, 6, c_int32, POINTER(c_uint32))
            get_buffer = _vtable_func(render_client, 3, c_int32, c_uint32, POINTER(c_void_p))
            release_buffer = _vtable_func(render_client, 4, c_int32, c_uint32, c_uint32)

            data_ptr = c_void_p()
            if buf_size > 0 and get_buffer(render_client, buf_size, byref(data_ptr)) >= 0:
                release_buffer(render_client, buf_size, AUDCLNT_BUFFERFLAGS_SILENT)

            _check_hr(_vtable_func(ac3, 10, c_int32)(ac3), "Start(Render)")
            started = True
            self._ready_event.set()

            padding_c = c_uint32(0)
            while not self._stop_event.is_set():
                if kernel32.WaitForSingleObject(win_event, 60) != 0:
                    continue
                if self._stop_event.is_set():
                    break

                hr = get_padding(ac3, byref(padding_c))
                if hr < 0:
                    raise OSError(f"读取渲染缓冲失败 HRESULT=0x{hr & 0xFFFFFFFF:08X}")
                avail = buf_size - int(padding_c.value)
                if avail <= 0:
                    continue

                hr = get_buffer(render_client, avail, byref(data_ptr))
                if hr < 0:
                    raise OSError(f"获取渲染缓冲失败 HRESULT=0x{hr & 0xFFFFFFFF:08X}")

                try:
                    cfg = self._config
                    tone_mono = self._render_tone_chunk(avail)
                    has_vocal = cfg.enabled and cfg.vocal_gain > 1e-4
                    has_music = self.allow_software_music and cfg.enabled and cfg.music_gain > 1e-4
                    if (not has_vocal) and (not has_music) and tone_mono is None:
                        release_buffer(render_client, avail, AUDCLNT_BUFFERFLAGS_SILENT)
                        continue

                    mix = np.zeros((avail, 2), dtype=np.float32)

                    if has_vocal:
                        v_mono = self._vocal_fifo.pop(avail)
                        vg = float(cfg.vocal_gain)
                        if abs(vg - 1.0) > 1e-4:
                            v_mono = v_mono * vg
                        if cfg.reverb_wet > 0.01:
                            mix += self._reverb.process_mono_to_stereo(v_mono, cfg.reverb_wet, cfg.reverb_room)
                        else:
                            mix[:, 0] += v_mono
                            mix[:, 1] += v_mono

                    if has_music:
                        m_blk = self._music_fifo.pop(avail)
                        mg = float(cfg.music_gain)
                        if abs(mg - 1.0) > 1e-4:
                            m_blk = m_blk * mg
                        mix += m_blk

                    if tone_mono is not None:
                        mix[:, 0] += tone_mono
                        mix[:, 1] += tone_mono

                    # 仅在多路混音叠加实际超出数字满量程 ±1.0 时截幅防爆音，[-1.0, 1.0] 内 100% 比特级原样输出
                    if float(np.max(np.abs(mix))) > 1.0:
                        np.clip(mix, -1.0, 1.0, out=mix)
                    self._write_buffer(data_ptr.value, mix, avail, ch, bits, is_float)
                    release_buffer(render_client, avail, 0)
                except Exception:
                    release_buffer(render_client, avail, AUDCLNT_BUFFERFLAGS_SILENT)
                    raise
        except Exception as exc:
            self._startup_error = f"{self._name} 输出启动失败：{exc}"
            self._ready_event.set()
            if not self._stop_event.is_set() and self._on_error:
                self._on_error(self._startup_error)
        finally:
            self._ready_event.set()
            if started and ac3.value:
                try:
                    _vtable_func(ac3, 11, c_int32)(ac3)
                except Exception:
                    pass
            _com_release(render_client)
            _com_release(ac3)
            if win_event:
                kernel32.CloseHandle(win_event)
            _leave_pro_audio(mmcss_handle)
            if should_uninit:
                ole32.CoUninitialize()

    @staticmethod
    def _write_buffer(
        data_ptr: int,
        stereo_mix: np.ndarray,
        frames: int,
        channels: int,
        bits: int,
        is_float: bool,
    ) -> None:
        if channels == 2:
            out_data = stereo_mix
        elif channels == 1:
            out_data = (0.5 * (stereo_mix[:, 0] + stereo_mix[:, 1])).reshape(frames, 1)
        else:
            out_data = np.zeros((frames, channels), dtype=np.float32)
            out_data[:, :2] = stereo_mix

        flat = np.ascontiguousarray(out_data, dtype=np.float32).ravel()
        if is_float and bits == 32:
            dst = np.ctypeslib.as_array(ctypes.cast(data_ptr, POINTER(ctypes.c_float)), shape=(frames * channels,))
            dst[:] = flat
        elif (not is_float) and bits == 16:
            dst = np.ctypeslib.as_array(ctypes.cast(data_ptr, POINTER(ctypes.c_int16)), shape=(frames * channels,))
            np.clip(flat * 32767.0, -32768.0, 32767.0, out=flat)
            dst[:] = flat.astype(np.int16)


class StageAudioEngine:
    """统一管理共享低延迟麦克风采集 + 耳机总线(IEM) + 音响总线(FOH) 的舞台引擎。"""

    def __init__(
        self,
        on_mic_raw: Callable[[np.ndarray, int], None],
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._on_mic_raw = on_mic_raw
        self._on_error = on_error

        self.iem_config = BusMixConfig(
            enabled=True,
            vocal_gain=1.0,
            music_gain=0.0,
            reverb_wet=0.0,
            reverb_room=0.65,
        )
        self.foh_config = BusMixConfig(
            enabled=False,
            vocal_gain=1.0,
            music_gain=0.0,
            reverb_wet=0.38,
            reverb_room=0.82,
        )

        self._vocal_fx = VocalChannelProcessor(48000)
        self._cap_stop = threading.Event()
        self._cap_ready = threading.Event()
        self._cap_thread: Optional[threading.Thread] = None
        self._cap_error: Optional[str] = None
        self._cap_period_ms: float = 0.0

        self._iem_worker: Optional[_OutputBusWorker] = None
        self._foh_worker: Optional[_OutputBusWorker] = None
        self._bus_lock = threading.Lock()

    @property
    def noise_gate_threshold(self) -> float:
        return self._vocal_fx.noise_gate_threshold

    @noise_gate_threshold.setter
    def noise_gate_threshold(self, value: float) -> None:
        self._vocal_fx.noise_gate_threshold = value

    @property
    def telemetry(self) -> EngineTelemetry:
        iem_running = bool(self._iem_worker and self._iem_worker.is_running)
        iem_ms = self._iem_worker.period_ms if iem_running else 0.0
        foh_on = bool(self._foh_worker and self._foh_worker.is_running and self.foh_config.enabled)
        foh_ms = self._foh_worker.period_ms if foh_on else 0.0
        return EngineTelemetry(
            capture_period_ms=self._cap_period_ms,
            iem_period_ms=iem_ms,
            foh_period_ms=foh_ms,
            foh_active=foh_on,
        )

    def push_music_stereo(self, stereo_lr: np.ndarray, sample_rate: int) -> None:
        """按 2 -> B + A 路由分发原样音乐（仅发往非系统默认输出总线，避免双份音乐叠加）。"""
        with self._bus_lock:
            iem = self._iem_worker
            foh = self._foh_worker
        if iem is not None:
            iem.push_music(stereo_lr, sample_rate)
        if foh is not None:
            foh.push_music(stereo_lr, sample_rate)

    def play_reference_tone(self, freq_hz: float, duration_s: float = 1.6) -> bool:
        with self._bus_lock:
            iem = self._iem_worker
            foh = self._foh_worker
        played = False
        if iem is not None and iem.is_running:
            iem.trigger_reference_tone(freq_hz, duration_s)
            played = True
        if foh is not None and foh.is_running and self.foh_config.enabled:
            foh.trigger_reference_tone(freq_hz, duration_s)
            played = True
        return played

    def start(
        self,
        mic_endpoint_id: Optional[str],
        iem_endpoint_id: Optional[str],
        foh_endpoint_id: Optional[str] = None,
        default_render_id: Optional[str] = None,
    ) -> None:
        """启动双总线引擎，实现 1 -> A + B 与 2 -> B + A 自动防叠音路由。"""
        self.stop()
        if not mic_endpoint_id:
            raise RuntimeError("未检测到可用麦克风")

        iem_is_default = bool(iem_endpoint_id and default_render_id and iem_endpoint_id == default_render_id)
        foh_is_default = bool(foh_endpoint_id and default_render_id and foh_endpoint_id == default_render_id)

        iem_worker: Optional[_OutputBusWorker] = None
        if iem_endpoint_id:
            iem_worker = _OutputBusWorker(
                "IEM",
                iem_endpoint_id,
                self.iem_config,
                allow_software_music=(not iem_is_default),
                on_error=self._on_error,
            )
            iem_worker.start()

        foh_worker: Optional[_OutputBusWorker] = None
        if foh_endpoint_id and foh_endpoint_id != iem_endpoint_id:
            foh_worker = _OutputBusWorker(
                "FOH",
                foh_endpoint_id,
                self.foh_config,
                allow_software_music=(not foh_is_default),
                on_error=self._on_error,
            )
            try:
                foh_worker.start()
            except Exception:
                if iem_worker:
                    iem_worker.stop()
                raise

        with self._bus_lock:
            self._iem_worker = iem_worker
            self._foh_worker = foh_worker

        self._cap_stop.clear()
        self._cap_ready.clear()
        self._cap_error = None
        self._cap_thread = threading.Thread(
            target=self._capture_loop,
            args=(mic_endpoint_id,),
            name="IEMS-MicCapture",
            daemon=True,
        )
        self._cap_thread.start()
        self._cap_ready.wait(timeout=3.0)
        if self._cap_error:
            self.stop()
            raise RuntimeError(self._cap_error)

    def stop(self) -> None:
        self._cap_stop.set()
        if self._cap_thread is not None and self._cap_thread.is_alive():
            self._cap_thread.join(timeout=2.0)
        self._cap_thread = None
        self._cap_period_ms = 0.0

        with self._bus_lock:
            iem = self._iem_worker
            foh = self._foh_worker
            self._iem_worker = None
            self._foh_worker = None

        if iem is not None:
            iem.stop()
        if foh is not None:
            foh.stop()

    def _capture_loop(self, endpoint_id: str) -> None:
        ole32 = ctypes.WinDLL("ole32")
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.CreateEventW.argtypes = [c_void_p, c_int32, c_int32, c_wchar_p]
        kernel32.CreateEventW.restype = c_void_p
        kernel32.WaitForSingleObject.argtypes = [c_void_p, c_uint32]
        kernel32.WaitForSingleObject.restype = c_uint32
        kernel32.CloseHandle.argtypes = [c_void_p]

        hr_co = ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        should_uninit = hr_co >= 0
        mmcss_handle = _enter_pro_audio()

        ac3 = c_void_p()
        cap_client = c_void_p()
        win_event = None
        started = False

        try:
            ac3 = _activate_audio_client3_by_id(endpoint_id)
            sr, ch, bits, is_float, _period_frames, period_ms = _init_shared_client(ac3)
            self._cap_period_ms = period_ms
            self._vocal_fx.reset()

            win_event = kernel32.CreateEventW(None, 0, 0, None)
            if not win_event:
                raise OSError("创建麦克风采集事件句柄失败")
            _check_hr(_vtable_func(ac3, 13, c_int32, c_void_p)(ac3, win_event), "SetEventHandle(Capture)")

            get_service = _vtable_func(ac3, 14, c_int32, POINTER(GUID), POINTER(c_void_p))
            _check_hr(get_service(ac3, byref(IID_IAUDIO_CAPTURE_CLIENT), byref(cap_client)), "获取 IAudioCaptureClient")
            _check_hr(_vtable_func(ac3, 10, c_int32)(ac3), "Start(Capture)")
            started = True
            self._cap_ready.set()

            get_next = _vtable_func(cap_client, 5, c_int32, POINTER(c_uint32))
            get_buf = _vtable_func(
                cap_client,
                3,
                c_int32,
                POINTER(c_void_p),
                POINTER(c_uint32),
                POINTER(c_uint32),
                POINTER(c_uint64),
                POINTER(c_uint64),
            )
            rel_buf = _vtable_func(cap_client, 4, c_int32, c_uint32)

            pkt_len = c_uint32(0)
            data_ptr = c_void_p()
            num_frames = c_uint32(0)
            flags = c_uint32(0)
            dev_pos = c_uint64(0)
            qpc_pos = c_uint64(0)

            while not self._cap_stop.is_set():
                if kernel32.WaitForSingleObject(win_event, 60) != 0:
                    continue
                if self._cap_stop.is_set():
                    break

                hr = get_next(cap_client, byref(pkt_len))
                if hr < 0:
                    raise OSError(f"读取麦克风包长失败 HRESULT=0x{hr & 0xFFFFFFFF:08X}")
                while pkt_len.value > 0 and not self._cap_stop.is_set():
                    hr = get_buf(cap_client, byref(data_ptr), byref(num_frames), byref(flags), byref(dev_pos), byref(qpc_pos))
                    if hr < 0:
                        raise OSError(f"读取麦克风缓冲失败 HRESULT=0x{hr & 0xFFFFFFFF:08X}")
                    frames = int(num_frames.value)
                    try:
                        if frames > 0:
                            if (flags.value & AUDCLNT_BUFFERFLAGS_SILENT) or not data_ptr.value:
                                mono = np.zeros(frames, dtype=np.float32)
                            else:
                                mono = self._decode_mono(data_ptr.value, frames, ch, bits, is_float)

                            self._on_mic_raw(mono, sr)
                            processed = self._vocal_fx.process(mono)
                            with self._bus_lock:
                                iem = self._iem_worker
                                foh = self._foh_worker
                            if iem is not None:
                                iem.push_vocal(processed, sr)
                            if foh is not None:
                                foh.push_vocal(processed, sr)
                    finally:
                        rel_buf(cap_client, frames)
                    hr = get_next(cap_client, byref(pkt_len))
                    if hr < 0:
                        raise OSError(f"读取下一麦克风包长失败 HRESULT=0x{hr & 0xFFFFFFFF:08X}")
        except Exception as exc:
            msg = str(exc)
            if "8889000A" in msg.upper():
                self._cap_error = "麦克风正被其他程序占用"
            else:
                self._cap_error = f"麦克风采集失败：{msg}"
            self._cap_ready.set()
            if not self._cap_stop.is_set() and self._on_error:
                self._on_error(self._cap_error)
        finally:
            self._cap_ready.set()
            if started and ac3.value:
                try:
                    _vtable_func(ac3, 11, c_int32)(ac3)
                except Exception:
                    pass
            _com_release(cap_client)
            _com_release(ac3)
            if win_event:
                kernel32.CloseHandle(win_event)
            _leave_pro_audio(mmcss_handle)
            if should_uninit:
                ole32.CoUninitialize()

    @staticmethod
    def _decode_mono(data_ptr: int, frames: int, ch: int, bits: int, is_float: bool) -> np.ndarray:
        total = frames * ch
        if is_float and bits == 32:
            raw = np.ctypeslib.as_array(ctypes.cast(data_ptr, POINTER(ctypes.c_float)), shape=(total,)).astype(np.float32, copy=True)
        elif (not is_float) and bits == 16:
            raw = np.ctypeslib.as_array(ctypes.cast(data_ptr, POINTER(ctypes.c_int16)), shape=(total,)).astype(np.float32) / 32768.0
        elif (not is_float) and bits == 32:
            raw = np.ctypeslib.as_array(ctypes.cast(data_ptr, POINTER(ctypes.c_int32)), shape=(total,)).astype(np.float32) / 2147483648.0
        else:
            return np.zeros(frames, dtype=np.float32)
        if ch > 1:
            return raw.reshape(frames, ch).mean(axis=1, dtype=np.float32)
        return raw
