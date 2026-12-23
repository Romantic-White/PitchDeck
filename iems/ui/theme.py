"""IEMS 暖炭黑录音棚监听台视觉系统与全局样式表。

美学方向：Studio Reference Monitor Console（录音棚参考监听台）。
暖墨炭黑机身 + 凹槽仪表玻璃屏 + 雾银冰蓝参考轨（与高明度绿/金/红人声彻底分离）。
"""

from __future__ import annotations

from iems.models import PitchVerdict


# --- 机身与材质色（微暖炭黑，区分机壳与凹槽屏幕） ---
COLOR_BG = "#111114"           # 机身主底色（微暖炭黑）
COLOR_SURFACE = "#18191E"      # 实体硬件面板
COLOR_SURFACE_ALT = "#20222A"  # 交互控件表面
COLOR_WELL = "#0B0C0F"         # 仪表凹槽深底（玻璃屏感）
COLOR_BORDER = "#282A33"       # 极细发丝分割线
COLOR_BORDER_HI = "#3E4250"    # 悬停高亮边框

# --- 文字层级 ---
COLOR_TEXT = "#F2F3F5"
COLOR_TEXT_DIM = "#A4AAB7"
COLOR_TEXT_MUTED = "#6F7585"

# --- 声学信号色（严格分级：参考信号冷静克制，人声信号高明度突出） ---
COLOR_ACCENT = "#FF5A36"       # 主控录音朱砂橙
COLOR_MUSIC = "#7CA8D6"        # 伴奏/参考音高：冷静雾银冰蓝（不与绿人声撞色）
COLOR_ON_PITCH = "#34D399"     # 音准命中：高明度薄荷绿
COLOR_SLIGHT = "#F5B749"       # 略偏/歌曲主调：暖琥珀金
COLOR_OFF_PITCH = "#FB5660"    # 偏离/跑调：珊瑚警报红
COLOR_SPEAKING = "#B794F4"     # 说话态：柔光紫
COLOR_KEY_GOLD = "#F5B749"     # 歌曲主调与主音标尺

MONO_FONT = '"Cascadia Mono", "JetBrains Mono", "Consolas", monospace'


def verdict_color_hex(verdict: PitchVerdict) -> str:
    if verdict == PitchVerdict.ON_PITCH:
        return COLOR_ON_PITCH
    if verdict in (PitchVerdict.SLIGHT_SHARP, PitchVerdict.SLIGHT_FLAT):
        return COLOR_SLIGHT
    if verdict in (PitchVerdict.SHARP, PitchVerdict.FLAT, PitchVerdict.OUT_OF_KEY):
        return COLOR_OFF_PITCH
    return COLOR_TEXT_MUTED


