"""Windows 原生 WASAPI Loopback 捕获引擎。

支持两种捕获模式：
1. 进程树捕获（Win10 2004+ / Win11）：通过 ActivateAudioInterfaceAsync 与
   AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK 仅捕获指定进程及其子进程（如网易云音乐）
   的音频流，彻底避免将本软件的麦克风耳返重新录回音乐分析管线。
2. 系统全局捕获（回退/兼容模式）：捕获当前 Windows 默认播放设备的全部输出音频。
"""

from __future__ import annotations

import ctypes
from ctypes import POINTER, Structure, byref, c_int32, c_uint16, c_uint32, c_uint64, c_void_p, c_wchar_p
import threading
import time
import uuid
from typing import Callable, Optional

import numpy as np


# --- COM 与 WASAPI 常量 ---
COINIT_MULTITHREADED = 0x0
RPC_E_CHANGED_MODE = 0x80010106
CLSCTX_ALL = 23
S_OK = 0
E_NOINTERFACE = -2147467262  # 0x80004002

VT_BLOB = 65
AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK = 1
PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE = 0

AUDCLNT_SHAREMODE_SHARED = 0
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000
AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000
AUDCLNT_BUFFERFLAGS_SILENT = 0x2

WAVE_FORMAT_PCM = 1
WAVE_FORMAT_IEEE_FLOAT = 3
WAVE_FORMAT_EXTENSIBLE = 0xFFFE

E_RENDER = 0
E_CONSOLE = 0

VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK = "VAD\\Process_Loopback"
PROCESS_LOOPBACK_SAMPLE_RATE = 48000
PROCESS_LOOPBACK_CHANNELS = 2


