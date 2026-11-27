"""
la_logon_start.py — ログオン時に1回だけ走る起動役（タスクスケジューラ「LA_logon_start」から pythonw.exe で起動）

やること:
  1. 村デーモン village_daemon.py … すでに動いていれば何もしない。無ければ pythonw.exe で起動する。
  2. Ollama（127.0.0.1:11434）  … 応答があれば何もしない。無ければ起動する。
     Ollama 自身の自動起動（スタートアップの Ollama.lnk）が先に立ち上がるのを少し待ってから判断するので、二重には足さない。
  3. 実行のたびに la_logon_start.log へ1行残す（日時・デーモンを起こしたか・Ollamaを起こしたか）。

触らないもの: llama-server（llm_backend のオンデマンド起動のまま）、app.py、デーモンの SCHEDULE。

「デーモンが動いている」の判定は2通り:
  - 自分のユーザーの python/pythonw で、コマンドラインに village_daemon.py を含むもの
  - Windows サービス VillageDaemon が動いている（LocalSystem のプロセスはコマンドラインが見えないため、別に見る）
"""
from __future__ import annotations

import os
import sys
import time
import datetime
import subprocess
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(BASE, "la_logon_start.log")
DAEMON = os.path.join(BASE, "village_daemon.py")
PYTHONW = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
OLLAMA_URL = "http://127.0.0.1:11434/api/version"
OLLAMA_APP = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama app.exe")
OLLAMA_WAIT = 60        # ログオン直後は Ollama 自身の自動起動が立ち上がる途中のことがあるので、この秒数まで待つ
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
DETACHED = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP（起動役が終わっても子は残る）


def _ps(cmd: str) -> str:
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                       capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
    return (r.stdout or "").strip()


def daemon_state() -> str:
    """'service' / 'process:<pid,...>' / ''（動いていない）"""
    if _ps("(Get-Service VillageDaemon -ErrorAction SilentlyContinue).Status") == "Running":
        return "service"
    pids = _ps("Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^pythonw?\\.exe$' -and "
               "$_.CommandLine -match 'village_daemon\\.py' } | ForEach-Object { $_.ProcessId }")
    pids = ",".join(p for p in pids.split() if p.isdigit() and int(p) != os.getpid())
    return f"process:{pids}" if pids else ""


def ollama_up(timeout: float = 3) -> bool:
    try:
        with urllib.request.urlopen(OLLAMA_URL, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def start_daemon() -> None:
    subprocess.Popen([PYTHONW, DAEMON], cwd=BASE, creationflags=DETACHED | NO_WINDOW,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True)


def start_ollama() -> None:
    subprocess.Popen([OLLAMA_APP], creationflags=DETACHED | NO_WINDOW,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True)


def _log(line: str) -> None:
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def main() -> int:
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    notes = []
    # ── デーモン ──
    try:
        st = daemon_state()
        if st:
            d = f"起こさない（既に動いている: {st}）"
        else:
            start_daemon()
            time.sleep(5)
            st = daemon_state()
            d = f"起こした（{st or '起動を確認できず'}）"
    except Exception as e:
        d = f"失敗（{type(e).__name__}: {str(e)[:80]}）"
    # ── Ollama ──
    try:
        waited = 0
        while not ollama_up() and waited < OLLAMA_WAIT:
            time.sleep(5)
            waited += 5
        if ollama_up():
            o = "起こさない（応答あり" + (f"・{waited}秒待って" if waited else "") + "）"
        elif not os.path.exists(OLLAMA_APP):
            o = f"起こせない（{OLLAMA_APP} が無い）"
        else:
            start_ollama()
            ok = False
            for _ in range(12):
                time.sleep(5)
                if ollama_up():
                    ok = True
                    break
            o = "起こした（" + ("応答あり" if ok else "60秒待っても応答なし") + "）"
    except Exception as e:
        o = f"失敗（{type(e).__name__}: {str(e)[:80]}）"
    _log(f"{now}\tデーモン: {d}\tOllama: {o}" + ("\t" + " / ".join(notes) if notes else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
