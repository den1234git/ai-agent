"""
village_daemon.py — Windowsサービスとして常駐するスケジューラー

毎日 02:30 → yosouya_jobs.py keiba_guild today（外部予想サイトの記録と、競馬ギルドの合議予想。25分で切り上げ）
毎日 02:55 → la_scripts_sync.py（ムスビの配布棚からスクリプトをコピー。実行はしない）
毎日 03:00 → honeypot_sync.py（ハニーポットログをローカルに同期）
毎日 03:00 / 03:05 / 03:10 / 03:15 / 03:50 → free_memo.py turn（自由メモ。14体一斉配布 2026-12-02。神楽は観察日記の直前、錬閃も 03:20 の日記の前。残りは 03:50 に小さい順→文爺）
毎日 03:00 / 03:20 / 03:40 → kagura_nightly.py（神楽・錬閃・文爺の観察日記）
毎日 04:00 → yosouya_jobs.py keiba_predict today（当日ぶんの競馬を予想。開催が無ければ何もしない）
毎日 05:00 → yosouya_jobs.py precursor（前震モニタリング）
毎日 06:00 → yosouya_jobs.py jishin（直近24hのM4以上を余震予測）
毎日 06:30 → yosouya_jobs.py precursor_resolve（前震の答え合わせ）
毎日 06:40 → jishin_alert.py（余震予測で震度5以上が出ていたら、ムスビへ Git で知らせる。出ていなければ何もしない）
毎日 09:00 → village_study.py
毎日 11:00 → village_pair_task.py（面倒見ペア出動 — senior が先導・junior が追随）
毎日 12:00 → board_members_post（掲示板出動 1回目）
毎日 12:10 → meeting_002.py（会議002。実施済みなら何もしない）
毎日 17:30 → yosouya_jobs.py keiba_resolve（競馬の答え合わせ。外部サイト・ギルドの照合と信頼度更新も）
毎日 18:00 → board_members_post（掲示板出動 2回目）
毎日 19:30 → yosouya_jobs.py keiba_resolve（17:30に結果が出てなかった分の拾い直し）
毎日 21:00 → board_news_cycle.py
毎日 22:00 → yosouya_jobs.py jishin_resolve（余震予測の答え合わせ）
毎週水曜 23:00 → exam34_weekly.py（村のモデル試験3・4。全員に道具なしで解かせて解答を記録する。採点はムスビ側。打ち切り 02:00）

空き時間の仕事: 10分おきに、待ち行列が空のときだけ「空き判定→仕事を1つ」を行列の中で走らせる（idle_runner.tick）。
  人間が操作中・ゲーム中・次の固定枠が近い、のときは何もしない。止めるときは F:\\kagura\\idle\\idle_off.flag を置く。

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
from pathlib import Path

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
    # ムスビの配布棚（den1234git/la-scripts）→ server へコピーするだけ。実行はしない。
    {"hour":  2, "minute": 55, "script": "la_scripts_sync.py", "key": "la_scripts_sync",
     "timeout": 120},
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
     "key": "kagura_nightly_bunji", "timeout": 6000},   # 文爺の観察日記(deepseek-r1:32b)。終わるまで待つ（12/9）。侵食は overrun.log に残る
    # 自由メモ：残りの11体（2026-12-02 に14体一斉配布）。同じ時刻に並べて、直列の行列で小さい順→文爺の順に走る。
    # 神楽・理明・愛慧は 03:00〜03:10 の枠のまま。文爺（32B）は 1 回に数分〜十数分かかるので timeout を長く取る。
    {"hour":  3, "minute": 50, "script": "free_memo.py", "args": ["turn", "星月"], "key": "free_memo_hoshizuki",
     "timeout": 300},
    {"hour":  3, "minute": 50, "script": "free_memo.py", "args": ["turn", "磐礎"], "key": "free_memo_iwao_base",
     "timeout": 300},
    {"hour":  3, "minute": 50, "script": "free_memo.py", "args": ["turn", "青空"], "key": "free_memo_aozora",
     "timeout": 300},
    {"hour":  3, "minute": 50, "script": "free_memo.py", "args": ["turn", "翠風"], "key": "free_memo_suifu",
     "timeout": 300},
    {"hour":  3, "minute": 50, "script": "free_memo.py", "args": ["turn", "蒼電"], "key": "free_memo_soden",
     "timeout": 300},
    {"hour":  3, "minute": 50, "script": "free_memo.py", "args": ["turn", "銀風"], "key": "free_memo_ginpu",
     "timeout": 300},
    {"hour":  3, "minute": 50, "script": "free_memo.py", "args": ["turn", "否問"], "key": "free_memo_hitoi",
     "timeout": 300},
    {"hour":  3, "minute": 50, "script": "free_memo.py", "args": ["turn", "夕凪"], "key": "free_memo_yuunagi",
     "timeout": 300},
    {"hour":  3, "minute": 50, "script": "free_memo.py", "args": ["turn", "巌"], "key": "free_memo_iwao",
     "timeout": 300},
    {"hour":  3, "minute": 50, "script": "free_memo.py", "args": ["turn", "文爺"], "key": "free_memo_bunji",
     "timeout": 1500},
    {"hour":  3, "minute": 15, "script": "free_memo.py", "args": ["turn", "錬閃"], "key": "free_memo_rensen",
     "timeout": 300},   # 錬閃は日記(03:20)の前に自分の番
    # 競馬は当日の朝に当日ぶんを予想する（開催のない日は数秒で終わる）。
    # 36レースで1〜3時間かかるので、開催日は 5:00/6:00/6:30 の地震ジョブがこの後ろで待つことがある。
    {"hour":  4, "minute":  0, "script": YOSOUYA_JOBS, "args": ["keiba_predict", "today"], "key": "keiba_predict",
     "timeout": 4 * 3600},
    {"hour":  5, "minute":  0, "script": YOSOUYA_JOBS, "args": ["precursor"],         "key": "precursor"},
    {"hour":  6, "minute":  0, "script": YOSOUYA_JOBS, "args": ["jishin"],            "key": "jishin",
     "timeout": 2 * 3600},
    {"hour":  6, "minute": 30, "script": YOSOUYA_JOBS, "args": ["precursor_resolve"], "key": "precursor_resolve"},
    # 余震予測で震度5以上が出ていたら、配達リポジトリ（den1234git/la-reports）の reports/alerts/ へ送る。
    # jishin(06:00) の後ろに並ぶ。出ていなければ数秒で終わる。失敗しても rc=0 で後ろを止めない。
    {"hour":  6, "minute": 40, "script": "jishin_alert.py", "key": "jishin_alert", "timeout": 600},
    {"hour":  9, "minute":  0, "script": "village_study.py",    "key": "study"},
    # 面倒見ペア: senior が先導投稿 → junior が追随。junior が無効出力なら senior が肩代わり。
    {"hour": 11, "minute":  0, "script": "village_pair_task.py", "key": "pair_task",
     "timeout": 30 * 60},
    {"hour": 12, "minute":  0, "script": BOARD_MEMBERS_SCRIPT,  "key": "board_am"},
    # 会議001（教材001・全員ブラインド3問）。指示: kyozai/instructions/2026-11-24-meeting-001-go.md
    # 実施済みなら meeting_002.py は何もせず終わる（meeting_logs の *_meeting002.json が目印）。終わったらこの行は消してよい。
    {"hour": 12, "minute": 10, "script": "meeting_002.py", "key": "meeting002", "timeout": 2 * 3600},
    {"hour": 17, "minute": 30, "script": YOSOUYA_JOBS, "args": ["keiba_resolve"],     "key": "keiba_resolve"},
    {"hour": 18, "minute":  0, "script": BOARD_MEMBERS_SCRIPT,  "key": "board_pm"},
    {"hour": 19, "minute": 30, "script": YOSOUYA_JOBS, "args": ["keiba_resolve"],     "key": "keiba_resolve2"},
    {"hour": 21, "minute":  0, "script": "board_news_cycle.py", "key": "news"},
    {"hour": 22, "minute":  0, "script": YOSOUYA_JOBS, "args": ["jishin_resolve"],    "key": "jishin_resolve"},
    # 記憶力ゲームの日課（2026-12-11、上様の判断）：制作チーム3人は毎日、ほかの子は月〜土に1〜2人ずつ、日曜は14人全員。
    # 夜の予定（03:50 自由メモ・04:00 競馬予想）を遅らせないよう、昼の空き（会議 12:10 と制作 15:00 の間）に置く。
    # 平日は20〜40分、日曜は全員なので長い（制作 15:00 が後ろで待つことがある）。日曜は最後に週のまとめを書く。
    {"hour": 13, "minute": 30, "script": "kioku_daily.py", "args": ["daily"], "key": "kioku_daily",
     "timeout": 4 * 3600},
    {"hour": 15, "minute": 0, "script": "seisaku_auto.py", "key": "seisaku_auto", "timeout": 3600},
    # 宝探し（理明＝案内役／翠風＝探索者）＋広場の立ち寄り。初回の試運転は1周分だけ（2周目は記録を見てから）。
    # 番でなければ空振りするだけ（LLMも呼ばない）。手番は treasure_game.py が持つ。
    # ニュース(21:00)が長引いても、ジョブは直列キューに並ぶだけで飛ばない。
    # 設計: docs/宝探し_デーモン組み込み設計_20261123.md
    # 宝探しは「1晩に1局」（2026-11-27）: その晩のペアの局を発見か手数の上限（30手）まで通し、同じ枠で探索者が締める。
    # 始めた局は途中で切らないので、timeout は長めに取る（試験で11手約13分、上限30手なら約35分）。
    {"hour": 21, "minute": 10, "script": "treasure_game.py", "args": ["night"],        "key": "treasure_a1",  "timeout": 2 * 3600},
    {"hour": 21, "minute": 13, "script": "plaza.py",         "args": ["turn", "理明"],  "key": "plaza_rimei",  "timeout": 600},
    {"hour": 21, "minute": 22, "script": "plaza.py",         "args": ["visit", "神楽"], "key": "plaza_kagura", "timeout": 600},
    {"hour": 21, "minute": 25, "script": "plaza.py",         "args": ["visit", "愛慧"], "key": "plaza_aie",    "timeout": 600},
    # 配達（LA→ムスビ）: 固定リストの産物を den1234git/la-reports へ。1日1回、夜の遅い時間（既存の枠は動かさない）。
    # 会議の記録（meeting_logs）と消防チームの記録（shobo_team）も送る。失敗しても rc=0 で後ろを止めない。
    {"hour": 22, "minute": 30, "script": "la_deliver.py", "key": "la_deliver", "timeout": 600},
    # 村のモデル試験3（書き写し）・4（読み取り）の週次実行。水曜だけ（weekday=2）。道具なしで全員に解かせて解答を記録するだけ（採点は鍵のあるムスビ側）。
    # 22:30 の配達の後ろ。先行（宝探しなど）が長引いて 0:00 を過ぎてから始まる週は、走らせずに記録だけ残す。打ち切りは 02:00（競馬ギルド 02:30 の前）。
    # 解答は exam34_weekly/<日付>/ へ。木曜 22:30 の配達で reports/exam34/ へ届く。
    {"hour": 23, "minute": 0, "weekday": 2, "script": "exam34_weekly.py", "key": "exam34_weekly",
     "timeout": 3 * 3600 + 600},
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
        if "weekday" in job and now.weekday() != job["weekday"]:   # 曜日つきの枠（月0〜日6）。無ければ毎日
            continue
        sched = now.replace(hour=job["hour"], minute=job["minute"], second=0, microsecond=0)
        late = (now - sched).total_seconds()
        if 0 <= late < GRACE_MINUTES * 60:
            ran_today[key] = today
            due.append(job)
    return due


# ---- 空き時間の仕事 --------------------------------------------------------
IDLE_TICK_SEC = 10 * 60
IDLE_FLAG = Path(os.environ.get("IDLE_DIR", r"F:\kagura\idle")) / "idle_off.flag"


def minutes_to_next_slot(now: datetime.datetime):
    """いまから、次の固定枠の開始までの分数（SCHEDULE から計算）。"""
    best = None
    for job in SCHEDULE:
        for add in range(0, 8 if "weekday" in job else 2):
            t = now.replace(hour=job["hour"], minute=job["minute"], second=0, microsecond=0) + datetime.timedelta(days=add)
            if "weekday" in job and t.weekday() != job["weekday"]:
                continue
            if t > now:
                m = (t - now).total_seconds() / 60.0
                best = m if best is None else min(best, m)
                break
    return best


def idle_tick():
    """行列の中で呼ばれる（直列なので、固定ジョブと同時には走らない）。失敗しても握る。"""
    try:
        if IDLE_FLAG.exists():
            return
        import idle_runner  # 遅延 import（失敗しても固定ジョブは止めない）
        r = idle_runner.tick(next_slot_in_min=minutes_to_next_slot(datetime.datetime.now()), daemon_busy=False)
        if r.get("ran"):
            logging.info(f"IDLE {r.get('job')} → {'成功' if r.get('ok') else '失敗'}")
    except Exception as e:
        logging.error(_safe(f"IDLE ERROR: {e}"))


def _worker(q: "queue.Queue"):
    while True:
        job = q.get()
        try:
            if job.get("idle"):
                idle_tick()
                continue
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
    last_idle = time.time()  # 起動直後の10分は何もしない

    while True:
        now = datetime.datetime.now()
        # 空き時間の仕事: 行列が空で、前回から10分たったら、判断の1回分を行列に入れる
        if time.time() - last_idle >= IDLE_TICK_SEC and q.unfinished_tasks == 0:
            last_idle = time.time()
            q.put({"key": "idle_tick", "idle": True})
        for job in due_jobs(now, ran_today):
            waiting = q.unfinished_tasks
            if waiting:
                logging.info(f"QUEUE {job['key']}（先に {waiting} 本あり）")
            q.put(job)

        # 持ち主のいない頭（llama-server）の見回り（2026-12-10）。起こした処理が後始末をせずに終わると、
        # 頭がグラボとメモリに居座ってパソコンが落ちかけたため。5分使われていなければ止める。失敗しても予定には響かせない。
        try:
            import llm_backend
            for name in llm_backend.patrol_orphans():
                logging.info(_safe(f"見回り: 持ち主のいない頭を止めた（{name}）"))
        except Exception as e:
            logging.warning(_safe(f"見回りでエラー（続ける）: {e}"))

        time.sleep(30)  # 30秒ごとに時刻チェック


if __name__ == "__main__":
    main()
