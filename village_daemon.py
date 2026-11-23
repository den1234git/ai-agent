"""
village_daemon.py — Windowsサービスとして常駐するスケジューラー

毎日 02:30 → yosouya_jobs.py keiba_guild today（外部予想サイトの記録と、競馬ギルドの合議予想。25分で切り上げ）
毎日 03:00 → honeypot_sync.py（ハニーポットログをローカルに同期）
毎日 03:00 / 03:05 / 03:10 → free_memo.py turn（神楽・理明・愛慧の自由メモ。神楽は観察日記の直前）
毎日 03:00 / 03:20 / 03:40 → kagura_nightly.py（神楽・錬閃・文爺の観察日記）
毎日 04:00 → yosouya_jobs.py keiba_predict today（当日ぶんの競馬を予想。開催が無ければ何もしない）
毎日 05:00 → yosouya_jobs.py precursor（前震モニタリング）
毎日 06:00 → yosouya_jobs.py jishin（直近24hのM4以上を余震予測）
毎日 06:30 → yosouya_jobs.py precursor_resolve（前震の答え合わせ）
毎日 09:00 → village_study.py
毎日 11:00 → village_pair_task.py（面倒見ペア出動 — senior が先導・junior が追随）
毎日 12:00 → board_members_post（掲示板出動 1回目）
毎日 17:30 → yosouya_jobs.py keiba_resolve（競馬の答え合わせ。外部サイト・ギルドの照合と信頼度更新も）
毎日 18:00 → board_members_post（掲示板出動 2回目）
毎日 19:30 → yosouya_jobs.py keiba_resolve（17:30に結果が出てなかった分の拾い直し）
毎日 21:00 → board_news_cycle.py
毎日 22:00 → yosouya_jobs.py jishin_resolve（余震予測の答え合わせ）

ジョブは時刻が来たら待ち行列に入り、1本ずつ順番に走る。
  - 長いジョブ（競馬は数時間）の最中に来た予定も、飛ばさず後ろに並ぶ
  - 同時に2本走らないので Ollama の取り合いにならない
予想屋のジョブはサーバー(app.py)を立てず、スクリプトを直接起動して終わったら閉じる。
"""

import subprocess
import sys
import time
import datetime
import os
import logging
import locale
import queue
import threading

BASE = os.path.dirname(os.path.abspath(__file__))
PYTHON = sys.executable

LOG_FILE = os.path.join(BASE, "village_daemon.log")
logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

BOARD_MEMBERS_SCRIPT = "village_board_members.py"
YOSOUYA_JOBS = "yosouya_jobs.py"

# timeout は秒。省略時は 3600。
SCHEDULE = [
    # 競馬ギルド：外部予想サイト3つを記録し、村人が相談して当日ぶんの村の予想を出す（開催のない日は数秒で終わる）。
    # 25分を過ぎたら次のレースを始めずに切り上げ、03:00 の神楽の夜間処理に場所を空ける。
    {"hour":  2, "minute": 30, "script": YOSOUYA_JOBS, "args": ["keiba_guild", "today"], "key": "keiba_guild",
     "timeout": 50 * 60},
    {"hour":  2, "minute": 50, "script": "kyozai_sync.py",     "key": "kyozai_sync",
    "timeout": 300},
    {"hour":  3, "minute":  0, "script": "honeypot_sync.py",    "key": "hp_sync"},
    # 自由メモ：その住人の番の最初に、自分のメモ帳だけを開いて読み書きする（1回1分ほど。書かなくてもよい）。
    # 神楽は観察日記の直前。理明・愛慧は夜間枠が無いので、ここに短い枠を作る。失敗しても rc=0 で後ろを止めない。
    {"hour":  3, "minute":  0, "script": "free_memo.py", "args": ["turn", "神楽"], "key": "free_memo_kagura",
     "timeout": 120},
    {"hour":  3, "minute":  0, "script": r"F:\kagura\kagura_nightly.py", "abs": True, "key": "kagura_nightly",
     "timeout": 3600},   # 神楽の観察日記(8B)。同時刻のhp_sync・自由メモの後ろに並ぶ
    {"hour":  3, "minute":  5, "script": "free_memo.py", "args": ["turn", "理明"], "key": "free_memo_rimei",
     "timeout": 120},
    {"hour":  3, "minute": 10, "script": "free_memo.py", "args": ["turn", "愛慧"], "key": "free_memo_aie",
     "timeout": 120},
    {"hour":  3, "minute": 20, "script": r"F:\kagura\kagura_nightly.py", "abs": True, "args": ["qwen25-coder-14b"],
     "key": "kagura_nightly_rensen", "timeout": 3600},   # 錬閃の観察日記(qwen2.5-coder:14b)
    {"hour":  3, "minute": 40, "script": r"F:\kagura\kagura_nightly.py", "abs": True, "args": ["deepseek-r1-32b"],
     "key": "kagura_nightly_bunji", "timeout": 3600},   # 文爺の観察日記(deepseek-r1:32b)
    # 競馬は当日の朝に当日ぶんを予想する（開催のない日は数秒で終わる）。
    # 36レースで1〜3時間かかるので、開催日は 5:00/6:00/6:30 の地震ジョブがこの後ろで待つことがある。
    {"hour":  4, "minute":  0, "script": YOSOUYA_JOBS, "args": ["keiba_predict", "today"], "key": "keiba_predict",
     "timeout": 4 * 3600},
    {"hour":  5, "minute":  0, "script": YOSOUYA_JOBS, "args": ["precursor"],         "key": "precursor"},
    {"hour":  6, "minute":  0, "script": YOSOUYA_JOBS, "args": ["jishin"],            "key": "jishin",
     "timeout": 2 * 3600},
    {"hour":  6, "minute": 30, "script": YOSOUYA_JOBS, "args": ["precursor_resolve"], "key": "precursor_resolve"},
    {"hour":  9, "minute":  0, "script": "village_study.py",    "key": "study"},
    # 面倒見ペア: senior が先導投稿 → junior が追随。junior が無効出力なら senior が肩代わり。
    {"hour": 11, "minute":  0, "script": "village_pair_task.py", "key": "pair_task",
     "timeout": 30 * 60},
    {"hour": 12, "minute":  0, "script": BOARD_MEMBERS_SCRIPT,  "key": "board_am"},
    {"hour": 17, "minute": 30, "script": YOSOUYA_JOBS, "args": ["keiba_resolve"],     "key": "keiba_resolve"},
    {"hour": 18, "minute":  0, "script": BOARD_MEMBERS_SCRIPT,  "key": "board_pm"},
    {"hour": 19, "minute": 30, "script": YOSOUYA_JOBS, "args": ["keiba_resolve"],     "key": "keiba_resolve2"},
    {"hour": 21, "minute":  0, "script": "board_news_cycle.py", "key": "news"},
    {"hour": 22, "minute":  0, "script": YOSOUYA_JOBS, "args": ["jishin_resolve"],    "key": "jishin_resolve"},
    {"hour": 15, "minute": 0, "script": "seisaku_auto.py", "key": "seisaku_auto", "timeout": 3600},
]

