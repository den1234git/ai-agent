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
  python bookshelf_reader.py 翠風 --reread  先輩の返し（質問）を受けて、その部を読み直す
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


CARE_SEEN = "care_seen.jsonl"
CARE_LINE = re.compile(r"^- \[(?P<stamp>[^\]]+)\] (?P<who>[^:]+): .+への返し：(?P<text>.+)$")


def last_care(name: str):
    """先輩からの、まだ見せていない最新の返し（質問）を、コードが選ぶ。{stamp, senior, text}。無ければ None。
    「合っている」だけの返しは、問いではないので渡さない。"""
    try:
        import pair_memo
        pair = pair_memo.pair_of(name)
        if not pair or pair[1] != name:
            return None
        seen = {r["stamp"] for r in bookshelf._jsonl(CARE_SEEN) if r.get("who") == name}   # stamp = 日時|本文（同じ分の返しも区別）
        for line in reversed(pair_memo.read_last(name, n=40)):
            m = CARE_LINE.match(line)
            key = (m.group("stamp") + "|" + m.group("text").strip()) if m else ""
            if not m or m.group("who") != pair[0] or key in seen:
                continue
            if m.group("text").strip().startswith("合っている"):
                continue
            return {"stamp": key, "senior": pair[0], "text": m.group("text").strip()}
    except Exception:
        pass
    return None


