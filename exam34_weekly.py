# -*- coding: utf-8 -*-
"""
exam34_weekly.py — 村のモデル試験 3（書き写し）・4（読み取り）の週次実行。村デーモンが水曜 23:00 に呼ぶ。

やること: 全員（14人）に、道具なしで試験3・4の題を流して、解答を記録する。採点はしない（鍵はここに無い）。
  題の元: F:\\ai_agent\\toolbox_trial\\exam34\\items.json（答えは入っていない）
  出力  : exam34_weekly\\<日付>\\exam34_<名前>.jsonl（1解答1行）と exam34_meta.json（所要時間の実測）
          日付＝この実行を始めた「晩」の日付（0時を過ぎて始まっても水曜の日付）
  配達  : la_deliver.py が reports/exam34/<日付>/ へ送る（毎晩 22:30 の配達で、翌日の分として届く）

並べ方: 小さい子から順に。文爺（32B）は他の全員が終わってから最後。
  銀風・巌は llm_backend 経由で llama-server に回る（村と同じ頭）。使い終わったら止める。
  Ollama の子は1人終わるごとにおろす。
打ち切り: 翌 02:00。超えたら次の問いを始めない（中断の行を残す）。
  始まるのが 00:00 より遅れた週は、走らせずに「飛ばした」と記録する。
  1回の呼び出しは 600 秒で切る（超えたら error に記録して次へ）。1人あたりは 45 分で切る。
再開: 同じ日付のフォルダに、エラー無しで記録済みの (子,題,回) があれば飛ばす（手で走らせ直しても二重にならない）。

使い方: python exam34_weekly.py [--runs 2] [--names 神楽 蒼電] [--force]
  --force は時刻の判定（飛ばす／02:00打ち切り）を外す（手での試運転用）。

文爺だけ別回し（2026-12-05 本人決定）:
  水曜 23:00 の本回しでは文爺を走らせない（1問5分前後かかり、45分枠で8問しか進まなかったため）。
  代わりに空き時間の仕事（task_board の常設 exam34_bunji）が、--bunji-chunk で少しずつ解かせる。
  ・1回分（12問）だけ。1問ごとのタイムアウトは 600 秒（10分）。
  ・持ち時間は文爺の解答時間の合計で 90 分。超えたら中断の行を残して、その週はもうやらない。
  ・1回の呼び出しで解くのは 25 分まで（読み込みを毎問やり直さないよう、数問まとめて解く）。
  ・行き先は「直近の水曜」の日付のフォルダ（本回しが作ったもの）。フォルダが無ければ何もしない。
  python exam34_weekly.py --bunji-status  で、残りの問数と使った時間を表示（何も走らせない）
  --names 文爺 を明示すれば、本回しの形でも文爺を走らせられる（手での試運転用）。
"""
import argparse
import datetime
import json
import os
import re
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
ITEMS_PATH = os.environ.get("EXAM34_ITEMS", r"F:\ai_agent\toolbox_trial\exam34\items.json")
OUT_ROOT = os.environ.get("EXAM34_OUT_ROOT", os.path.join(BASE, "exam34_weekly"))
OLLAMA = "http://127.0.0.1:11434/api/generate"

# 村の名簿（kansou_relay の名簿と同じ。小さい順、文爺は最後）。巌・銀風の名前は models.json の backends で llama-server に回る。
ROSTER = [
    ("蒼電", "nanbeige/Nanbeige4.3-3B:q6_k"),   # 2026-12-11 頭を Nanbeige4.3-3B に。戻すなら llama3.2:3b
    ("翠風", "qwen2.5:3b"),
    ("青空", "qwen2.5-coder:3b"),
    ("磐礎", "gemma3:4b"),
    ("星月", "qwen2.5-coder:7b"),
    ("神楽", "hf.co/mmnga/Llama-3.1-Swallow-8B-Instruct-v0.5-gguf:latest"),
    ("愛慧", "llama3.1:8b"),
    ("夕凪", "sougoshitsumon:latest"),
    ("否問", "hf.co/LiquidAI/LFM2.5-8B-A1B-GGUF:Q4_K_M"),
    ("錬閃", "qwen2.5-coder:14b"),
    ("理明", "qwen3:14b"),
    ("銀風", "hf.co/LiquidAI/LFM2.5-1.2B-JP-GGUF:Q8_0"),
    ("巌", "granite-code:8b"),
    ("文爺", "deepseek-r1:32b"),
]
CALL_TIMEOUT = 600
CHILD_LIMIT_SEC = 45 * 60
DEADLINE_HOUR = 2
# 文爺の別回し（空き時間に少しずつ）
BUNJI = "文爺"
BUNJI_RUNS = 1                  # 1回分（12問）だけ
BUNJI_BUDGET_SEC = 90 * 60      # 解答時間の合計の持ち時間
BUNJI_CHUNK_SEC = 25 * 60       # 1回の呼び出しで解く長さ（これを過ぎたら次の問いを始めない）