# 予定時刻からこの分数以内なら実行する（デーモンを昼に起動しても、朝の分をまとめて走らせない）
GRACE_MINUTES = 5

_ENC = locale.getpreferredencoding(False) or "utf-8"


def _safe(text: str) -> str:
    """ログファイルの文字コードで書けない文字を \\uXXXX に逃がす（書けないと行ごと落ちるため）。"""
    try:
        return text.encode(_ENC, errors="backslashreplace").decode(_ENC)
    except Exception:
        return text.encode("ascii", errors="backslashreplace").decode("ascii")


def run_script(script: str, abs_path: bool = False, args=None, timeout: int = 3600):
    path = script if abs_path else os.path.join(BASE, script)
    args = list(args or [])
    label = " ".join([script] + args)
    logging.info(f"START {label}")
    try:
        result = subprocess.run(
            [PYTHON, path] + args,
            cwd=BASE,
            timeout=timeout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        logging.info(f"END {label} (rc={result.returncode})")
        if result.stdout:
            logging.info(_safe(result.stdout[-2000:]))
        if result.stderr:
            logging.warning(_safe(result.stderr[-500:]))
    except subprocess.TimeoutExpired:
        logging.error(f"TIMEOUT {label}")
    except Exception as e:
        logging.error(_safe(f"ERROR {label}: {e}"))


def due_jobs(now: datetime.datetime, ran_today: dict) -> list:
    """いま走らせるべきジョブを返し、ran_today に印を付ける。"""
    today = now.date()
    due = []
    for job in SCHEDULE:
        key = job["key"]
        if ran_today.get(key) == today:
            continue
        sched = now.replace(hour=job["hour"], minute=job["minute"], second=0, microsecond=0)
        late = (now - sched).total_seconds()
        if 0 <= late < GRACE_MINUTES * 60:
            ran_today[key] = today
            due.append(job)
    return due


def _worker(q: "queue.Queue"):
    while True:
        job = q.get()
        try:
            run_script(
                job["script"],
                abs_path=job.get("abs", False),
                args=job.get("args"),
                timeout=job.get("timeout", 3600),
            )
        except Exception as e:  # ここで落ちると以後のジョブが全部止まるので握る
            logging.error(_safe(f"WORKER ERROR {job.get('key')}: {e}"))
        finally:
            q.task_done()


def main():
    logging.info("village_daemon 起動")
    ran_today = {}  # key → date
    q: "queue.Queue" = queue.Queue()
    threading.Thread(target=_worker, args=(q,), daemon=True).start()

    while True:
        now = datetime.datetime.now()
        for job in due_jobs(now, ran_today):
            waiting = q.unfinished_tasks
            if waiting:
                logging.info(f"QUEUE {job['key']}（先に {waiting} 本あり）")
            q.put(job)

        time.sleep(30)  # 30秒ごとに時刻チェック


if __name__ == "__main__":
    main()
