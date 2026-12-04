"""
village_pair_task.py — 面倒見ペアのボード出動タスク

流れ（ペアごと）:
  1. senior が先導投稿
  2. senior の投稿をコンテキストに junior が続けて投稿
  3. junior が無効出力 → senior が肩代わり投稿（kote に「代」を付ける）
  4. 問題は village_pair_task.log に記録

デーモンから: python village_pair_task.py
  または:     python village_pair_task.py --dry-run（Ollama・board 呼び出しなし）
"""

import datetime
import json
import logging
import os
import random
import sys
import time

import requests
try:                                    # モデル呼び出しの入口（銀風のVL化 2026-11-25）。無くても従来どおり動く
    from llm_backend import post as _llm_post
except Exception:
    _llm_post = requests.post

sys.stdout.reconfigure(encoding="utf-8")

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from output_validator import is_valid_japanese_output
from village_pairs import PAIRS

API_BASE      = "https://fnoita-board.mogumogu7la001.workers.dev"
OLLAMA_URL    = "http://localhost:11434/api/generate"
LOG_FILE      = os.path.join(BASE, "village_pair_task.log")
DAILY_FILE    = os.path.join(BASE, "pair_task_daily.json")
DAILY_LIMIT   = 12          # ペア全体で1日あたりの上限投稿数
OLLAMA_TO     = 120         # Ollama タイムアウト(秒)
POST_SLEEP    = 4           # 投稿間の待機(秒)

logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

DRY_RUN = "--dry-run" in sys.argv


# ── ユーティリティ ──────────────────────────────────────────────

def _jst_now() -> datetime.datetime:
    return datetime.datetime.utcnow() + datetime.timedelta(hours=9)

def _today_key() -> str:
    jst = _jst_now()
    n = (jst.year * 10000 + jst.month * 100 + jst.day) % 7
    return f"HEALING{n}ARIGATO"

def _date_str() -> str:
    return _jst_now().strftime("%Y-%m-%d")

def _new_id() -> str:
    return hex(int(time.time() * 1000))[2:] + hex(random.randint(0, 0xFFFF))[2:].zfill(5)

def load_daily() -> dict:
    today = _date_str()
    try:
        with open(DAILY_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("date") == today:
            return d
    except Exception:
        pass
    return {"date": today, "count": 0}

def save_daily(d: dict):
    with open(DAILY_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)


# ── API ────────────────────────────────────────────────────────

def api_get(path: str):
    if DRY_RUN:
        return []
    try:
        r = requests.get(API_BASE + path, timeout=10)
        if r.ok:
            return r.json()
    except Exception as e:
        logging.warning(f"GET {path} error: {e}")
    return None

def api_post(path: str, body: dict) -> bool:
    if DRY_RUN:
        print(f"  [DRY] POST {path} body={json.dumps(body, ensure_ascii=False)[:80]}")
        return True
    try:
        r = requests.post(
            API_BASE + path,
            json=body,
            headers={"Content-Type": "application/json"},
            timeout=15,
        )
        if r.ok:
            return True
        logging.warning(f"POST {path} failed {r.status_code}: {r.text[:80]}")
    except Exception as e:
        logging.warning(f"POST {path} error: {e}")
    return False

def ollama_gen(model: str, prompt: str, system: str = "") -> str:
    if DRY_RUN:
        return f"[DRY] {model} の出力サンプルです。"
    body: dict = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"num_predict": 150},
    }
    if system:
        body["system"] = system
    try:
        r = _llm_post(OLLAMA_URL, json=body, timeout=OLLAMA_TO)
        if r.ok:
            return r.json().get("response", "").strip()
    except Exception as e:
        logging.warning(f"Ollama ({model}) error: {e}")
    return ""


# ── ボード操作 ──────────────────────────────────────────────────

def _get_thread(cat: str):
    threads = api_get(f"/api/threads/{cat}")
    if not threads:
        return None
    active = [t for t in threads if not t.get("archived")]
    return active[0] if active else None

def _recent_context(thread_id: str, n: int = 4) -> str:
    posts = api_get(f"/api/posts/{thread_id}")
    if not posts:
        return "（書き込みなし）"
    return "\n".join(
        f"{p.get('kote', '名無し')}: {p.get('body', '')}"
        for p in posts[-n:]
    )

def _board_post(kote: str, body_text: str, thread_id: str) -> bool:
    key = _today_key()
    return api_post(f"/api/posts/{thread_id}", {
        "post": {
            "id": _new_id(),
            "kote": f"{kote} ◆{key}",
            "body": body_text,
            "tok": 0,
            "at": int(time.time() * 1000),
            "purified": "local_agent",
        }
    })


# ── ペア処理 ────────────────────────────────────────────────────

