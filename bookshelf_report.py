# -*- coding: utf-8 -*-
"""
bookshelf_report.py — 磐礎の「本棚の数え係」

原則: 数えるのはコード。モデル（磐礎）は報告の1行を書くだけ。
  1. bookshelf.py から、冊数・誰が何冊読んだか・承認待ちの覚え書き数、をコードで数える
  2. 磐礎（gemma3:4b）に、その数字を渡して報告文を書かせる
  3. 数字が1つでも変わっていたら、模型の文は捨てて、定型文に差し替える（数字は必ずコードのもの）
  4. 署名つきで、ペアメモ（否問・磐礎）に1行残す

使い方:
  python bookshelf_report.py           数えて、報告を書いて、ペアメモに残す
  python bookshelf_report.py --dry     書き込まず、画面に出すだけ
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
RESIDENT = "磐礎"
MODEL = "gemma3:4b"
try:
    from village_pairs import PAIRS
    for _p in PAIRS:
        if _p["junior_name"] == RESIDENT:
            MODEL = _p["junior_model"]
except Exception:
    pass


def count_facts() -> dict:
    """数えるのはここ（コード）。"""
    bs = bookshelf.books()
    reads = bookshelf._jsonl(bookshelf.READS)
    readers = sorted({r["who"] for r in reads})
    per_book = {b["id"]: sorted({r["who"] for r in reads if r["id"] == b["id"]}) for b in bs}
    pending = sum(1 for r in bookshelf._pending_all() if r.get("status") == "pending")
    return {"books": len(bs), "readers": len(readers), "reader_names": readers,
            "reads_total": len({(r["who"], r["id"]) for r in reads}),
            "per_book": per_book, "pending": pending}


def template(f: dict) -> str:
    names = "・".join(f["reader_names"]) or "まだ誰も"
    return (f"本棚の報告：教材は{f['books']}冊。読んだ人は{f['readers']}人（{names}）、"
            f"読んだ記録は延べ{f['reads_total']}件。承認待ちの覚え書きは{f['pending']}件。")


def _numbers(s: str) -> list[str]:
    return re.findall(r"\d+", s)


def numbers_ok(text: str, f: dict) -> bool:
    """モデルの文に、コードの数字が全部入っていて、余計な数字が無いこと。"""
    want = sorted(_numbers(template(f)))
    got = sorted(_numbers(text))
    return want == got


def ask_model(f: dict) -> str:
    prompt = (
        f"あなたは{RESIDENT}です。本棚の数え係として、次の数字を村の仲間に1〜2文で報告してください。\n"
        "数字は書いてあるとおりに使い、足したり引いたりしないでください。判断や感想は書かないでください。\n\n"
        f"- 教材の冊数：{f['books']}\n- 読んだ人：{f['readers']}人（{'・'.join(f['reader_names']) or 'まだ誰も'}）\n"
        f"- 読んだ記録（延べ）：{f['reads_total']}件\n- 承認待ちの覚え書き：{f['pending']}件\n"
    )
    r = requests.post(OLLAMA_URL, json={"model": MODEL, "prompt": prompt, "stream": False,
                                        "options": {"temperature": 0.3, "num_predict": 200}},
                      timeout=300)
    body = r.json()
    if body.get("error"):
        raise RuntimeError(str(body["error"])[:200])
    text = re.sub(r"<think>.*?</think>", "", body.get("response", "") or "", flags=re.DOTALL)
    return " ".join(text.split())


def report(f: dict, asker=ask_model) -> tuple[str, str]:
    """(報告の文, 出どころ)。出どころは 'model' か 'template:理由'。"""
    try:
        t = asker(f)
    except Exception as e:
        return template(f), f"template:モデル失敗 {type(e).__name__}"
    if not t:
        return template(f), "template:空"
    if len(t) > 220 or "\n" in t:
        return template(f), "template:長すぎ"
    if not numbers_ok(t, f):
        return template(f), "template:数字が違う"
    return t, "model"


def main(argv: list[str]) -> int:
    f = count_facts()
    text, src = report(f)
    print(f"[{RESIDENT}] {text}   ({src})")
    if "--dry" not in argv:
        import pair_memo
        ok = pair_memo.append(RESIDENT, RESIDENT, text)
        print("ペアメモに" + ("残した" if ok else "残せなかった"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
