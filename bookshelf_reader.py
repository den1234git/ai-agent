# -*- coding: utf-8 -*-
"""
bookshelf_reader.py — 本棚から「次の1部」を読む係（翠風など、小さい子の役割）

原則: 選ぶ・数える・記録するのはコード。モデルは、読んで、自分の言葉で書くだけ。
  1. bookshelf.next_part_for(名前) で、次に読む1部を決める（コード）
  2. モデルに、その1部を読ませ、1〜2文の感想を書かせる
  3. 感想が「読めた証拠」を満たすときだけ finish_part（読み終えた印）を付け、ペアメモに署名つきで残す
     満たさなければ印は付けない（落ちた・空・読めず・繰り返し・本文に触れていない）→ 次の回に同じ部をもう一度
  点数は付けない。

使い方:
  python bookshelf_reader.py                 翠風が次の1部を読む
  python bookshelf_reader.py 蒼電            別の子（PAIRSの後輩）
  python bookshelf_reader.py 翠風 --dry      書き込まない（画面に出すだけ）
"""
from __future__ import annotations

import os
import re
import sys

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import bookshelf

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")
MAX_CHARS = 300


def model_of(name: str) -> str:
    try:
        from village_pairs import PAIRS
        for p in PAIRS:
            if p["junior_name"] == name:
                return p["junior_model"]
            if p["senior_name"] == name:
                return p["senior_model"]
    except Exception:
        pass
    raise RuntimeError(f"{name} のモデルが分からない")


def ask_model(name: str, item: dict) -> str:
    where = "" if item["total"] == 1 else f"（全{item['total']}部のうち第{item['part']}部）"
    prompt = (
        f"あなたは{name}です。本棚の教材『{item['title']}』{where}を読みました。\n\n"
        f"=== 本文 ===\n{item['text']}\n=== ここまで ===\n\n"
        "読んで心に残ったことを、1〜2文の感想で書いてください。感想には、本文に出てくる言葉を1つ入れてください。"
        "あらすじは書かないでください。本文を写さず、あなた自身が感じたことを、あなたの言葉で。"
        "感想の文だけを出力してください。"
    )
    r = requests.post(OLLAMA_URL, json={"model": model_of(name), "prompt": prompt, "stream": False,
                                        "options": {"temperature": 0.5, "num_predict": 300,
                                                    "num_ctx": 8192}}, timeout=600)
    body = r.json()
    if body.get("error"):
        raise RuntimeError(str(body["error"])[:200])
    text = re.sub(r"<think>.*?</think>", "", body.get("response", "") or "", flags=re.DOTALL)
    return " ".join(text.split())


def _words(s: str) -> set[str]:
    return set(re.findall(r"[一-龥]{2,}|[ァ-ヶー]{3,}", s))


def check(text: str, item: dict) -> str:
    """読めた証拠を満たせば ""、満たさなければ理由を返す。"""
    if not text:
        return "空"
    if text.startswith("読めず"):
        return "読めず"
    if len(text) > MAX_CHARS:
        return "長すぎ"
    sents = [s for s in re.split(r"[。！？]", text) if len(s.strip()) > 6]
    if len(sents) >= 3 and len(set(sents)) <= len(sents) // 2:
        return "繰り返し"
    if not (_words(text) & _words(item["text"])):
        return "本文に触れていない"
    return ""


def run(name: str, asker=ask_model, dry: bool = False) -> dict:
    item = bookshelf.next_part_for(name)
    if not item:
        return {"status": "none", "msg": f"{name}: 読む教材はもう無い"}
    try:
        text = asker(name, item)
    except Exception as e:
        return {"status": "fail", "item": item, "msg": f"モデル失敗 {type(e).__name__}"}
    why = check(text, item)
    if why:
        return {"status": "fail", "item": item, "msg": why, "text": text}
    if not dry:
        import pair_memo
        where = "" if item["total"] == 1 else f" 第{item['part']}/{item['total']}部"
        pair_memo.append(name, name, f"教材{item['id']}{where}を読んだ。{text}")
        bookshelf.finish_part(name, item["id"], item["part"], item["total"])
    return {"status": "ok", "item": item, "text": text}


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    name = args[0] if args else "翠風"
    res = run(name, dry="--dry" in argv)
    it = res.get("item")
    head = f"教材{it['id']} {it['part']}/{it['total']}" if it else ""
    print(f"[{name}] {res['status']} {head} {res.get('msg', '')}")
    if res.get("text"):
        print("  ", res["text"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
