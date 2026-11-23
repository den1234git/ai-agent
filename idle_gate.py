# -*- coding: utf-8 -*-
"""
idle_gate.py — 「PCが空いているか」を、コードの規則で判定する

判定（全部を満たしたときだけ ok）:
  1. デーモンが仕事中でない
  2. 次の固定枠まで SLOT_MARGIN_MIN 分以上ある
  3. 見張り（idle_watcher.py）の記録が新しい（古い・無い＝人間の操作が分からない → 見送り）
  4. 無操作が IDLE_MIN 分以上（既定15分。仕事ごとにもっと長く求められる）
  5. 全画面のアプリ（ゲーム・動画）が前面にいない
  6. ゲームのプロセス（設定の一覧）が動いていない
  7. GPUが他の用途で忙しくない（使用率 GPU_BUSY_PCT% 未満）
設定: F:\\kagura\\idle\\idle_config.json で上書きできる
  {"idle_min": 15, "slot_margin_min": 20, "game_processes": ["xxx.exe"], "gpu_busy_pct": 50}

使い方:
  python idle_gate.py        今の判定を表示
"""
from __future__ import annotations

import csv
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

IDLE_DIR = Path(os.environ.get("IDLE_DIR", r"F:\kagura\idle"))
HEARTBEAT = IDLE_DIR / "heartbeat.json"
CONFIG_FILE = IDLE_DIR / "idle_config.json"
HEARTBEAT_STALE_SEC = 180

DEFAULTS = {
    "idle_min": 15,
    "slot_margin_min": 20,
    "gpu_busy_pct": 50,
    "game_processes": ["projectzomboid64.exe", "projectzomboid32.exe"],
}


def config() -> dict:
    c = dict(DEFAULTS)
    try:
        if CONFIG_FILE.exists():
            c.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    except Exception:
        pass
    return c


def read_heartbeat():
    try:
        return json.loads(HEARTBEAT.read_text(encoding="utf-8"))
    except Exception:
        return None


def running_processes() -> set[str]:
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, timeout=15).stdout
        text = out.decode("cp932", errors="replace")
        return {row[0].strip().lower() for row in csv.reader(io.StringIO(text)) if row}
    except Exception:
        return set()


def gpu_util():
    """GPU使用率(%)。取れなければ None（取れないことを理由に止めない）。"""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                             capture_output=True, timeout=8).stdout.decode("utf-8", errors="replace")
        return max(int(x) for x in out.split() if x.strip().isdigit())
    except Exception:
        return None


def check(next_slot_in_min=None, daemon_busy: bool = False, need_idle_min=None,
          hb=None, procs=None, gpu="auto", now=None) -> dict:
    """{ok, reasons[], idle_min}。引数の hb / procs / gpu は、テスト用に差し込める。"""
    cfg = config()
    need = max(cfg["idle_min"], need_idle_min or 0)
    now = now if now is not None else time.time()
    reasons: list[str] = []
    idle_min = None
    if daemon_busy:
        reasons.append("デーモンが仕事中")
    if next_slot_in_min is not None and next_slot_in_min < cfg["slot_margin_min"]:
        reasons.append(f"次の固定枠まで{int(next_slot_in_min)}分（{cfg['slot_margin_min']}分以上あけたい）")
    hb = hb if hb is not None else read_heartbeat()
    if not hb or now - float(hb.get("at", 0)) > HEARTBEAT_STALE_SEC:
        reasons.append("見張りの記録が古い／無い（人間の操作が分からない）")
    else:
        idle_min = float(hb.get("idle_sec", 0)) / 60.0
        if idle_min < need:
            reasons.append(f"無操作が{idle_min:.0f}分（{need:.0f}分以上ほしい）")
        if hb.get("fullscreen"):
            reasons.append(f"全画面のアプリが前面（{hb.get('fg') or '不明'}）")
    procs = procs if procs is not None else running_processes()
    games = sorted(g for g in (x.lower() for x in cfg["game_processes"]) if g in procs)
    if games:
        reasons.append("ゲームが動いている: " + "・".join(games))
    g = gpu_util() if gpu == "auto" else gpu
    if g is not None and g >= cfg["gpu_busy_pct"]:
        reasons.append(f"GPUが忙しい（{g}%）")
    return {"ok": not reasons, "reasons": reasons, "idle_min": idle_min, "gpu": g}


if __name__ == "__main__":
    r = check()
    print("空いている" if r["ok"] else "見送り", r["reasons"], f"無操作={r['idle_min']}", f"GPU={r['gpu']}")
