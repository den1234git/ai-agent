# -*- coding: utf-8 -*-
"""
deliver_now.py — 仕事が終わった所で、la_deliver.py を「相乗り」で呼ぶ（2026-11-25 本人決定）

指示: mura-kyozai/instructions/2026-11-25-deliver-on-finish.md
  - お題→採点の往復を速くするため、定時（22:30）だけに頼らず、仕事の終わりで配達する。22:30の枠は保険として残す。
  - la_deliver は「新しいものだけ送る」作りなので、何度呼んでも全量は送られない。
  - この呼び出しは、失敗しても例外を出さない（呼び出し元の仕事を止めない）。
  - 配達が同時に2本走らないよう、配達中（ロックの印が新しい）なら飛ばす。ロックは10分で古い扱い。

使い方（コードから）:
    try:
        import deliver_now; deliver_now.kick("消防チーム")
    except Exception:
        pass
使い方（手で）:
    python deliver_now.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
LOCK = BASE / "la_deliver.lock"
STALE_SEC = 600
TIMEOUT_SEC = 300
LOG = BASE / "la_deliver.log"


def _say(msg: str) -> None:
    try:
        print(f"[deliver_now] {msg}", flush=True)
    except Exception:
        pass


def kick(why: str = "") -> bool:
    """la_deliver.py を1回走らせる。走らせたら True。飛ばした・失敗したら False。例外は出さない。"""
    try:
        script = BASE / "la_deliver.py"
        if not script.exists():
            _say("la_deliver.py が無いので飛ばす")
            return False
        try:
            if LOCK.exists() and time.time() - LOCK.stat().st_mtime < STALE_SEC:
                _say("配達中のため飛ばす")
                return False
            LOCK.unlink(missing_ok=True)
        except Exception:
            pass
        try:
            fd = os.open(str(LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)   # 同時に取れるのは1本だけ
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
        except FileExistsError:
            _say("配達中のため飛ばす")
            return False
        try:
            r = subprocess.run([sys.executable, str(script)], cwd=str(BASE), capture_output=True, timeout=TIMEOUT_SEC,
                               env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            out = (r.stdout or b"").decode("utf-8", errors="replace").strip().splitlines()
            _say(f"配達を呼んだ{('（' + why + '）') if why else ''}: {out[-1][:100] if out else 'rc=' + str(r.returncode)}")
            return True
        finally:
            try:
                LOCK.unlink()
            except Exception:
                pass
    except Exception as e:                      # 何があっても、呼び出し元は止めない
        _say(f"配達を呼べなかった（{type(e).__name__}）。呼び出し元の仕事は続ける")
        return False


if __name__ == "__main__":
    kick("手で")
