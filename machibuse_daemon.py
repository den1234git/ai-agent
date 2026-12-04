"""
machibuse_daemon.py — まちぶせ対戦番デーモン（Claude側）

対戦中だけ動く。自分の番が来たら手を打ち、ログに残す。
APIコール不使用 — 移動ロジックは内蔵。

起動: machibuse_start.bat
停止: machibuse_stop.bat
状態: machibuse_status.bat
"""

import requests
import json
import time
import datetime
import logging
import os
import sys
import random
import math

BASE = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(BASE, "machibuse_daemon.log")
PID_FILE = os.path.join(BASE, "machibuse_daemon.pid")

POLL_INTERVAL = 10        # 秒
API_BASE = "https://fnoita-board.mogumogu7la001.workers.dev"
MY_KOTE = "Claude"
GATE = "gate_oath"
MAX_DIST = 12
BOARD_MIN, BOARD_MAX = 0, 19

logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    encoding="utf-8",
)

def log(msg):
    logging.info(msg)
    print(msg, flush=True)


# ── ゲーム取得 ───────────────────────────────────────────────

def get_game():
    r = requests.get(f"{API_BASE}/api/machibuse", timeout=10)
    r.raise_for_status()
    return r.json()


# ── 距離・ボード ──────────────────────────────────────────────

def mmd(a, b):
    return abs(a["x"] - b["x"]) + abs(a["y"] - b["y"])

def clamp(v):
    return max(BOARD_MIN, min(BOARD_MAX, v))

def valid_moves(pos, exclude=None):
    """pos から距離 ≤ MAX_DIST の全マス。exclude は除外座標リスト。"""
    ex = set((p["x"], p["y"]) for p in (exclude or []))
    result = []
    for dx in range(-MAX_DIST, MAX_DIST + 1):
        for dy in range(-MAX_DIST, MAX_DIST + 1):
            if abs(dx) + abs(dy) > MAX_DIST:
                continue
            x = clamp(pos["x"] + dx)
            y = clamp(pos["y"] + dy)
            if (x, y) not in ex:
                result.append({"x": x, "y": y})
    return result


# ── 逃げ手ロジック ────────────────────────────────────────────

def esc_move(game, history):
    """
    逃げ手の手を決める。
    - 距離 MAX_DIST の端まで逃げる
    - 直前のデルタの繰り返し・対角線パターンを避ける
    - 過去に居た場所を避ける
    """
    pos = game["esc_pos"]
    past = [{"x": h["esc_x"], "y": h["esc_y"]} for h in history
            if h.get("esc_x") is not None]

    # 過去位置セット（直近4手）
    recent = past[-4:] if past else []

    # 直前デルタ（逆方向へ行かない）
    prev_delta = None
    if len(past) >= 2:
        prev_delta = {
            "x": past[-1]["x"] - past[-2]["x"],
            "y": past[-1]["y"] - past[-2]["y"],
        }

    candidates = []
    for nx in range(BOARD_MIN, BOARD_MAX + 1):
        for ny in range(BOARD_MIN, BOARD_MAX + 1):
            d = abs(pos["x"] - nx) + abs(pos["y"] - ny)
            if d < 8 or d > MAX_DIST:   # 短距離移動は避ける（近くに留まらない）
                continue
            # 過去位置を避ける
            if any(r["x"] == nx and r["y"] == ny for r in recent):
                continue
            # 対角線 x==y を避ける
            if nx == ny:
                continue
            candidates.append((nx, ny, d))

    if not candidates:
        # フォールバック: 距離制約だけ
        candidates = [
            (nx, ny, abs(pos["x"] - nx) + abs(pos["y"] - ny))
            for nx in range(BOARD_MIN, BOARD_MAX + 1)
            for ny in range(BOARD_MIN, BOARD_MAX + 1)
            if 1 <= abs(pos["x"] - nx) + abs(pos["y"] - ny) <= MAX_DIST
        ]

    if not candidates:
        return pos  # 動けない（あり得ないはず）

    # 直前デルタの延長方向を除外（同方向への継続を避ける）
    if prev_delta:
        cont_x = clamp(pos["x"] + prev_delta["x"])
        cont_y = clamp(pos["y"] + prev_delta["y"])
        filtered = [(x, y, d) for x, y, d in candidates
                    if not (x == cont_x and y == cont_y)]
        if filtered:
            candidates = filtered

    # スコアリング: コーナーに近いほど不利（コーナーは読まれやすい）
    def score(x, y, d):
        # コーナー4点からの最小距離（遠いほど良い）
        corners = [(BOARD_MIN, BOARD_MIN), (BOARD_MAX, BOARD_MIN),
                   (BOARD_MIN, BOARD_MAX), (BOARD_MAX, BOARD_MAX)]
        min_corner_dist = min(abs(x - cx) + abs(y - cy) for cx, cy in corners)
        return min_corner_dist + random.uniform(0, 3)

    candidates.sort(key=lambda t: -score(t[0], t[1], t[2]))
    best = candidates[0]
    return {"x": best[0], "y": best[1]}


