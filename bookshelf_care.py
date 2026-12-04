# -*- coding: utf-8 -*-
"""
bookshelf_care.py — 面倒見役が、後輩の「読んだ記録」に1行返す（理明→翠風 など）

原則: 選ぶ・記録するのはコード。モデルは、読んで、1行書くだけ。
  1. ペアメモから、後輩の最新の「教材NNNを読んだ」の行で、まだ返していないものをコードが選ぶ
  2. その部の本文と、後輩の1行を並べて、面倒見役のモデルに読ませる
       合っていれば「合っている」。ずれていれば、本文の事実に触れた「質問の形」の1行を返す（断定しない）
  3. 形の条件（空でない・短い・質問の形・本文に触れている）を満たすときだけ、署名つきでペアメモに残す
     満たさなければ書かない（次の回にもう一度）。点数は付けない。
  4. 返した印は care.jsonl（本棚の置き場）に残し、同じ行に二度返さない

使い方:
  python bookshelf_care.py                理明が翠風の最新の未返信の行に返す
  python bookshelf_care.py 愛慧            別のペアの先輩
  python bookshelf_care.py 理明 --dry      書き込まない（画面に出すだけ）
"""
from __future__ import annotations

import os
import re
import sys

import requests
try:                                    # モデル呼び出しの入口（銀風のVL化 2026-11-25）。無くても従来どおり動く
    from llm_backend import post as _llm_post
except Exception:
    _llm_post = requests.post

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import bookshelf
import bookshelf_reader
import pair_memo

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")
CARE = "care.jsonl"
MAX_CHARS = 200
NUM_PREDICT = 800
LINE = re.compile(r"^- \[(?P<stamp>[^\]]+)\] (?P<who>[^:]+): 教材(?P<id>\d{3})(?: 第(?P<part>\d+)/(?P<total>\d+)部)?を読んだ。(?P<note>.+)$")


def find_target(senior: str):
    """返す相手の行を、コードが選ぶ。{junior, stamp, id, part, total, note}。無ければ None。"""
    pair = pair_memo.pair_of(senior)
    if not pair or pair[0] != senior:
        return None
    junior = pair[1]
    done = {(r["stamp"], r["id"], r["part"]) for r in bookshelf._jsonl(CARE) if r.get("who") == senior}
    for line in reversed(pair_memo.read_last(senior, n=40)):
        m = LINE.match(line)
        if not m or m.group("who") != junior:
            continue
        part = int(m.group("part") or 1)
        total = int(m.group("total") or 1)
        if (m.group("stamp"), m.group("id"), part) in done:
            continue
        return {"junior": junior, "stamp": m.group("stamp"), "id": m.group("id"),
                "part": part, "total": total, "note": m.group("note").strip()}
    return None


def ask_model(senior: str, tgt: dict, text: str) -> str:
    prompt = (
        f"あなたは{senior}です。後輩の{tgt['junior']}が、教材の一部を読んで、次の感想を書きました。\n\n"
        f"=== 教材の本文 ===\n{text}\n=== ここまで ===\n\n"
        f"=== {tgt['junior']}の感想 ===\n{tgt['note']}\n=== ここまで ===\n\n"
        f"「合っている」と書いてよいのは、感想に本文と食い違う所も、大事な見落としも、1つも無いときだけです。\n"
        f"少しでもあるなら、一番大きい食い違い（または見落とし）を1つだけ選び、本文に書いてある事実に触れて、"
        f"{tgt['junior']}が自分で気づけるような質問を、1文で書いてください（「〜でしょうか？」の形）。"
        "断定せず、叱らず、点数も付けず、質問の1文だけを出力してください。"
    )
    opts = {"temperature": 0.4, "num_predict": NUM_PREDICT, "num_ctx": 8192}
    for k in (1, 2):
        r = _llm_post(OLLAMA_URL, json={"model": bookshelf_reader.model_of(senior), "prompt": prompt,
                                            "stream": False, "options": dict(opts, num_predict=NUM_PREDICT * k)},
                          timeout=900)
        body = r.json()
        if body.get("error"):
            raise RuntimeError(str(body["error"])[:200])
        raw = body.get("response", "") or ""
        out = " ".join(re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).split())
        if out or not raw:
            return out
    return ""


def check(text: str, part_text: str) -> str:
    """形の条件を満たせば ""、満たさなければ理由。"""
    if not text:
        return "空"
    if text.startswith("合っている"):
        return ""
    if len(text) > MAX_CHARS:
        return "長すぎ"
    if "？" not in text and "?" not in text:
        return "質問の形でない"
    if not (bookshelf_reader._words(text) & bookshelf_reader._words(part_text)):
        return "本文に触れていない"
    return ""


def run(senior: str = "理明", asker=ask_model, dry: bool = False) -> dict:
    tgt = find_target(senior)
    if not tgt:
        return {"status": "none", "msg": f"{senior}: 返す相手の行は無い"}
    parts = bookshelf.book_parts(tgt["id"])
    if not (1 <= tgt["part"] <= len(parts)):
        return {"status": "fail", "tgt": tgt, "msg": "本文の部が見つからない"}
    part_text = parts[tgt["part"] - 1]
    try:
        text = asker(senior, tgt, part_text)
    except Exception as e:
        return {"status": "fail", "tgt": tgt, "msg": f"モデル失敗 {type(e).__name__}"}
    why = check(text, part_text)
    if why:
        return {"status": "fail", "tgt": tgt, "msg": why, "text": text}
    if not dry:
        where = "" if tgt["total"] == 1 else f" 第{tgt['part']}/{tgt['total']}部"
        pair_memo.append(senior, senior, f"{tgt['junior']}の教材{tgt['id']}{where}への返し：{text}")
        bookshelf._append(CARE, {"at": bookshelf._now(), "who": senior, "stamp": tgt["stamp"],
                                 "id": tgt["id"], "part": tgt["part"]})
    return {"status": "ok", "tgt": tgt, "text": text}


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    senior = args[0] if args else "理明"
    res = run(senior, dry="--dry" in argv)
    t = res.get("tgt")
    head = f"{t['junior']}の教材{t['id']} {t['part']}/{t['total']}" if t else ""
    print(f"[{senior}] {res['status']} {head} {res.get('msg', '')}")
    if t:
        print("  後輩の行:", t["note"])
    if res.get("text"):
        print("  返し:", res["text"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