def ask_model(name: str, item: dict) -> str:
    care = item.get("care")
    care_txt = (f"\n先輩の{care['senior']}から、前に読んだ感想への問いがありました：「{care['text']}」\n"
                "この問いも心に置いて読んでください（答えを無理に書かなくてよい）。\n") if care else ""
    where = "" if item["total"] == 1 else f"（全{item['total']}部のうち第{item['part']}部）"
    prompt = (
        f"あなたは{name}です。本棚の教材『{item['title']}』{where}を読みました。\n\n"
        f"=== 本文 ===\n{item['text']}\n=== ここまで ===\n{care_txt}\n"
        "読んで心に残ったことを、1〜2文の感想で書いてください。感想には、本文に出てくる言葉を1つ入れてください。"
        "あらすじは書かないでください。本文を写さず、あなた自身が感じたことを、あなたの言葉で。"
        "感想の文だけを出力してください。"
    )
    r = _llm_post(OLLAMA_URL, json={"model": model_of(name), "prompt": prompt, "stream": False,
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
    care = last_care(name)
    if care:
        item = dict(item, care=care)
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
        if item.get("care"):
            bookshelf._append(CARE_SEEN, {"at": bookshelf._now(), "who": name, "stamp": item["care"]["stamp"]})
    return {"status": "ok", "item": item, "text": text}


# ── 読み直し：先輩の返し（質問）を受けて、その部をもう一度読む ──
REREAD_LINE = re.compile(r"^- \[(?P<stamp>[^\]]+)\] (?P<who>[^:]+): (?P<junior>.+?)の教材(?P<id>\d{3})(?: 第(?P<part>\d+)/(?P<total>\d+)部)?への返し：(?P<text>.+)$")
READ_LINE = re.compile(r"^- \[(?P<stamp>[^\]]+)\] (?P<who>[^:]+): 教材(?P<id>\d{3})(?: 第(?P<part>\d+)/(?P<total>\d+)部)?(?:を読んだ|を読み直した)。(?P<note>.+)$")


def find_reread(name: str):
    """読み直す対象を、コードが選ぶ。先輩の返しが質問で、まだ見せていないもの。
    {care, id, part, total, prev_note}。無ければ None。"""
    try:
        import pair_memo
        pair = pair_memo.pair_of(name)
        if not pair or pair[1] != name:
            return None
        lines = pair_memo.read_last(name, n=60)
        seen = {r["stamp"] for r in bookshelf._jsonl(CARE_SEEN) if r.get("who") == name}
        for line in reversed(lines):
            m = REREAD_LINE.match(line)
            if not m or m.group("who") != pair[0]:
                continue
            text = m.group("text").strip()
            key = m.group("stamp") + "|" + text
            if key in seen or text.startswith("合っている"):
                continue
            part = int(m.group("part") or 1)
            prev = ""
            for l2 in reversed(lines):
                r = READ_LINE.match(l2)
                if r and r.group("who") == name and r.group("id") == m.group("id") \
                        and int(r.group("part") or 1) == part:
                    prev = r.group("note").strip()
                    break
            return {"care": {"stamp": key, "senior": pair[0], "text": text}, "id": m.group("id"),
                    "part": part, "total": int(m.group("total") or 1), "prev_note": prev}
    except Exception:
        pass
    return None


def ask_reread(name: str, item: dict) -> str:
    c = item["care"]
    prompt = (
        f"あなたは{name}です。教材『{item['title']}』を、前に一度読みました。\n\n"
        f"=== 本文 ===\n{item['text']}\n=== ここまで ===\n\n"
        f"前に書いたあなたの感想：「{item.get('prev_note') or '（見つからない）'}」\n"
        f"先輩の{c['senior']}からの問い：「{c['text']}」\n\n"
        "問いを心に置いて、本文をもう一度読み、感想を書き直してください。1〜2文で。"
        "本文に出てくる言葉を1つ入れて、あなた自身が感じたことを、あなたの言葉で。感想の文だけを出力してください。"
    )
    r = _llm_post(OLLAMA_URL, json={"model": model_of(name), "prompt": prompt, "stream": False,
                                        "options": {"temperature": 0.5, "num_predict": 300, "num_ctx": 8192}},
                      timeout=600)
    body = r.json()
    if body.get("error"):
        raise RuntimeError(str(body["error"])[:200])
    text = re.sub(r"<think>.*?</think>", "", body.get("response", "") or "", flags=re.DOTALL)
    return " ".join(text.split())


def reread(name: str, asker=ask_reread, dry: bool = False) -> dict:
    tgt = find_reread(name)
    if not tgt:
        return {"status": "none", "msg": f"{name}: 読み直す対象は無い"}
    parts = bookshelf.book_parts(tgt["id"])
    if not (1 <= tgt["part"] <= len(parts)):
        return {"status": "fail", "msg": "本文の部が見つからない"}
    title = next((b["title"] for b in bookshelf.books() if b["id"] == tgt["id"]), tgt["id"])
    item = {"id": tgt["id"], "title": title, "part": tgt["part"], "total": tgt["total"],
            "text": parts[tgt["part"] - 1], "care": tgt["care"], "prev_note": tgt["prev_note"]}
    try:
        text = asker(name, item)
    except Exception as e:
        return {"status": "fail", "item": item, "msg": f"モデル失敗 {type(e).__name__}"}
    why = check(text, item)
    if not why and tgt["prev_note"] and text.strip() == tgt["prev_note"].strip():
        why = "前と同じ"
    if why:
        return {"status": "fail", "item": item, "msg": why, "text": text}
    if not dry:
        import pair_memo
        where = "" if item["total"] == 1 else f" 第{item['part']}/{item['total']}部"
        pair_memo.append(name, name, f"教材{item['id']}{where}を読み直した。{text}")
        bookshelf._append(CARE_SEEN, {"at": bookshelf._now(), "who": name, "stamp": tgt["care"]["stamp"]})
    return {"status": "ok", "item": item, "text": text}


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    name = args[0] if args else "翠風"
    if "--reread" in argv:
        res = reread(name, dry="--dry" in argv)
    else:
        res = run(name, dry="--dry" in argv)
    it = res.get("item")
    head = f"教材{it['id']} {it['part']}/{it['total']}" if it else ""
    print(f"[{name}] {res['status']} {head} {res.get('msg', '')}")
    if res.get("text"):
        print("  ", res["text"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
