# PitchDeck · 音准台 — 多播放器调性监听与舞台双总线超低延迟耳返

Windows 10 (2004+) / Windows 11 原生 WASAPI 声学参考监听台，支持网易云音乐、QQ音乐、酷狗音乐、酷我音乐、汽水音乐、Spotify 及浏览器网页听歌的实时调性比对与舞台双路耳返混音。

## 核心能力

- **三大专业声学工作模式**（借鉴 Tunable / Vocal Pitch Monitor / Peterson / GuitarTuna 成熟体系）：
  - **跟唱比对**：自动追踪网易云音乐、QQ音乐、酷狗音乐、酷我音乐、汽水音乐、Spotify 及浏览器网页听歌，支持「原曲直接比 / 剥离原唱比 / 伴奏调性比」。
  - **清唱练音**：无需伴奏，支持自由十二平均律或锁定任意大小调（±20c 精准区），实时追踪整段清唱的**整体音准漂移（Pitch Drift）**，内置**起调参考音（Pitch Pipe）**。
  - **乐器调音**：38Hz~2200Hz 宽频检测（覆盖贝斯低音 E1 到钢琴/小提琴高音 C7），±5 音分精密校音表盘，支持 `A4 = 440 / 442 / 432 Hz` 校准，内置全音域半音阶与吉他 6 弦、尤克里里、贝斯、小提琴交互式定弦引导（点击琴弦即可播放标准定音）。
- **超低延迟原生 WASAPI 引擎（`IAudioClient3` + MMCSS `Pro Audio`）**：直接调用 Windows 硬件最小引擎周期，麦克风采集直出零滤波器延迟，音乐直出采用严格 1:1 恒速缓冲（绝不变调变速）。
- **舞台级双总线输出（`1 -> A + B`、`2 -> B + A`）**：麦克风人声直出耳机（干声耳返）与音响（带大厅混响）；音乐按系统默认播放设备自动防叠音，默认端由播放器直出，另一端由 PitchDeck 原样直出。

## 下载与快速启动

- **绿色免安装版（推荐）**：前往 [GitHub Releases](https://github.com/Romantic-White/PitchDeck/releases) 下载 `PitchDeck-Windows-x64.zip`，解压后直接双击 `PitchDeck\PitchDeck.exe` 即可运行（要求 Windows 10 2004+ / Windows 11 64 位，无需安装 Python）。
- **源码运行**：双击根目录 [start.bat](start.bat) 启动，或在终端运行：

```powershell
.\.venv\Scripts\python.exe main.py
```

全新环境安装依赖：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

## 打包分发（免装 Python）

双击或运行 [build_release.bat](build_release.bat) 即可生成绿色独立版：

- 独立目录：`dist\PitchDeck\PitchDeck.exe`
- 分发压缩包：`dist\PitchDeck-Windows-x64.zip`

发给他人后直接解压并双击 `PitchDeck.exe` 即可使用（要求 Windows 10 2004+ / Windows 11 64 位，无需安装 Python）。

## 舞台双路与超低延迟建议

1. **尽量选用 2.4G 或有线耳机/声卡**：若选用蓝牙 `HEADSET` / `Hands-Free` 通道，蓝牙无线编解码自身会额外增加 40~150ms 硬件延迟（软件已在「音频路由」标注 `[蓝牙]` 并给出提醒）。
2. **舞台双路配置（`1 -> A + B`，`2 -> B + A`）**：
   - 点顶栏「音频路由」展开，将 **耳机 IEM** 选为你的耳机、**音响 FOH** 选为你的外放音响（或直接点「舞台双路预设」）；
   - 系统默认播放设备由播放器直出原音乐（对应软件音乐推子自动锁定为「播放器直出」防叠音），另一路设备由 PitchDeck 自动直出原样音乐。
3. **防外放啸叫**：开启音响 FOH 输出人声时，建议佩戴封闭式耳机监听，并适当调高「麦克风防底噪门限」、让麦克风远离音响正前方。

## 目录结构

| 路径 | 职责 |
| --- | --- |
| [main.py](main.py) / [start.bat](start.bat) | 程序入口（含异常弹窗兜底）与 Windows 启动脚本 |
| [iems/models.py](iems/models.py) | 共享音频端点、双总线配置、比对模式与分析快照模型 |
| [iems/audio/process_finder.py](iems/audio/process_finder.py) | 探测主流音乐软件与 Windows 活跃音频会话进程树根 PID |
| [iems/audio/wasapi_loopback.py](iems/audio/wasapi_loopback.py) | 原生 Windows WASAPI 立体声进程树/全局 Loopback 捕获 |
| [iems/audio/stage_engine.py](iems/audio/stage_engine.py) | 原生 `IAudioClient3` 事件驱动超低延迟采集与双总线混音引擎 |
| [iems/dsp/vocal_fx.py](iems/dsp/vocal_fx.py) | 零延迟人声直出噪声门、Freeverb 舞台立体声人声混响与频域原唱分析提取 |
| [iems/dsp/pitch.py](iems/dsp/pitch.py) / [key_detector.py](iems/dsp/key_detector.py) / [analyzer.py](iems/dsp/analyzer.py) | 快速 YIN 人声音高、混音旋律提取、调性估计与三模式比对分析器 |
| [iems/ui/main_window.py](iems/ui/main_window.py) / [mini_overlay.py](iems/ui/mini_overlay.py) | 监听台主窗口与同心药丸置顶悬浮条 |
| [iems/ui/widgets.py](iems/ui/widgets.py) / [theme.py](iems/ui/theme.py) | 钢琴卷轴、弧形音准表、示波器、LED 电平表与暖炭黑样式系统 |

## 作者与开源协议

- 作者：[Romantic-White](https://github.com/Romantic-White)（繁花落影）
- 协议：[MIT License](LICENSE)