APP_STYLESHEET = f"""
QWidget {{
    background-color: {COLOR_BG};
    color: {COLOR_TEXT};
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 12px;
}}

QFrame#HeaderBar {{
    background-color: {COLOR_SURFACE};
    border-bottom: 1px solid {COLOR_BORDER};
}}

QFrame#DrawerBar {{
    background-color: #14151A;
    border-bottom: 1px solid {COLOR_BORDER};
}}

QFrame#Panel {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_BORDER};
    border-radius: 14px;
}}

QFrame#Divider {{
    background-color: {COLOR_BORDER};
    max-height: 1px;
    min-height: 1px;
}}

QLabel#BrandWordmark {{
    font-family: {MONO_FONT};
    font-size: 16px;
    font-weight: 700;
    letter-spacing: 2px;
    color: {COLOR_TEXT};
    background: transparent;
}}

QLabel#BrandSub {{
    font-size: 11px;
    color: {COLOR_TEXT_MUTED};
    background: transparent;
}}

QLabel#Eyebrow {{
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.6px;
    color: {COLOR_TEXT_MUTED};
    background: transparent;
}}

QLabel#MonoReadout {{
    font-family: {MONO_FONT};
    font-size: 12px;
    font-weight: 600;
    color: {COLOR_TEXT_DIM};
    background: transparent;
}}

QLabel#MutedText {{
    font-size: 11px;
    color: {COLOR_TEXT_MUTED};
    background: transparent;
}}

QLabel#PillBadge {{
    padding: 0px 10px;
    border-radius: 10px;
    font-size: 11px;
    font-weight: 600;
    background-color: {COLOR_SURFACE_ALT};
    border: 1px solid {COLOR_BORDER};
    color: {COLOR_TEXT_DIM};
}}

QComboBox {{
    background-color: {COLOR_SURFACE_ALT};
    border: 1px solid {COLOR_BORDER};
    border-radius: 8px;
    padding: 4px 28px 4px 10px;
    min-height: 22px;
    color: {COLOR_TEXT};
    font-size: 12px;
}}

QComboBox:hover {{
    border-color: {COLOR_BORDER_HI};
}}

QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 26px;
    border: none;
}}

QComboBox::down-arrow {{
    image: none;
    width: 0px;
    height: 0px;
}}

QComboBox QAbstractItemView {{
    background-color: {COLOR_SURFACE_ALT};
    border: 1px solid {COLOR_BORDER_HI};
    selection-background-color: #2B303D;
    color: {COLOR_TEXT};
    padding: 4px;
    outline: none;
}}

QPushButton {{
    background-color: {COLOR_SURFACE_ALT};
    border: 1px solid {COLOR_BORDER};
    border-radius: 8px;
    padding: 5px 12px;
    font-weight: 600;
    font-size: 12px;
    color: {COLOR_TEXT};
}}

QPushButton:hover {{
    background-color: #282B35;
    border-color: {COLOR_BORDER_HI};
}}

QPushButton:pressed {{
    background-color: #1B1D24;
}}

QPushButton#GhostBtn {{
    background-color: transparent;
    border: 1px solid {COLOR_BORDER};
    color: {COLOR_TEXT_DIM};
}}

QPushButton#GhostBtn:hover {{
    background-color: {COLOR_SURFACE_ALT};
    color: {COLOR_TEXT};
    border-color: {COLOR_BORDER_HI};
}}

QPushButton#GhostBtn:checked {{
    background-color: #262A36;
    color: {COLOR_TEXT};
    border-color: {COLOR_MUSIC};
}}

QPushButton#SegBtn {{
    background-color: {COLOR_WELL};
    border: 1px solid {COLOR_BORDER};
    border-radius: 7px;
    padding: 4px 10px;
    font-size: 11px;
    font-weight: 600;
    color: {COLOR_TEXT_MUTED};
}}

QPushButton#SegBtn:hover {{
    color: {COLOR_TEXT_DIM};
    border-color: {COLOR_BORDER_HI};
}}

QPushButton#SegBtn:checked {{
    background-color: #252A36;
    border-color: {COLOR_MUSIC};
    color: {COLOR_TEXT};
}}

QPushButton#BusTabBtn {{
    background-color: {COLOR_WELL};
    border: 1px solid {COLOR_BORDER};
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 600;
    color: {COLOR_TEXT_MUTED};
}}

QPushButton#BusTabBtn:hover {{
    color: {COLOR_TEXT_DIM};
}}

QPushButton#BusTabBtn:checked {{
    background-color: #242834;
    border-color: {COLOR_BORDER_HI};
    color: {COLOR_TEXT};
}}

QPushButton#StringBtn {{
    background-color: {COLOR_WELL};
    border: 1px solid {COLOR_BORDER};
    border-radius: 9px;
    padding: 6px 4px;
    font-family: {MONO_FONT};
    font-size: 11px;
    font-weight: 700;
    color: {COLOR_TEXT_DIM};
}}

QPushButton#StringBtn:hover {{
    border-color: {COLOR_MUSIC};
    color: {COLOR_TEXT};
}}

QPushButton#StringBtnActive {{
    background-color: #132B23;
    border: 1.5px solid {COLOR_ON_PITCH};
    border-radius: 9px;
    padding: 6px 4px;
    font-family: {MONO_FONT};
    font-size: 11px;
    font-weight: 700;
    color: #A7F3D0;
}}

QScrollArea#CleanScroll {{
    background: transparent;
    border: none;
}}

QScrollArea#CleanScroll QScrollBar:vertical {{
    width: 5px;
    background: transparent;
    margin: 2px 0px;
}}

QScrollArea#CleanScroll QScrollBar::handle:vertical {{
    background: #303442;
    border-radius: 2px;
    min-height: 24px;
}}

QScrollArea#CleanScroll QScrollBar::add-line:vertical,
QScrollArea#CleanScroll QScrollBar::sub-line:vertical {{
    height: 0px;
}}

QPushButton#RecordStartBtn {{
    background-color: {COLOR_ACCENT};
    border: 1px solid #FF7557;
    border-radius: 9px;
    color: #FFFFFF;
    font-weight: 700;
    padding: 5px 15px;
}}

QPushButton#RecordStartBtn:hover {{
    background-color: #FF6B4A;
}}

QPushButton#RecordStopBtn {{
    background-color: #2B171B;
    border: 1px solid {COLOR_OFF_PITCH};
    border-radius: 9px;
    color: #FFD1D5;
    font-weight: 700;
    padding: 5px 15px;
}}

QPushButton#RecordStopBtn:hover {{
    background-color: #3A1D22;
}}

QPushButton#MonitorOnBtn {{
    background-color: #132B23;
    border: 1px solid {COLOR_ON_PITCH};
    border-radius: 9px;
    color: #A7F3D0;
    font-weight: 700;
    padding: 0px 14px;
}}

QPushButton#MonitorOnBtn:hover {{
    background-color: #18372D;
}}

QPushButton#MonitorOffBtn {{
    background-color: {COLOR_SURFACE_ALT};
    border: 1px solid {COLOR_BORDER};
    border-radius: 9px;
    color: {COLOR_TEXT_MUTED};
    font-weight: 600;
    padding: 0px 14px;
}}

QSlider::groove:horizontal {{
    height: 4px;
    background: #272B35;
    border-radius: 2px;
}}

QSlider::sub-page:horizontal {{
    background: {COLOR_ON_PITCH};
    border-radius: 2px;
}}

QSlider::handle:horizontal {{
    background: #F8FAFC;
    border: 2px solid {COLOR_ON_PITCH};
    width: 13px;
    height: 13px;
    margin: -5px 0;
    border-radius: 7px;
}}

QSlider#WarmSlider::sub-page:horizontal {{
    background: {COLOR_SLIGHT};
}}

QSlider#WarmSlider::handle:horizontal {{
    border: 2px solid {COLOR_SLIGHT};
}}
"""
