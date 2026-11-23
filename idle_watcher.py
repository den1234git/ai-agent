# -*- coding: utf-8 -*-
"""
idle_watcher.py — 人間の操作を見張って、記録を書くだけの小さな常駐（Windows・ログインしたユーザーの側で動かす）

30秒ごとに F:\\kagura\\idle\\heartbeat.json を書く:
  {"at": 時刻, "idle_sec": 無操作の秒数, "fullscreen": 全画面アプリが前面か, "fg": 前面のexe名}
デーモン（サービス）からは人間の操作が見えない（Windowsの仕組み）ため、この見張りが必要。
何も実行せず、何も送らない。記録を書くだけ。

使い方:
  python idle_watcher.py --once      1回だけ測って画面に出す（動作確認）
  pythonw idle_watcher.py            常駐（ログオン時に起動する設定は、idle_gate / 説明を参照）
ログオン時の自動起動（管理者でないPowerShellで1回）:
  schtasks /Create /TN "LA_idle_watcher" /SC ONLOGON /RL LIMITED /TR "\\"<pythonw.exeのパス>\\" \\"F:\\ai_agent\\server\\idle_watcher.py\\""
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

IDLE_DIR = Path(os.environ.get("IDLE_DIR", r"F:\kagura\idle"))
INTERVAL = 30
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


def measure() -> dict:
    import ctypes
    from ctypes import wintypes as wt

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]

    class RECT(ctypes.Structure):
        _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", wt.DWORD)]

    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(lii)
    user32.GetLastInputInfo(ctypes.byref(lii))
    idle_ms = (kernel32.GetTickCount() - lii.dwTime) & 0xFFFFFFFF
    out = {"at": time.time(), "idle_sec": idle_ms / 1000.0, "fullscreen": False, "fg": ""}
    try:
        hwnd = user32.GetForegroundWindow()
        if hwnd:
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            h = kernel32.OpenProcess(0x1000, False, pid.value)
            if h:
                buf = ctypes.create_unicode_buffer(520)
                size = wt.DWORD(520)
                if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                    out["fg"] = os.path.basename(buf.value)
                kernel32.CloseHandle(h)
            if cls.value not in SHELL_CLASSES:
                r = RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(r))
                mon = user32.MonitorFromWindow(hwnd, 2)
                mi = MONITORINFO()
                mi.cbSize = ctypes.sizeof(mi)
                if user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                    m = mi.rcMonitor
                    out["fullscreen"] = (r.left <= m.left and r.top <= m.top
                                         and r.right >= m.right and r.bottom >= m.bottom)
    except Exception:
        pass
    return out


def write(rec: dict) -> None:
    IDLE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = IDLE_DIR / "heartbeat.json.tmp"
    tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, IDLE_DIR / "heartbeat.json")


def main(argv: list[str]) -> int:
    if os.name != "nt":
        print("Windows専用です")
        return 0
    if "--once" in argv:
        rec = measure()
        print(rec)
        write(rec)
        return 0
    while True:
        try:
            write(measure())
        except Exception:
            pass
        time.sleep(INTERVAL)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