class GUID(Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", c_uint16),
        ("Data3", c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, value: str) -> "GUID":
        raw = uuid.UUID(value).bytes_le
        return cls.from_buffer_copy(raw)

    def to_bytes(self) -> bytes:
        return bytes(self)


IID_IUNKNOWN = GUID.from_str("00000000-0000-0000-C000-000000000046")
IID_IAGILE_OBJECT = GUID.from_str("94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90")
IID_COMPLETION_HANDLER = GUID.from_str("41D949AB-9862-444A-80F6-C261334DA5EB")
CLSID_MM_DEVICE_ENUMERATOR = GUID.from_str("BCDE0395-E52F-467C-8E3D-C4579291692E")
IID_IMM_DEVICE_ENUMERATOR = GUID.from_str("A95664D2-9614-4F35-A746-DE8DB63617E6")
IID_IAUDIO_CLIENT = GUID.from_str("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2")
IID_IAUDIO_CAPTURE_CLIENT = GUID.from_str("C8ADBD64-E71E-48A0-A4DE-185C395CD317")
KSDATAFORMAT_SUBTYPE_IEEE_FLOAT = GUID.from_str("00000003-0000-0010-8000-00AA00389B71").to_bytes()
KSDATAFORMAT_SUBTYPE_PCM = GUID.from_str("00000001-0000-0010-8000-00AA00389B71").to_bytes()


class AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS(Structure):
    _fields_ = [
        ("TargetProcessId", c_uint32),
        ("ProcessLoopbackMode", c_uint32),
    ]


class AUDIOCLIENT_ACTIVATION_PARAMS(Structure):
    _fields_ = [
        ("ActivationType", c_uint32),
        ("ProcessLoopbackParams", AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS),
    ]


class PROPVARIANT_BLOB(Structure):
    """对应 Windows PROPVARIANT 中 vt=VT_BLOB 时的二进制布局（x64 下为 24 字节）。"""

    _fields_ = [
        ("vt", c_uint16),
        ("wReserved1", c_uint16),
        ("wReserved2", c_uint16),
        ("wReserved3", c_uint16),
        ("cbSize", c_uint32),
        ("pBlobData", c_void_p),
    ]


class WAVEFORMATEX(Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", c_uint16),
        ("nChannels", c_uint16),
        ("nSamplesPerSec", c_uint32),
        ("nAvgBytesPerSec", c_uint32),
        ("nBlockAlign", c_uint16),
        ("wBitsPerSample", c_uint16),
        ("cbSize", c_uint16),
    ]


class WAVEFORMATEXTENSIBLE(Structure):
    _pack_ = 1
    _fields_ = [
        ("Format", WAVEFORMATEX),
        ("wValidBitsPerSample", c_uint16),
        ("dwChannelMask", c_uint32),
        ("SubFormat", GUID),
    ]


def _vtable_func(com_ptr: c_void_p, index: int, restype, *argtypes):
    """按 vtable 下标构造 COM 成员函数调用器（第一个参数固定为 this 指针）。"""
    vtable_ptr = ctypes.cast(com_ptr, POINTER(c_void_p))[0]
    func_ptr = ctypes.cast(vtable_ptr, POINTER(c_void_p))[index]
    proto = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
    return proto(func_ptr)


def _com_release(com_ptr: Optional[c_void_p]) -> None:
    if com_ptr and com_ptr.value:
        release = _vtable_func(com_ptr, 2, c_uint32)
        release(com_ptr)


def _check_hr(hr: int, action: str) -> None:
    if hr < 0:
        raise OSError(f"{action} 失败，HRESULT=0x{hr & 0xFFFFFFFF:08X}")


# --- COM 异步激活回调处理对象 ---
_QI_PROTO = ctypes.WINFUNCTYPE(c_int32, c_void_p, POINTER(GUID), POINTER(c_void_p))
_ADDREF_PROTO = ctypes.WINFUNCTYPE(c_uint32, c_void_p)
_RELEASE_PROTO = ctypes.WINFUNCTYPE(c_uint32, c_void_p)
_ACTIVATE_COMPLETED_PROTO = ctypes.WINFUNCTYPE(c_int32, c_void_p, c_void_p)


class _CompletionHandlerVTable(Structure):
    _fields_ = [
        ("QueryInterface", _QI_PROTO),
        ("AddRef", _ADDREF_PROTO),
        ("Release", _RELEASE_PROTO),
        ("ActivateCompleted", _ACTIVATE_COMPLETED_PROTO),
    ]


class _CompletionHandlerObject(Structure):
    _fields_ = [("lpVtbl", POINTER(_CompletionHandlerVTable))]


class _ProcessLoopbackCompletionHandler:
    """实现 IActivateAudioInterfaceCompletionHandler + IAgileObject 的轻量 COM 对象。"""

    def __init__(self) -> None:
        self.event = threading.Event()
        self.activate_hr: int = -1
        self.audio_client_ptr = c_void_p()
        self._refcount = 1

        accepted = {
            IID_IUNKNOWN.to_bytes(),
            IID_COMPLETION_HANDLER.to_bytes(),
            IID_IAGILE_OBJECT.to_bytes(),
        }

        def _qi(this_ptr: c_void_p, riid_ptr, ppv_ptr) -> int:
            if not ppv_ptr:
                return -2147467261  # E_POINTER
            req_bytes = bytes(riid_ptr.contents)
            if req_bytes in accepted:
                self._refcount += 1
                ppv_ptr[0] = this_ptr
                return S_OK
            ppv_ptr[0] = None
            return E_NOINTERFACE

        def _addref(_this_ptr: c_void_p) -> int:
            self._refcount += 1
            return self._refcount

        def _release(_this_ptr: c_void_p) -> int:
            self._refcount = max(0, self._refcount - 1)
            return self._refcount

        def _completed(_this_ptr: c_void_p, operation_ptr: c_void_p) -> int:
            try:
                hr_result = c_int32(-1)
                activated_iface = c_void_p()
                # IActivateAudioInterfaceAsyncOperation::GetActivateResult 在 vtable 下标 3
                get_result = _vtable_func(
                    c_void_p(operation_ptr),
                    3,
                    c_int32,
                    POINTER(c_int32),
                    POINTER(c_void_p),
                )
                call_hr = get_result(c_void_p(operation_ptr), byref(hr_result), byref(activated_iface))
                self.activate_hr = call_hr if call_hr < 0 else hr_result.value
                self.audio_client_ptr = activated_iface
            finally:
                self.event.set()
            return S_OK

        # 保持全部回调和结构体强引用，防止异步执行期间被 GC 回收
        self._cb_qi = _QI_PROTO(_qi)
        self._cb_addref = _ADDREF_PROTO(_addref)
        self._cb_release = _RELEASE_PROTO(_release)
        self._cb_completed = _ACTIVATE_COMPLETED_PROTO(_completed)
        self._vtable = _CompletionHandlerVTable(
            self._cb_qi,
            self._cb_addref,
            self._cb_release,
            self._cb_completed,
        )
        self._com_obj = _CompletionHandlerObject(ctypes.pointer(self._vtable))

    @property
    def ptr(self) -> c_void_p:
        return c_void_p(ctypes.addressof(self._com_obj))


def _activate_process_loopback_client(pid: int, timeout_s: float = 4.0) -> c_void_p:
    """激活指定进程树的 WASAPI Process Loopback IAudioClient。"""
    mmdevapi = ctypes.WinDLL("mmdevapi")
    activate_async = mmdevapi.ActivateAudioInterfaceAsync
    activate_async.argtypes = [
        c_wchar_p,
        POINTER(GUID),
        POINTER(PROPVARIANT_BLOB),
        c_void_p,
        POINTER(c_void_p),
    ]
    activate_async.restype = c_int32

    params = AUDIOCLIENT_ACTIVATION_PARAMS(
        ActivationType=AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK,
        ProcessLoopbackParams=AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS(
            TargetProcessId=int(pid),
            ProcessLoopbackMode=PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE,
        ),
    )
    propvar = PROPVARIANT_BLOB(
        vt=VT_BLOB,
        wReserved1=0,
        wReserved2=0,
        wReserved3=0,
        cbSize=ctypes.sizeof(params),
        pBlobData=ctypes.addressof(params),
    )

    handler = _ProcessLoopbackCompletionHandler()
    operation_ptr = c_void_p()
    hr = activate_async(
        VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK,
        byref(IID_IAUDIO_CLIENT),
        byref(propvar),
        handler.ptr,
        byref(operation_ptr),
    )
    _check_hr(hr, f"ActivateAudioInterfaceAsync(pid={pid})")

    try:
        if not handler.event.wait(timeout=timeout_s):
            raise TimeoutError(f"等待进程 PID={pid} 音频捕获激活超时")
        _check_hr(handler.activate_hr, f"Process Loopback 激活(pid={pid})")
        if not handler.audio_client_ptr.value:
            raise RuntimeError("Process Loopback 激活成功但未返回有效的 IAudioClient 指针")
        return handler.audio_client_ptr
    finally:
        _com_release(operation_ptr)


def _activate_system_loopback_client() -> c_void_p:
    """激活系统默认播放设备的 IAudioClient（用于全局 Loopback 捕获）。"""
    ole32 = ctypes.WinDLL("ole32")
    co_create = ole32.CoCreateInstance
    co_create.argtypes = [POINTER(GUID), c_void_p, c_uint32, POINTER(GUID), POINTER(c_void_p)]
    co_create.restype = c_int32

    enumerator = c_void_p()
    hr = co_create(
        byref(CLSID_MM_DEVICE_ENUMERATOR),
        None,
        CLSCTX_ALL,
        byref(IID_IMM_DEVICE_ENUMERATOR),
        byref(enumerator),
    )
    _check_hr(hr, "创建 IMMDeviceEnumerator")

    device = c_void_p()
    audio_client = c_void_p()
    try:
        get_default = _vtable_func(
            enumerator,
            4,
            c_int32,
            c_uint32,
            c_uint32,
            POINTER(c_void_p),
        )
        _check_hr(get_default(enumerator, E_RENDER, E_CONSOLE, byref(device)), "获取默认播放设备")

        activate = _vtable_func(
            device,
            3,
            c_int32,
            POINTER(GUID),
            c_uint32,
            c_void_p,
            POINTER(c_void_p),
        )
        _check_hr(
            activate(device, byref(IID_IAUDIO_CLIENT), CLSCTX_ALL, None, byref(audio_client)),
            "激活默认播放设备 IAudioClient",
        )
        return audio_client
    finally:
        _com_release(device)
        _com_release(enumerator)


def _decode_to_stereo_float32(
    data_ptr: int,
    num_frames: int,
    channels: int,
    bits_per_sample: int,
    is_float: bool,
) -> np.ndarray:
    """将 WASAPI 原始交错 PCM 缓冲区解码为立体声 float32（形状 [N, 2]，范围 [-1.0, 1.0]）。"""
    total_samples = num_frames * channels
    if is_float and bits_per_sample == 32:
        raw = np.ctypeslib.as_array(
            ctypes.cast(data_ptr, POINTER(ctypes.c_float)),
            shape=(total_samples,),
        ).astype(np.float32, copy=True)
    elif (not is_float) and bits_per_sample == 16:
        raw = (
            np.ctypeslib.as_array(
                ctypes.cast(data_ptr, POINTER(ctypes.c_int16)),
                shape=(total_samples,),
            ).astype(np.float32)
            / 32768.0
        )
    elif (not is_float) and bits_per_sample == 32:
        raw = (
            np.ctypeslib.as_array(
                ctypes.cast(data_ptr, POINTER(ctypes.c_int32)),
                shape=(total_samples,),
            ).astype(np.float32)
            / 2147483648.0
        )
    elif (not is_float) and bits_per_sample == 24:
        byte_view = np.ctypeslib.as_array(
            ctypes.cast(data_ptr, POINTER(ctypes.c_uint8)),
            shape=(total_samples, 3),
        )
        signed = (
            byte_view[:, 0].astype(np.int32)
            | (byte_view[:, 1].astype(np.int32) << 8)
            | (byte_view[:, 2].astype(np.int32) << 16)
        )
        signed = np.where(signed >= 0x800000, signed - 0x1000000, signed)
        raw = signed.astype(np.float32) / 8388608.0
    else:
        return np.zeros((num_frames, 2), dtype=np.float32)

    if channels == 2:
        return raw.reshape(num_frames, 2)
    if channels == 1:
        return np.column_stack((raw, raw))
    # 多声道（如 5.1/7.1）保留前左/前右立体声场，用于后续人声分离与伴奏混音
    reshaped = raw.reshape(num_frames, channels)
    return reshaped[:, :2].copy()


class WasapiLoopbackCapturer:
    """后台线程运行的 WASAPI Loopback 捕获器。

    - 当 target_pid 非空时，使用 Win10/11 Process Loopback 仅捕获该进程树音频；
    - 当 target_pid 为 None 时，捕获系统默认播放设备全局音频。
    """

    def __init__(
        self,
        on_audio: Callable[[np.ndarray, int], None],
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._on_audio = on_audio
        self._on_error = on_error
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._target_pid: Optional[int] = None
        self._active_sample_rate: int = PROCESS_LOOPBACK_SAMPLE_RATE

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def target_pid(self) -> Optional[int]:
        return self._target_pid

    @property
    def sample_rate(self) -> int:
        return self._active_sample_rate

    def start(self, target_pid: Optional[int]) -> None:
        """启动或重启音频捕获（切换进程 PID 或切换系统全局模式时直接重调即可）。"""
        self.stop()
        self._target_pid = target_pid
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._capture_loop,
            args=(target_pid,),
            name="IEMS-WasapiLoopback",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def _capture_loop(self, target_pid: Optional[int]) -> None:
        ole32 = ctypes.WinDLL("ole32")
        winmm = ctypes.WinDLL("winmm")
        avrt = ctypes.WinDLL("avrt")
        co_init = ole32.CoInitializeEx
        co_init.argtypes = [c_void_p, c_uint32]
        co_init.restype = c_int32
        co_uninit = ole32.CoUninitialize
        co_task_mem_free = ole32.CoTaskMemFree
        co_task_mem_free.argtypes = [c_void_p]

        # 启用 1ms Windows 计时器分辨率并加入 Pro Audio 实时调度，消除 15.6ms 休眠抖动造成的伴奏断点
        winmm.timeBeginPeriod(1)
        mmcss_handle = None
        try:
            set_char = avrt.AvSetMmThreadCharacteristicsW
            set_char.argtypes = [c_wchar_p, POINTER(c_uint32)]
            set_char.restype = c_void_p
            task_idx = c_uint32(0)
            mmcss_handle = set_char("Pro Audio", byref(task_idx))
        except Exception:
            mmcss_handle = None

        init_hr = co_init(None, COINIT_MULTITHREADED)
        should_uninit = init_hr >= 0
        if init_hr < 0 and (init_hr & 0xFFFFFFFF) != RPC_E_CHANGED_MODE:
            if self._on_error:
                self._on_error(f"初始化 COM 失败，HRESULT=0x{init_hr & 0xFFFFFFFF:08X}")
            return

        audio_client = c_void_p()
        capture_client = c_void_p()
        mix_format_ptr = c_void_p()
        started = False

        try:
            if target_pid is not None:
                audio_client = _activate_process_loopback_client(target_pid)
                sample_rate = PROCESS_LOOPBACK_SAMPLE_RATE
                channels = PROCESS_LOOPBACK_CHANNELS
                bits_per_sample = 32
                is_float = True

                wfx = WAVEFORMATEX(
                    wFormatTag=WAVE_FORMAT_IEEE_FLOAT,
                    nChannels=channels,
                    nSamplesPerSec=sample_rate,
                    nAvgBytesPerSec=sample_rate * channels * 4,
                    nBlockAlign=channels * 4,
                    wBitsPerSample=bits_per_sample,
                    cbSize=0,
                )
                stream_flags = (
                    AUDCLNT_STREAMFLAGS_LOOPBACK
                    | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
                    | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY
                )
                format_ptr = ctypes.cast(byref(wfx), c_void_p)
            else:
                audio_client = _activate_system_loopback_client()
                get_mix_format = _vtable_func(audio_client, 8, c_int32, POINTER(c_void_p))
                _check_hr(get_mix_format(audio_client, byref(mix_format_ptr)), "获取系统混音格式")

                wfx_hdr = WAVEFORMATEX.from_address(mix_format_ptr.value)
                sample_rate = int(wfx_hdr.nSamplesPerSec)
                channels = int(wfx_hdr.nChannels)
                bits_per_sample = int(wfx_hdr.wBitsPerSample)
                if wfx_hdr.wFormatTag == WAVE_FORMAT_IEEE_FLOAT:
                    is_float = True
                elif wfx_hdr.wFormatTag == WAVE_FORMAT_PCM:
                    is_float = False
                elif wfx_hdr.wFormatTag == WAVE_FORMAT_EXTENSIBLE:
                    ext = WAVEFORMATEXTENSIBLE.from_address(mix_format_ptr.value)
                    is_float = ext.SubFormat.to_bytes() == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT
                else:
                    raise RuntimeError(f"不支持的系统音频格式标签: 0x{wfx_hdr.wFormatTag:04X}")

                stream_flags = AUDCLNT_STREAMFLAGS_LOOPBACK
                format_ptr = mix_format_ptr

            self._active_sample_rate = sample_rate

            # 缓冲时长 100ms（单位 100 纳秒）
            buffer_duration_100ns = 1_000_000
            initialize = _vtable_func(
                audio_client,
                3,
                c_int32,
                c_uint32,
                c_uint32,
                ctypes.c_int64,
                ctypes.c_int64,
                c_void_p,
                c_void_p,
            )
            _check_hr(
                initialize(
                    audio_client,
                    AUDCLNT_SHAREMODE_SHARED,
                    stream_flags,
                    buffer_duration_100ns,
                    0,
                    format_ptr,
                    None,
                ),
                "初始化 WASAPI Loopback",
            )

            get_service = _vtable_func(audio_client, 14, c_int32, POINTER(GUID), POINTER(c_void_p))
            _check_hr(
                get_service(audio_client, byref(IID_IAUDIO_CAPTURE_CLIENT), byref(capture_client)),
                "获取 IAudioCaptureClient",
            )

            start_fn = _vtable_func(audio_client, 10, c_int32)
            _check_hr(start_fn(audio_client), "启动 WASAPI 捕获")
            started = True

            get_next_packet = _vtable_func(capture_client, 5, c_int32, POINTER(c_uint32))
            get_buffer = _vtable_func(
                capture_client,
                3,
                c_int32,
                POINTER(c_void_p),
                POINTER(c_uint32),
                POINTER(c_uint32),
                POINTER(c_uint64),
                POINTER(c_uint64),
            )
            release_buffer = _vtable_func(capture_client, 4, c_int32, c_uint32)

            packet_len = c_uint32(0)
            data_ptr = c_void_p()
            num_frames = c_uint32(0)
            flags = c_uint32(0)
            dev_pos = c_uint64(0)
            qpc_pos = c_uint64(0)

            while not self._stop_event.is_set():
                hr = get_next_packet(capture_client, byref(packet_len))
                if hr < 0:
                    raise OSError(f"读取音频包长度失败，HRESULT=0x{hr & 0xFFFFFFFF:08X}")

                if packet_len.value == 0:
                    time.sleep(0.002)
                    continue

                while packet_len.value > 0 and not self._stop_event.is_set():
                    hr = get_buffer(
                        capture_client,
                        byref(data_ptr),
                        byref(num_frames),
                        byref(flags),
                        byref(dev_pos),
                        byref(qpc_pos),
                    )
                    if hr < 0:
                        raise OSError(f"读取音频缓冲失败，HRESULT=0x{hr & 0xFFFFFFFF:08X}")

                    frames = int(num_frames.value)
                    try:
                        if frames > 0:
                            if flags.value & AUDCLNT_BUFFERFLAGS_SILENT or not data_ptr.value:
                                stereo = np.zeros((frames, 2), dtype=np.float32)
                            else:
                                stereo = _decode_to_stereo_float32(
                                    data_ptr.value,
                                    frames,
                                    channels,
                                    bits_per_sample,
                                    is_float,
                                )
                            self._on_audio(stereo, sample_rate)
                    finally:
                        release_buffer(capture_client, frames)

                    hr = get_next_packet(capture_client, byref(packet_len))
                    if hr < 0:
                        raise OSError(f"读取下一音频包长度失败，HRESULT=0x{hr & 0xFFFFFFFF:08X}")

        except Exception as exc:
            if not self._stop_event.is_set() and self._on_error:
                self._on_error(str(exc))
        finally:
            if started and audio_client.value:
                try:
                    stop_fn = _vtable_func(audio_client, 11, c_int32)
                    stop_fn(audio_client)
                except Exception:
                    pass
            if mix_format_ptr.value:
                co_task_mem_free(mix_format_ptr)
            _com_release(capture_client)
            _com_release(audio_client)
            if mmcss_handle:
                try:
                    avrt.AvRevertMmThreadCharacteristics(c_void_p(mmcss_handle))
                except Exception:
                    pass
            try:
                winmm.timeEndPeriod(1)
            except Exception:
                pass
            if should_uninit:
                co_uninit()