def options_for(name):
    o = {"temperature": 0.2, "num_predict": 1024}
    if name == "文爺":   # 考える頭。kansou_relay と同じ条件（num_ctx なし・num_gpu 25・mmap）で、考える分の余裕を足す
        o = {"temperature": 0.2, "num_predict": 2048,
             "num_gpu": int(os.environ.get("KANSOU_BUNJI_NUM_GPU", "25")), "use_mmap": True}
    return o


def strip_think(text):
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL)
    if "<think>" in t:
        t = t.split("<think>")[0]
    return t.strip() if t != text else t


def evening_date(now):
    """0時を過ぎて始まっても、水曜の晩の日付にそろえる。"""
    return (now - datetime.timedelta(hours=6)).date()


def deadline_of(now):
    d = now.replace(hour=DEADLINE_HOUR, minute=0, second=0, microsecond=0)
    if d <= now:
        d += datetime.timedelta(days=1)
    return d


def too_late(now):
    """23:00 の枠の晩に、0:00 を過ぎてから始まる（＝先行が長引いた）なら True。"""
    return now.hour < 12


def done_keys(path):
    ks = set()
    if os.path.exists(path):
        for line in open(path, encoding="utf-8-sig"):
            if line.strip().startswith("{"):
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if r.get("item") and r.get("item") != "中断" and not r.get("error"):
                    ks.add((r["item"], int(r.get("run", 0))))
    return ks


def make_caller():
    import requests
    try:
        from llm_backend import post as _post
    except Exception:
        _post = requests.post

    def call(model, prompt, options):
        r = _post(OLLAMA, json={"model": model, "prompt": prompt, "stream": False, "keep_alive": "5m",
                                "options": options}, timeout=CALL_TIMEOUT)
        r.raise_for_status()
        return r.json().get("response", "")

    def release(model):
        try:
            requests.post(OLLAMA, json={"model": model, "keep_alive": 0}, timeout=60)
        except Exception as e:
            print("  おろし失敗", model, e, flush=True)
        try:
            import llm_backend
            llm_backend._stop_if_owner()    # 自分が立てた llama-server だけ止める（手で立てたものは触らない）
        except Exception:
            pass
    return call, release