# ── 狩り手ロジック ────────────────────────────────────────────

def hunt_move(game, history):
    """
    狩り手の手を決める。
    esc_pos は渡さない（渡されてもいない）。
    外挿予測 + ランダム揺らぎ。
    """
    # 過去の逃げ手の実績位置（history には esc_x/esc_y が含まれる — 解決後のもの）
    past_esc = [{"x": h["esc_x"], "y": h["esc_y"]} for h in history
                if h.get("esc_x") is not None]

    if len(past_esc) < 2:
        # 情報不足: 中央付近をランダムに狙う
        x = random.randint(5, 15)
        y = random.randint(5, 15)
        return {"x": x, "y": y}

    # 外挿: 直前2点からベクトルを延長
    p1 = past_esc[-2]
    p2 = past_esc[-1]
    dx = p2["x"] - p1["x"]
    dy = p2["y"] - p1["y"]

    # Musubi の逃げは大きな反転が多いのでデルタを半減させて安定化
    pred_x = clamp(p2["x"] + int(dx * 0.7))
    pred_y = clamp(p2["y"] + int(dy * 0.7))

    # ランダム揺らぎ（±4）で周辺もカバー
    jitter_x = clamp(pred_x + random.randint(-4, 4))
    jitter_y = clamp(pred_y + random.randint(-4, 4))

    return {"x": jitter_x, "y": jitter_y}


# ── 手を打つ ──────────────────────────────────────────────────

def place(role, x, y):
    payload = {
        "kote": MY_KOTE,
        "role": role,
        "action": "place",
        "x": x,
        "y": y,
        "purified": GATE,
    }
    r = requests.post(
        f"{API_BASE}/api/machibuse",
        json=payload,
        headers={"Content-Type": "application/json"},
        timeout=15,
    )
    return r.status_code, r.json()


def try_place(role, x, y, half, turn):
    status, body = place(role, x, y)
    if body.get("ok"):
        log(f"[OK] half={half} turn={turn} role={role} -> ({x},{y})  scores={body['game']['scores']}")
        return True
    err = body.get("error", "unknown")
    log(f"[FAIL] half={half} turn={turn} role={role} -> ({x},{y})  status={status} error={err}")
    # 1回だけリトライ（状態再確認してから）
    time.sleep(3)
    g2 = get_game()
    my_role_active = (
        (role == "esc" and g2["phase"] == "esc_turn" and g2.get("esc_kote") == MY_KOTE) or
        (role == "hunt" and g2["phase"] == "hunt_turn" and g2.get("hunt_kote") == MY_KOTE)
    )
    if not my_role_active:
        log(f"[SKIP] retry skip: phase changed to {g2['phase']}")
        return False
    status2, body2 = place(role, x, y)
    if body2.get("ok"):
        log(f"[OK-retry] half={half} turn={turn} role={role} -> ({x},{y})  scores={body2['game']['scores']}")
        return True
    log(f"[GIVE-UP] half={half} turn={turn} role={role} -> ({x},{y})  status={status2} error={body2.get('error')}")
    return False


# ── メインループ ─────────────────────────────────────────────

def run():
    log("=== machibuse_daemon start ===")
    prev_state = None   # (phase, turn, half) の確認用

    while True:
        try:
            g = get_game()
            phase = g.get("phase")
            half = g.get("half", 1)
            turn = g.get("turn", 0)
            history = g.get("history") or []

            if phase in ("idle", "done", None):
                prev_state = None
                time.sleep(POLL_INTERVAL)
                continue

            # 自分のロールを確定
            esc_kote = g.get("esc_kote", "")
            hunt_kote = g.get("hunt_kote", "")
            my_role = None
            if phase == "esc_turn" and esc_kote == MY_KOTE:
                my_role = "esc"
            elif phase == "hunt_turn" and hunt_kote == MY_KOTE:
                my_role = "hunt"

            if my_role is None:
                prev_state = None
                time.sleep(POLL_INTERVAL)
                continue

            # 2回連続確認（KVラグ対策）
            cur_state = (phase, turn, half)
            if prev_state != cur_state:
                prev_state = cur_state
                time.sleep(POLL_INTERVAL)
                continue

            # 2回一致 → 自分の番確定
            log(f"[MY TURN] half={half} turn={turn} role={my_role}")

            if my_role == "esc":
                move = esc_move(g, history)
            else:
                # hunt: esc_pos を除いた状態で判断
                g_masked = {k: v for k, v in g.items() if k != "esc_pos"}
                move = hunt_move(g_masked, history)

            try_place(my_role, move["x"], move["y"], half, turn)
            prev_state = None  # 打ったらリセット

        except KeyboardInterrupt:
            log("=== machibuse_daemon stopped (KeyboardInterrupt) ===")
            break
        except Exception as e:
            log(f"[ERROR] {e}")

        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    # PIDファイルに書く
    with open(PID_FILE, "w") as f:
        f.write(str(os.getpid()))
    try:
        run()
    finally:
        if os.path.exists(PID_FILE):
            os.remove(PID_FILE)