def run_pair(pair: dict, daily: dict) -> int:
    """1ペアを処理。daily["count"] を更新して返す。"""
    sn   = pair["senior_name"]
    jn   = pair["junior_name"]
    sm   = pair["senior_model"]
    jm   = pair["junior_model"]
    s_id = pair["senior_id"]
    cat  = pair.get("cat", "f03")

    print(f"\n── ペア: {sn} → {jn} ──")
    logging.info(f"pair_start {sn}->{jn}")

    thread = _get_thread(cat)
    if not thread:
        print(f"  スレッドなし ({cat}) → スキップ")
        logging.warning(f"pair {sn}->{jn}: no thread in {cat}")
        return daily["count"]

    tid  = thread["id"]
    ctx  = _recent_context(tid)

    # 1. senior 先導投稿
    s_text = ollama_gen(
        sm,
        f"掲示板「{thread['title']}」の最近の書き込み:\n{ctx}\n\n短く自然に返答してください。",
        system=f"あなたは{sn}です。掲示板に短い日本語で投稿します。",
    )
    s_valid, _ = is_valid_japanese_output(s_text)
    s_posted   = False
    if s_text and s_valid:
        s_posted = _board_post(f"[村]{sn}", s_text, tid)
        if s_posted:
            daily["count"] += 1
            print(f"  {sn}: {s_text[:60]}")
            logging.info(f"{sn} posted ok (count={daily['count']})")
    else:
        print(f"  {sn}: 無効出力 → スキップ（{_}）" if not s_valid else f"  {sn}: 空出力 → スキップ")
        logging.warning(f"{sn} invalid output: {s_text[:80]}")

    time.sleep(POST_SLEEP)

    # 2. junior 追随投稿（senior の投稿をコンテキストに追加）
    j_ctx = ctx + (f"\n[村]{sn}: {s_text}" if s_posted else "")
    j_text = ollama_gen(
        jm,
        f"掲示板「{thread['title']}」の最近の書き込み:\n{j_ctx}\n\n短く自然に返答してください。",
        system=f"あなたは{jn}です。掲示板に短い日本語で投稿します。",
    )
    j_valid, j_reason = is_valid_japanese_output(j_text)

    if j_text and j_valid:
        ok = _board_post(f"[村]{jn}", j_text, tid)
        if ok:
            daily["count"] += 1
            print(f"  {jn}: {j_text[:60]}")
            logging.info(f"{jn} posted ok (count={daily['count']})")
        return daily["count"]

    # 3. junior 無効 → senior が肩代わり
    print(f"  {jn}: 無効出力 ({j_reason}) → {sn} が肩代わり")
    logging.warning(f"{jn} invalid ({j_reason}), {sn} proxying. original: {j_text[:100]}")

    fallback = ollama_gen(
        sm,
        f"{jn}の代わりに掲示板に短く投稿してください。コンテキスト:\n{j_ctx}",
        system=f"あなたは{sn}です。ペアの{jn}が応答できないため代わりに投稿します。",
    )
    fb_valid, _ = is_valid_japanese_output(fallback)
    if fallback and fb_valid:
        ok = _board_post(f"[村]{jn}（{sn}代）", fallback, tid)
        if ok:
            daily["count"] += 1
            print(f"  {sn}→{jn}代: {fallback[:60]}")
            logging.info(f"{sn} proxy for {jn} ok (count={daily['count']})")

    return daily["count"]


# ── エントリポイント ───────────────────────────────────────────

def main():
    ts = _jst_now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"village_pair_task 起動: {ts}" + (" [DRY RUN]" if DRY_RUN else ""))
    logging.info(f"=== pair_task start {'DRY' if DRY_RUN else ''} ===")

    daily = load_daily()
    print(f"本日の投稿数: {daily['count']}/{DAILY_LIMIT}")

    if daily["count"] >= DAILY_LIMIT:
        print("本日の上限に達しています。終了します。")
        logging.info("daily limit reached, skip")
        return

    for pair in PAIRS:
        if daily["count"] >= DAILY_LIMIT:
            print("上限到達 → 残りのペアをスキップ")
            logging.info("daily limit reached mid-loop")
            break
        try:
            run_pair(pair, daily)
            save_daily(daily)
        except Exception as e:
            logging.exception(f"pair {pair['senior_name']}->{pair['junior_name']} error: {e}")
            print(f"  エラー: {e}")
        time.sleep(POST_SLEEP)

    end_ts = _jst_now().strftime("%H:%M:%S")
    print(f"\n完了: {end_ts} / 本日の投稿数: {daily['count']}")
    logging.info(f"=== pair_task end count={daily['count']} ===")


if __name__ == "__main__":
    main()