def run(args, now_fn=datetime.datetime.now, call=None, release=None):
    items = json.load(open(ITEMS_PATH, encoding="utf-8"))["items"]
    now = now_fn()
    day = evening_date(now).isoformat()
    out_dir = os.path.join(OUT_ROOT, day)
    os.makedirs(out_dir, exist_ok=True)
    meta_path = os.path.join(out_dir, "exam34_meta.json")
    meta = {"day": day, "start": now.strftime("%Y-%m-%d %H:%M:%S"), "runs": args.runs, "children": {}, "skipped": None}
    if os.path.exists(meta_path):   # 同じ晩の2回目以降（やり直し）。前回の実測は消さずに残す
        try:
            old = json.load(open(meta_path, encoding="utf-8"))
            meta["previous"] = (old.pop("previous", []) or []) + [old]
        except Exception:
            pass

    def save_meta():
        json.dump(meta, open(meta_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    if not args.force and too_late(now):
        meta["skipped"] = f"開始が {now:%H:%M} に遅れたので、この週は飛ばした（先行の仕事が長引いた）"
        save_meta()
        print("飛ばす：" + meta["skipped"], flush=True)
        return meta
    deadline = None if args.force else deadline_of(now)
    if call is None:
        call, release = make_caller()
    # 文爺は空き時間の別回し（--bunji-chunk）。--names で名指しした時だけ本回しでも走らせる
    roster = [(n, m) for n, m in ROSTER if (n in args.names if args.names else n != BUNJI)]
    t_all = time.time()
    print(f"{now:%H:%M} 試験3・4 開始（{len(roster)}人、各{args.runs}回、打ち切り {deadline:%m/%d %H:%M}）" if deadline
          else f"{now:%H:%M} 試験3・4 開始（{len(roster)}人、各{args.runs}回、打ち切りなし）", flush=True)
    stopped = False
    for name, model in roster:
        out = os.path.join(out_dir, f"exam34_{name}.jsonl")
        have = done_keys(out)
        t_child = time.time()
        n_ok = n_err = 0
        note = None
        with open(out, "a", encoding="utf-8") as f:
            for run_no in range(1, args.runs + 1):
                for it in items:
                    if (it["id"], run_no) in have:
                        continue
                    reason = None
                    if deadline and datetime.datetime.now() >= deadline:
                        reason, stopped = "打ち切り時刻（02:00）を過ぎた", True
                    elif time.time() - t_child > CHILD_LIMIT_SEC:
                        reason = "1人あたり45分を超えた"
                    if reason:
                        f.write(json.dumps({"who": name, "model": model, "item": "中断", "run": run_no,
                                            "error": reason}, ensure_ascii=False) + "\n")
                        note = reason
                        break
                    t0 = time.time()
                    ans, err, stripped = "", "", False
                    try:
                        raw = call(model, it["prompt"], options_for(name))
                        ans = strip_think(raw)
                        stripped = (ans != raw)
                    except Exception as e:
                        err = f"{type(e).__name__}: {str(e)[:200]}"
                    n_err += bool(err)
                    n_ok += not err
                    f.write(json.dumps({
                        "who": name, "model": model, "test": it["kind"], "item": it["id"], "variant": it["variant"],
                        "cond": it["cond"], "run": run_no, "tools": False,
                        "started": datetime.datetime.fromtimestamp(t0).strftime("%Y-%m-%d %H:%M:%S"),
                        "sec": round(time.time() - t0, 1), "answer": ans, "think_stripped": stripped, "error": err,
                    }, ensure_ascii=False) + "\n")
                    f.flush()
                if note:
                    break
        sec = round(time.time() - t_child)
        meta["children"][name] = {"sec": sec, "ok": n_ok, "error": n_err, "note": note}
        meta["elapsed_sec"] = round(time.time() - t_all)
        save_meta()
        print(f"  {name} {sec}秒（成功{n_ok} エラー{n_err}{'、' + note if note else ''}）", flush=True)
        try:
            release(model)
        except Exception as e:
            print("  release 失敗", e, flush=True)
        if stopped:
            break
    meta["end"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    meta["elapsed_sec"] = round(time.time() - t_all)
    meta["finished_all"] = (not stopped) and all(not v["note"] for v in meta["children"].values())
    save_meta()
    print(f"終わり：全体 {meta['elapsed_sec'] // 60}分、{'全員終えた' if meta['finished_all'] else '途中まで（meta を見て）'}", flush=True)
    return meta


def week_day(now):
    """直近の水曜の晩の日付（本回しのフォルダ名）。水曜 06:00 より前なら前の週の水曜。"""
    d = evening_date(now)
    return d - datetime.timedelta(days=(d.weekday() - 2) % 7)


def bunji_state(now=None):
    """文爺の別回しの今の状態。pending=True なら、まだ解く問いがあって持ち時間も残っている。"""
    now = now or datetime.datetime.now()
    day = week_day(now).isoformat()
    out_dir = os.path.join(OUT_ROOT, day)
    st = {"day": day, "dir": out_dir, "exists": os.path.isdir(out_dir), "total": 0, "done": 0,
          "used_sec": 0.0, "stopped": False, "pending": False, "todo": []}
    if not st["exists"]:
        return st
    items = json.load(open(ITEMS_PATH, encoding="utf-8"))["items"]
    keys = [(it["id"], r) for r in range(1, BUNJI_RUNS + 1) for it in items]
    out = os.path.join(out_dir, f"exam34_{BUNJI}.jsonl")
    have = done_keys(out)
    if os.path.exists(out):
        for line in open(out, encoding="utf-8-sig"):
            if not line.strip().startswith("{"):
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("item") == "中断" and r.get("budget"):
                st["stopped"] = True        # この週は持ち時間を使い切った（もうやらない）
            elif r.get("item") and r.get("item") != "中断":
                st["used_sec"] += float(r.get("sec") or 0)
    st["total"] = len(keys)
    st["todo"] = [k for k in keys if k not in have]
    st["done"] = st["total"] - len(st["todo"])
    st["pending"] = bool(st["todo"]) and not st["stopped"]
    return st


def bunji_chunk(now_fn=datetime.datetime.now, call=None, release=None):
    """文爺に、残りの問いを少しずつ解かせる（空き時間の仕事から呼ぶ）。"""
    st = bunji_state(now_fn())
    tag = "[exam34_bunji]"
    if not st["exists"]:
        print(f"{tag} ok 今週（{st['day']}）の本回しのフォルダが無いので何もしない", flush=True)
        return st
    if not st["pending"]:
        print(f"{tag} ok やる問いが無い（{st['done']}/{st['total']}問、使った時間 {st['used_sec'] / 60:.0f}分"
              f"{'、持ち時間切れ' if st['stopped'] else ''}）", flush=True)
        return st
    items = {it["id"]: it for it in json.load(open(ITEMS_PATH, encoding="utf-8"))["items"]}
    model = dict(ROSTER)[BUNJI]
    if call is None:
        call, release = make_caller()
    out = os.path.join(st["dir"], f"exam34_{BUNJI}.jsonl")
    t_chunk = time.time()
    used = st["used_sec"]
    n_ok = n_err = 0
    note = None
    with open(out, "a", encoding="utf-8") as f:
        for item_id, run_no in st["todo"]:
            if used >= BUNJI_BUDGET_SEC:
                note = f"文爺の持ち時間（{BUNJI_BUDGET_SEC // 60}分）を使い切った"
                f.write(json.dumps({"who": BUNJI, "model": model, "item": "中断", "run": run_no,
                                    "error": note, "budget": True}, ensure_ascii=False) + "\n")
                break
            if (n_ok + n_err) and time.time() - t_chunk > BUNJI_CHUNK_SEC:
                break           # 今回はここまで（次の空き時間に続き）
            it = items[item_id]
            t0 = time.time()
            ans, err, stripped = "", "", False
            try:
                raw = call(model, it["prompt"], options_for(BUNJI))
                ans = strip_think(raw)
                stripped = (ans != raw)
            except Exception as e:
                err = f"{type(e).__name__}: {str(e)[:200]}"
            sec = round(time.time() - t0, 1)
            used += sec
            n_err += bool(err)
            n_ok += not err
            f.write(json.dumps({
                "who": BUNJI, "model": model, "test": it["kind"], "item": it["id"], "variant": it["variant"],
                "cond": it["cond"], "run": run_no, "tools": False,
                "started": datetime.datetime.fromtimestamp(t0).strftime("%Y-%m-%d %H:%M:%S"),
                "sec": sec, "answer": ans, "think_stripped": stripped, "error": err, "chunk": True,
            }, ensure_ascii=False) + "\n")
            f.flush()
    try:
        release(model)
    except Exception as e:
        print("  release 失敗", e, flush=True)
    after = bunji_state(now_fn())
    meta_path = os.path.join(st["dir"], "exam34_meta.json")
    try:
        meta = json.load(open(meta_path, encoding="utf-8"))
    except Exception:
        meta = {"day": st["day"], "children": {}}
    chunks = (meta.get("bunji") or {}).get("chunks", [])
    chunks.append({"at": datetime.datetime.fromtimestamp(t_chunk).strftime("%Y-%m-%d %H:%M:%S"),
                   "sec": round(time.time() - t_chunk), "ok": n_ok, "error": n_err})
    meta["bunji"] = {"runs": BUNJI_RUNS, "budget_min": BUNJI_BUDGET_SEC // 60, "done": after["done"],
                     "total": after["total"], "used_sec": round(after["used_sec"]),
                     "finished": not after["todo"], "stopped": after["stopped"], "chunks": chunks}
    meta.setdefault("children", {})[BUNJI] = {"sec": round(after["used_sec"]), "ok": after["done"],
                                             "error": n_err, "note": note or (None if not after["todo"] else "別回しの途中")}
    json.dump(meta, open(meta_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"{tag} ok 今回 {n_ok}問（エラー{n_err}）、{after['done']}/{after['total']}問、"
          f"使った時間 {after['used_sec'] / 60:.0f}分{'、' + note if note else ''}", flush=True)
    return after


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--names", nargs="*")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--bunji-chunk", action="store_true", help="文爺の別回しを1回分（25分まで）進める")
    ap.add_argument("--bunji-status", action="store_true", help="文爺の別回しの状態を表示するだけ")
    args = ap.parse_args()
    if args.bunji_status:
        st = bunji_state()
        print(json.dumps({k: v for k, v in st.items() if k != "todo"}, ensure_ascii=False),
              "残り:", [f"{i}#{r}" for i, r in st["todo"]], flush=True)
        return 0
    if args.bunji_chunk:
        bunji_chunk()
        return 0
    run(args)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:      # デーモンの行列を止めない
        print(f"exam34_weekly 失敗: {type(e).__name__}: {e}", flush=True)
        sys.exit(0)
