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
    ("蒼電", "llama3.2:3b"),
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
    roster = [(n, m) for n, m in ROSTER if not args.names or n in args.names]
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--names", nargs="*")
    ap.add_argument("--force", action="store_true")
    run(ap.parse_args())
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:      # デーモンの行列を止めない
        print(f"exam34_weekly 失敗: {type(e).__name__}: {e}", flush=True)
        sys.exit(0)
