# -*- coding: utf-8 -*-
"""
idle_runner.py — 空き時間に、仕事を1つだけ走らせる（1回の呼び出し＝1回の判断）

  1. idle_gate で「空いているか」を判定（見送りなら、理由を記録して終わり）
  2. 1時間に走らせる数の上限を確認
  3. task_board.pick_next で、次の仕事を選ぶ（人間の依頼 → 常設の優先順）
  4. 仕事の要求する無操作の長さ（長い仕事は45〜60分）を、gate に照らす
  5. 走らせて（タイムアウトつき）、記録する

使い方:
  python idle_runner.py --status     今の判定と、次にやる仕事を表示（何も走らせない）
  python idle_runner.py --once       1回の判断を実行（デーモンから10分おきに呼ぶ想定）
デーモン組み込み: village_daemon が10分おきに、待ち行列が空のときだけ tick() を行列の中で呼ぶ
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import idle_gate
import task_board

BASE = Path(__file__).resolve().parent
PYTHON = sys.executable
LOG = task_board.IDLE_DIR / "idle_runner.log"


def _log(msg: str) -> None:
    line = f"{task_board._now()} {msg}"
    print(line, flush=True)
    try:
        task_board._ensure()
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def status(next_slot_in_min=None, daemon_busy=False) -> dict:
    gate = idle_gate.check(next_slot_in_min=next_slot_in_min, daemon_busy=daemon_busy)
    job = task_board.pick_next(idle_min=gate["idle_min"] or 0)
    return {"gate": gate, "next": job, "hourly": task_board.hourly_count(),
            "standing": task_board.standing_status(), "queue": task_board.load_queue()}


def tick(next_slot_in_min=None, daemon_busy=False, runner=None) -> dict:
    gate = idle_gate.check(next_slot_in_min=next_slot_in_min, daemon_busy=daemon_busy)
    if not gate["ok"]:
        _log("見送り: " + " / ".join(gate["reasons"]))
        return {"ran": False, "why": gate["reasons"]}
    if task_board.hourly_count() >= task_board.HOURLY_CAP:
        _log(f"見送り: 1時間の上限（{task_board.HOURLY_CAP}件）")
        return {"ran": False, "why": ["1時間の上限"]}
    # 次の固定枠の5分前までに終わる仕事だけ選ぶ（長い仕事が固定枠を遅らせないため）
    max_sec = None if next_slot_in_min is None else max(0, (next_slot_in_min - 5) * 60)
    job = task_board.pick_next(idle_min=gate["idle_min"] or 0, max_timeout=max_sec)
    if not job:
        _log("やる仕事が無い（長い仕事は、無操作・次の枠までの時間が足りず見送り中のものを含む）")
        return {"ran": False, "why": ["やる仕事が無い"]}
    _log(f"開始: {job['title']}（{job['source']}）")
    t0 = time.time()
    try:
        if runner:
            rc, out = runner(job)
        else:
            r = subprocess.run([PYTHON, job["script"], *job["args"]], cwd=str(BASE), capture_output=True,
                               timeout=job["timeout"], env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            rc, out = r.returncode, r.stdout.decode("utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        rc, out = -1, "タイムアウト"
    ok = (rc == 0) and (job["ok_marker"] in out if job["ok_marker"] else True)
    note = out.strip().splitlines()[0] if out.strip() else ""
    task_board.record_run(job, ok, time.time() - t0, note)
    _log(f"終了: {job['title']} → {'成功' if ok else '失敗'}（{time.time() - t0:.0f}秒） {note[:80]}")
    return {"ran": True, "ok": ok, "job": job["id"]}


def main(argv: list[str]) -> int:
    if "--once" in argv:
        tick()
        return 0
    s = status()
    g = s["gate"]
    print("判定:", "空いている" if g["ok"] else "見送り", g["reasons"], f"（無操作={g['idle_min']}, GPU={g['gpu']}）")
    n = s["next"]
    print("次の仕事:", f"{n['title']}（{n['source']}）" if n else "なし", f"／ 直近1時間の実行 {s['hourly']}件")
    print("常設の仕事:")
    for r in s["standing"]:
        print(f"  [{r['prio']:>2}] {r['title']}: {'やれる' if r['eligible'] else r['why']}")
    waiting = [j for j in s["queue"] if j["status"] == "waiting"]
    print(f"人間の依頼（待ち）: {len(waiting)}件")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
