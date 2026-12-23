"""通用音乐软件与 Windows 活跃音频会话进程探测器。

结合两种机制实现零配置多播放器支持：
1. 内置主流音乐播放器识别表（网易云、QQ音乐、酷狗、酷我、汽水、洛雪、Spotify、
   Apple Music、foobar2000、PotPlayer、MusicBee、AIMP 等），即使暂停未发声也能提前发现；
2. 原生 WASAPI IAudioSessionManager2 扫描全部输出设备的 Windows 音频会话，
   实时识别哪些进程正处于播放状态（ACTIVE），同时支持捕获浏览器网页听歌（Chrome/Edge）
   或任意其他发声软件。
"""

from __future__ import annotations

import ctypes
from ctypes import POINTER, byref, c_int32, c_uint32, c_void_p
from dataclasses import dataclass
import os
from typing import Optional

import psutil

from iems.audio.wasapi_loopback import (
    CLSCTX_ALL,
    CLSID_MM_DEVICE_ENUMERATOR,
    COINIT_MULTITHREADED,
    GUID,
    IID_IMM_DEVICE_ENUMERATOR,
    _com_release,
    _vtable_func,
)


IID_IAUDIO_SESSION_MANAGER2 = GUID.from_str("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
IID_IAUDIO_SESSION_CONTROL2 = GUID.from_str("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")

AUDIO_SESSION_STATE_INACTIVE = 0
AUDIO_SESSION_STATE_ACTIVE = 1
DEVICE_STATE_ACTIVE = 1
E_RENDER = 0

# 主流音乐客户端与常见播放器 exe 名称 -> 友好中文显示名
KNOWN_MUSIC_PLAYERS: dict[str, str] = {
    "cloudmusic.exe": "网易云音乐",
    "qqmusic.exe": "QQ音乐",
    "kugou.exe": "酷狗音乐",
    "kwmusic.exe": "酷我音乐",
    "soda_music.exe": "汽水音乐",
    "sodamusic.exe": "汽水音乐",
    "qishui.exe": "汽水音乐",
    "spotify.exe": "Spotify",
    "applemusic.exe": "Apple Music",
    "itunes.exe": "iTunes",
    "lx-music-desktop.exe": "洛雪音乐",
    "yesplaymusic.exe": "YesPlayMusic",
    "listen1.exe": "Listen1",
    "foobar2000.exe": "foobar2000",
    "musicbee.exe": "MusicBee",
    "aimp.exe": "AIMP",
    "potplayermini64.exe": "PotPlayer",
    "potplayermini.exe": "PotPlayer",
    "vlc.exe": "VLC 播放器",
    "migu_music.exe": "咪咕音乐",
    "migumusic.exe": "咪咕音乐",
    "ttplayer.exe": "千千音乐",
    "qianqian.exe": "千千音乐",
}

# 常见浏览器友好名（用户通过网页听歌或看 MV 时同样可被按进程精准捕获）
KNOWN_BROWSERS: dict[str, str] = {
    "msedge.exe": "Microsoft Edge",
    "chrome.exe": "Google Chrome",
    "firefox.exe": "Firefox",
    "brave.exe": "Brave 浏览器",
    "opera.exe": "Opera 浏览器",
    "360chrome.exe": "360极速浏览器",
    "qqbrowser.exe": "QQ浏览器",
}


@dataclass(frozen=True)
class AudioAppInfo:
    """可被 WASAPI Process Loopback 按进程树捕获的音频应用信息。"""

    exe_name: str           # 小写 exe 名，如 "qqmusic.exe"
    display_name: str       # 界面友好名，如 "QQ音乐"
    root_pid: int           # 同名进程树顶层根 PID（覆盖所有渲染/音频子进程）
    all_pids: tuple[int, ...]
    is_known_player: bool   # 是否属于已知音乐播放器
    is_active: bool         # Windows 音频会话当前是否处于 ACTIVE 播放中

    @property
    def label(self) -> str:
        state_tag = " [播放中]" if self.is_active else ""
        return f"{self.display_name}{state_tag} (PID {self.root_pid})"


def _scan_active_audio_sessions() -> dict[int, bool]:
    """查询 Windows 全部活动播放设备的音频会话，返回 {pid: is_active}。"""
    ole32 = ctypes.WinDLL("ole32")
    co_init = ole32.CoInitializeEx
    co_init.argtypes = [c_void_p, c_uint32]
    co_init.restype = c_int32

    hr_init = co_init(None, COINIT_MULTITHREADED)
    should_uninit = hr_init >= 0

    sessions: dict[int, bool] = {}
    enum = c_void_p()
    coll = c_void_p()
    try:
        co_create = ole32.CoCreateInstance
        co_create.argtypes = [POINTER(GUID), c_void_p, c_uint32, POINTER(GUID), POINTER(c_void_p)]
        co_create.restype = c_int32
        if (
            co_create(
                byref(CLSID_MM_DEVICE_ENUMERATOR),
                None,
                CLSCTX_ALL,
                byref(IID_IMM_DEVICE_ENUMERATOR),
                byref(enum),
            )
            < 0
        ):
            return sessions

        enum_ep = _vtable_func(enum, 3, c_int32, c_uint32, c_uint32, POINTER(c_void_p))
        if enum_ep(enum, E_RENDER, DEVICE_STATE_ACTIVE, byref(coll)) < 0:
            return sessions

        cnt = c_uint32(0)
        _vtable_func(coll, 3, c_int32, POINTER(c_uint32))(coll, byref(cnt))
        get_item = _vtable_func(coll, 4, c_int32, c_uint32, POINTER(c_void_p))

        for i in range(cnt.value):
            dev = c_void_p()
            if get_item(coll, i, byref(dev)) < 0:
                continue
            mgr = c_void_p()
            ses_enum = c_void_p()
            try:
                act = _vtable_func(dev, 3, c_int32, POINTER(GUID), c_uint32, c_void_p, POINTER(c_void_p))
                if act(dev, byref(IID_IAUDIO_SESSION_MANAGER2), CLSCTX_ALL, None, byref(mgr)) < 0:
                    continue
                # IAudioSessionManager2::GetSessionEnumerator 在 vtable 下标 5
                if _vtable_func(mgr, 5, c_int32, POINTER(c_void_p))(mgr, byref(ses_enum)) < 0:
                    continue

                scnt = c_uint32(0)
                _vtable_func(ses_enum, 3, c_int32, POINTER(c_uint32))(ses_enum, byref(scnt))
                get_ses = _vtable_func(ses_enum, 4, c_int32, c_uint32, POINTER(c_void_p))

                for j in range(scnt.value):
                    ctl = c_void_p()
                    if get_ses(ses_enum, j, byref(ctl)) < 0:
                        continue
                    ctl2 = c_void_p()
                    try:
                        state = c_uint32(0)
                        _vtable_func(ctl, 3, c_int32, POINTER(c_uint32))(ctl, byref(state))
                        qi = _vtable_func(ctl, 0, c_int32, POINTER(GUID), POINTER(c_void_p))
                        if qi(ctl, byref(IID_IAUDIO_SESSION_CONTROL2), byref(ctl2)) < 0:
                            continue
                        pid = c_uint32(0)
                        # IAudioSessionControl2::GetProcessId 在 vtable 下标 14
                        if _vtable_func(ctl2, 14, c_int32, POINTER(c_uint32))(ctl2, byref(pid)) >= 0 and pid.value > 0:
                            is_act = state.value == AUDIO_SESSION_STATE_ACTIVE
                            prev = sessions.get(int(pid.value), False)
                            sessions[int(pid.value)] = prev or is_act
                    finally:
                        _com_release(ctl2)
                        _com_release(ctl)
            finally:
                _com_release(ses_enum)
                _com_release(mgr)
                _com_release(dev)
    except Exception:
        pass
    finally:
        _com_release(coll)
        _com_release(enum)
        if should_uninit:
            ole32.CoUninitialize()
    return sessions


def _friendly_name(exe_lower: str, raw_name: str) -> str:
    if exe_lower in KNOWN_MUSIC_PLAYERS:
        return KNOWN_MUSIC_PLAYERS[exe_lower]
    if exe_lower in KNOWN_BROWSERS:
        return KNOWN_BROWSERS[exe_lower]
    stem = raw_name[:-4] if raw_name.lower().endswith(".exe") else raw_name
    return stem or exe_lower


def discover_audio_apps() -> list[AudioAppInfo]:
    """发现全部可单独捕获的音乐播放器与活跃音频进程，按优先级排序。

    排序规则：
    1. 正在播放（ACTIVE）的已知音乐软件；
    2. 正在播放（ACTIVE）的其他应用（如网页浏览器）；
    3. 已启动但暂未播放的已知音乐软件；
    4. 其他存在 Windows 音频会话的非活跃应用。
    """
    self_pid = os.getpid()
    session_map = _scan_active_audio_sessions()
    session_pids = set(session_map.keys())

    # 收集进程信息并按小写 exe 名归并进程树（排除本软件自身 PID）
    grouped: dict[str, dict[int, tuple[int, float, str]]] = {}
    for proc in psutil.process_iter(["pid", "ppid", "name", "create_time"]):
        try:
            pid = int(proc.info["pid"])
            if pid == self_pid or pid <= 4:
                continue
            raw_name = str(proc.info.get("name") or "")
            exe_lower = raw_name.lower()
            if not exe_lower:
                continue
            if exe_lower in KNOWN_MUSIC_PLAYERS or pid in session_pids:
                ppid = int(proc.info.get("ppid") or 0)
                ctime = float(proc.info.get("create_time") or 0.0)
                grouped.setdefault(exe_lower, {})[pid] = (ppid, ctime, raw_name)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    # 对音频会话中的子进程（如 Chrome/Edge 的 audio service 子进程），补齐同 exe 名的顶层根进程
    missing_exes = {exe for exe in grouped if exe not in KNOWN_MUSIC_PLAYERS}
    if missing_exes:
        for proc in psutil.process_iter(["pid", "ppid", "name", "create_time"]):
            try:
                pid = int(proc.info["pid"])
                if pid == self_pid or pid <= 4:
                    continue
                raw_name = str(proc.info.get("name") or "")
                exe_lower = raw_name.lower()
                if exe_lower in missing_exes and pid not in grouped[exe_lower]:
                    ppid = int(proc.info.get("ppid") or 0)
                    ctime = float(proc.info.get("create_time") or 0.0)
                    grouped[exe_lower][pid] = (ppid, ctime, raw_name)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

    apps: list[AudioAppInfo] = []
    for exe_lower, pid_map in grouped.items():
        # 选出父进程不在同名集合里的顶层根 PID（多个时取最早启动者）
        roots = [
            (ctime, pid, raw_name)
            for pid, (ppid, ctime, raw_name) in pid_map.items()
            if ppid not in pid_map
        ]
        if roots:
            roots.sort(key=lambda item: (item[0], item[1]))
            _, root_pid, raw_name = roots[0]
        else:
            ordered = sorted(
                ((ctime, pid, raw_name) for pid, (_, ctime, raw_name) in pid_map.items()),
                key=lambda item: (item[0], item[1]),
            )
            _, root_pid, raw_name = ordered[0]

        is_known = exe_lower in KNOWN_MUSIC_PLAYERS
        is_active = any(session_map.get(pid, False) for pid in pid_map)
        apps.append(
            AudioAppInfo(
                exe_name=exe_lower,
                display_name=_friendly_name(exe_lower, raw_name),
                root_pid=root_pid,
                all_pids=tuple(sorted(pid_map.keys())),
                is_known_player=is_known,
                is_active=is_active,
            )
        )

    def _sort_key(app: AudioAppInfo) -> tuple[int, str, int]:
        if app.is_known_player and app.is_active:
            tier = 0
        elif app.is_active:
            tier = 1
        elif app.is_known_player:
            tier = 2
        else:
            tier = 3
        return (tier, app.display_name, app.root_pid)

    apps.sort(key=_sort_key)
    return apps


def pick_best_auto_app(apps: list[AudioAppInfo]) -> Optional[AudioAppInfo]:
    """自动追踪策略：优先选择正在播放的已知音乐软件，其次正在播放的其他软件，再次已启动的音乐软件。"""
    if not apps:
        return None
    for app in apps:
        if app.is_known_player and app.is_active:
            return app
    for app in apps:
        if app.is_active:
            return app
    for app in apps:
        if app.is_known_player:
            return app
    return None
