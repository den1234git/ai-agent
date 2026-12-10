# -*- coding: utf-8 -*-
"""
task_board.py — 「空き時間にやってもらう仕事」の管理（優先順位つき）

仕事は2種類:
  ・常設の仕事（STANDING）: 優先順位・間隔・1日の上限・前提条件が決まっている。条件を満たすものから、優先順に1つ
  ・人間が入れた依頼（queue）: LAの画面のボタンから入れる。常設より先にやる。入れられるのは「型」だけ（TEMPLATES）
型にない文章（コピペ）は「依頼メモ」に残るだけで、実行されない（村の子に任意の実行をさせない原則）。

置き場所: F:\\kagura\\idle\\（git の外。環境変数 IDLE_DIR で変更可）
  jobs_queue.json（人間の依頼）／runs.jsonl（実行の記録）／memos.jsonl（依頼メモ）
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

HERE = Path(__file__).resolve().parent
IDLE_DIR = Path(os.environ.get("IDLE_DIR", r"F:\kagura\idle"))
QUEUE = "jobs_queue.json"
RUNS = "runs.jsonl"
MEMOS = "memos.jsonl"
FAIL_BACKOFF = 3          # 同じ仕事が今日3回続けて失敗したら、今日はもうやらない
HOURLY_CAP = 3            # 1時間に走らせる仕事の数の上限

JUNIORS = ["翠風", "蒼電", "磐礎", "青空", "銀風"]
SENIORS = ["理明", "愛慧", "否問", "神楽", "錬閃"]

# 人間が入れられる仕事の型（これ以外は入れられない）。script と args はここで決まる。
TEMPLATES = {
    "read_next": {"title": "後輩が、次の1部を読む", "script": "bookshelf_reader.py",
                  "params": {"who": JUNIORS}, "timeout": 900, "ok_marker": "] ok", "min_idle_min": 0},
    "reread":    {"title": "後輩が、先輩の返しを受けて読み直す", "script": "bookshelf_reader.py",
                  "params": {"who": JUNIORS}, "timeout": 900, "ok_marker": "] ok", "min_idle_min": 0},
    "care":      {"title": "先輩が、後輩の読みに返す", "script": "bookshelf_care.py",
                  "params": {"who": SENIORS}, "timeout": 900, "ok_marker": "] ok", "min_idle_min": 0},
    "check":     {"title": "否問が、覚え書き候補を本文と照合する", "script": "bookshelf_check.py",
                  "params": {}, "timeout": 600, "ok_marker": "] ok", "min_idle_min": 0},
    "count":     {"title": "磐礎が、本棚を数えて報告する", "script": "bookshelf_report.py",
                  "params": {}, "timeout": 600, "ok_marker": "", "min_idle_min": 0},
    "seisaku":   {"title": "制作チームが、ゲームを1本作る", "script": "seisaku_auto.py",
                  "params": {}, "timeout": 3600, "ok_marker": "", "min_idle_min": 45},
    "shobo":     {"title": "消防チーム（銀風＋神楽）が、点検票の確認の試運転を1回", "script": "shobo_team.py",
                  "params": {}, "timeout": 1800, "ok_marker": "] ok", "min_idle_min": 15},
    "shobo_odai": {"title": "消防チーム（銀風）が、ムスビのお題を1つ解く", "script": "shobo_team.py",
                  "params": {}, "timeout": 1200, "ok_marker": "] ok", "min_idle_min": 15},
    # 文爺の試験3・4（水曜の本回しから外した分）。1回で25分まで解き、最後の1問が10分かかっても40分で収まる。
    "exam34_bunji": {"title": "文爺が試験3・4の残りを少し解く", "script": "exam34_weekly.py",
                  "params": {}, "timeout": 2400, "ok_marker": "] ok", "min_idle_min": 15},
    "kansou":    {"title": "感想文リレー（教材番号を指定）", "script": "kansou_relay.py",
                  "params": {"story": "3桁の教材番号（例 004）"}, "timeout": 7200, "ok_marker": "", "min_idle_min": 60},
}


def command_for(template: str, params: dict):
    """型と引数から、実行するコマンド（script, args）を作る。型にない・引数が不正なら None。"""
    t = TEMPLATES.get(template)
    if not t:
        return None
    p = params or {}
    if template in ("read_next",):
        return (t["script"], [p["who"]]) if p.get("who") in JUNIORS else None
    if template == "reread":
        return (t["script"], [p["who"], "--reread"]) if p.get("who") in JUNIORS else None
    if template == "care":
        return (t["script"], [p["who"]]) if p.get("who") in SENIORS else None
    if template in ("count", "seisaku", "check"):
        return (t["script"], [])
    if template == "shobo":
        return (t["script"], ["trial"])
    if template == "shobo_odai":
        return (t["script"], ["odai"])
    if template == "exam34_bunji":
        return (t["script"], ["--bunji-chunk"])
    if template == "kansou":
        s = str(p.get("story", ""))
        return (t["script"], ["--story", s]) if re.fullmatch(r"\d{3}", s) else None
    return None


# ── 常設の仕事（優先順。数字が小さいほど先） ──
def _pre_care():
    import bookshelf_care
    return bookshelf_care.find_target("理明") is not None


def _pre_reread():
    import bookshelf_reader
    return bookshelf_reader.find_reread("翠風") is not None


def _pre_read():
    import bookshelf
    return bookshelf.next_part_for("翠風") is not None


def _pre_check():
    import bookshelf_check
    return bookshelf_check.find_target() is not None


def _pre_shobo():
    import shobo_team
    return shobo_team.trial_due()


def _pre_shobo_odai():
    import shobo_team
    return len(shobo_team.odai_pending()) > 0


def _pre_exam34_bunji():
    import exam34_weekly
    return exam34_weekly.bunji_state()["pending"]


def _pre_kansou():
    return _new_story() is not None


def _new_story():
    """教材があって、まだ感想文リレーを回していない番号。無ければ None。"""
    try:
        import bookshelf
        done = {p.name for p in (HERE / "kansou_relay").glob("[0-9][0-9][0-9]")}
        for b in bookshelf.books():
            if b["id"] not in done:
                return b["id"]
    except Exception:
        pass
    return None


STANDING = [
    # id, 題, 優先, 型, 引数, 間隔(分), 1日の上限, 前提条件
    # 消防チームは、常設の仕事の中でいちばん先（2026-11-25 本人決定: 空き時間は消防が優先）。
    # 人間が入れた依頼（queue）は、これより先に走る。試運転が目標回数に達したら、自然に出なくなる。
    # ムスビの出したお題（mura-kyozai の shobo-team/odai-NNN.md）の未回答は、自前の試運転より先。
    {"id": "shobo_odai",   "title": "消防チームがムスビのお題を解く", "prio": 4,  "template": "shobo_odai", "params": {},
     "cooldown_min": 30,   "max_per_day": 3, "pre": _pre_shobo_odai},
    {"id": "shobo_trial",  "title": "消防チームが点検票の確認の試運転をする", "prio": 5,  "template": "shobo",     "params": {},
     "cooldown_min": 30,   "max_per_day": 4, "pre": _pre_shobo},
    # 文爺の試験3・4（2026-12-05 本人決定: 1回分12問・持ち時間90分・空き時間に小分け・1問10分で切る）。
    # 直近の水曜の本回しのフォルダに残りがある間だけ出る。木曜 22:30 の配達に間に合わなければ翌晩に届く。
    {"id": "exam34_bunji", "title": "文爺が試験3・4の残りを少し解く", "prio": 6,  "template": "exam34_bunji", "params": {},
     "cooldown_min": 20,   "max_per_day": 6, "pre": _pre_exam34_bunji},
    {"id": "care_rimei",   "title": "理明が翠風の読みに返す",     "prio": 10, "template": "care",      "params": {"who": "理明"},
     "cooldown_min": 30,   "max_per_day": 6, "pre": _pre_care},
    {"id": "reread_suihu", "title": "翠風が先輩の返しを受けて読み直す", "prio": 11, "template": "reread", "params": {"who": "翠風"},
     "cooldown_min": 30,   "max_per_day": 6, "pre": _pre_reread},
    {"id": "read_suihu",   "title": "翠風が次の1部を読む",         "prio": 12, "template": "read_next", "params": {"who": "翠風"},
     "cooldown_min": 60,   "max_per_day": 3, "pre": _pre_read},
    {"id": "check_hitoi",  "title": "否問が覚え書き候補を本文と照合する", "prio": 20, "template": "check",  "params": {},
     "cooldown_min": 30,   "max_per_day": 6, "pre": _pre_check},
    {"id": "count_iwamoto", "title": "磐礎が本棚を数えて報告する", "prio": 30, "template": "count",     "params": {},
     "cooldown_min": 1440, "max_per_day": 1, "pre": lambda: True},
    {"id": "seisaku_extra", "title": "制作チームがゲームを1本作る", "prio": 40, "template": "seisaku",   "params": {},
     "cooldown_min": 360,  "max_per_day": 1, "pre": lambda: True},
    {"id": "kansou_new",   "title": "新しい教材の感想文リレー",     "prio": 50, "template": "kansou",    "params": {},
     "cooldown_min": 720,  "max_per_day": 1, "pre": _pre_kansou},
]


# ── 保存 ──
def _ensure():
    IDLE_DIR.mkdir(parents=True, exist_ok=True)


def _jl(name: str) -> list[dict]:
    p = IDLE_DIR / name
    if not p.exists():
        return []
    out = []
    for l in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(l))
        except Exception:
            pass
    return out


def _app(name: str, rec: dict) -> None:
    _ensure()
    with open(IDLE_DIR / name, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def load_queue() -> list[dict]:
    try:
        return json.loads((IDLE_DIR / QUEUE).read_text(encoding="utf-8"))
    except Exception:
        return []


def save_queue(q: list[dict]) -> None:
    _ensure()
    tmp = IDLE_DIR / (QUEUE + ".tmp")
    tmp.write_text(json.dumps(q, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, IDLE_DIR / QUEUE)


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


# ── 人間の依頼 ──
def add_job(template: str, params: dict, by: str = "本人"):
    """型だけ受け付ける。(ok, メッセージ)"""
    cmd = command_for(template, params)
    if not cmd:
        return False, "その型・引数は入れられません"
    if template == "kansou":
        import bookshelf
        if str(params.get("story")) not in {b["id"] for b in bookshelf.books()}:
            return False, "その教材は棚にありません"
    q = load_queue()
    if len([j for j in q if j["status"] == "waiting"]) >= 20:
        return False, "待ちが20件を超えています"
    jid = f"j{int(time.time())}{len(q)}"
    q.append({"id": jid, "template": template, "params": params or {}, "added_at": _now(),
              "by": by, "status": "waiting"})
    save_queue(q)
    return True, jid


def cancel_job(jid: str) -> bool:
    q = load_queue()
    for j in q:
        if j["id"] == jid and j["status"] == "waiting":
            j["status"] = "cancelled"
            save_queue(q)
            return True
    return False


def add_memo(text: str, by: str = "本人") -> bool:
    text = " ".join((text or "").split())[:1000]
    if not text:
        return False
    _app(MEMOS, {"at": _now(), "by": by, "text": text})
    return True


# ── 選ぶ ──
def _today_runs(job_id: str, now=None) -> list[dict]:
    today = (now or datetime.datetime.now()).strftime("%Y-%m-%d")
    return [r for r in _jl(RUNS) if r.get("job") == job_id and str(r.get("at", "")).startswith(today)]


def standing_status(now=None) -> list[dict]:
    """常設の仕事それぞれの「今やれるか」と、やれない理由。"""
    now = now or datetime.datetime.now()
    rows = []
    for j in sorted(STANDING, key=lambda x: x["prio"]):
        why = ""
        runs = _today_runs(j["id"], now)
        last = None
        allruns = [r for r in _jl(RUNS) if r.get("job") == j["id"]]
        if allruns:
            try:
                last = datetime.datetime.strptime(allruns[-1]["at"], "%Y-%m-%d %H:%M")
            except Exception:
                last = None
        tail = runs[-FAIL_BACKOFF:]
        if len(runs) >= j["max_per_day"]:
            why = f"今日の上限（{j['max_per_day']}回）に達した"
        elif len(tail) >= FAIL_BACKOFF and not any(r.get("ok") for r in tail):
            why = f"今日{FAIL_BACKOFF}回続けて失敗したので休み"
        elif last and (now - last).total_seconds() < j["cooldown_min"] * 60:
            why = f"前の実行から{j['cooldown_min']}分たっていない"
        else:
            try:
                if not j["pre"]():
                    why = "やる対象が無い"
            except Exception as e:
                why = f"条件の確認に失敗（{type(e).__name__}）"
        rows.append({"id": j["id"], "title": j["title"], "prio": j["prio"], "eligible": not why, "why": why,
                     "last": allruns[-1]["at"] if allruns else ""})
    return rows


def hourly_count(now=None) -> int:
    now = now or datetime.datetime.now()
    n = 0
    for r in _jl(RUNS):
        try:
            if (now - datetime.datetime.strptime(r["at"], "%Y-%m-%d %H:%M")).total_seconds() < 3600:
                n += 1
        except Exception:
            pass
    return n


def pick_next(now=None, idle_min=None, max_timeout=None):
    """次にやる仕事。人間の依頼が先、なければ常設を優先順に。
    idle_min を渡すと、必要な無操作の長さがそれを超える仕事は飛ばして、次の候補を見る（長い仕事が先頭で詰まらない）。
    max_timeout（秒）を渡すと、最大実行時間がそれを超える仕事も飛ばす（次の固定枠に食い込まないため）。
    返り値: {"id","title","template","params","source":"queue"|"standing","script","args","timeout","ok_marker","min_idle_min"} か None"""
    for j in load_queue():
        if j["status"] == "waiting":
            cmd = command_for(j["template"], j["params"])
            if not cmd:
                continue
            t = TEMPLATES[j["template"]]
            if idle_min is not None and t["min_idle_min"] > idle_min:
                continue
            if max_timeout is not None and t["timeout"] > max_timeout:
                continue
            return {"id": j["id"], "title": t["title"], "template": j["template"], "params": j["params"],
                    "source": "queue", "script": cmd[0], "args": cmd[1], "timeout": t["timeout"],
                    "ok_marker": t["ok_marker"], "min_idle_min": t["min_idle_min"]}
    stat = {r["id"]: r for r in standing_status(now)}
    for j in sorted(STANDING, key=lambda x: x["prio"]):
        if not stat[j["id"]]["eligible"]:
            continue
        params = dict(j["params"])
        if j["template"] == "kansou":
            params["story"] = _new_story() or ""
        cmd = command_for(j["template"], params)
        if not cmd:
            continue
        t = TEMPLATES[j["template"]]
        if idle_min is not None and t["min_idle_min"] > idle_min:
            continue
        if max_timeout is not None and t["timeout"] > max_timeout:
            continue
        return {"id": j["id"], "title": j["title"], "template": j["template"], "params": params,
                "source": "standing", "script": cmd[0], "args": cmd[1], "timeout": t["timeout"],
                "ok_marker": t["ok_marker"], "min_idle_min": t["min_idle_min"]}
    return None


def record_run(job: dict, ok: bool, secs: float, note: str = "") -> None:
    _app(RUNS, {"at": _now(), "job": job["id"], "title": job["title"], "source": job["source"],
                "ok": ok, "secs": round(secs, 1), "note": note[:200]})
    if job["source"] == "queue":
        q = load_queue()
        for x in q:
            if x["id"] == job["id"]:
                x["status"] = "done" if ok else "failed"
                x["finished_at"] = _now()
        save_queue(q)


def recent_runs(n: int = 15) -> list[dict]:
    return _jl(RUNS)[-n:][::-1]


def memos(n: int = 20) -> list[dict]:
    return _jl(MEMOS)[-n:][::-1]
