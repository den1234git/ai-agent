# -*- coding: utf-8 -*-
"""
bookshelf_check.py — 否問の「事実チェック係」

原則: 照合するのも、判定するのも、コード。モデル（否問）は、その結果を読んで一文で報告するだけ。
  1. 承認待ちの覚え書き候補（bookshelf.propose_note で出されたもの）のうち、まだ照合していないものを、コードが選ぶ
  2. 候補の文から「数字」「かぎ括弧の中」「名前・名詞（漢字・カタカナの2字以上）」を、コードが取り出し、
     教材の本文にあるかを、コードが照合する（数字は 3 ↔ 三 の書き分けも見る）
  3. 判定はコード: 数字とかぎ括弧が全部本文にあり、名前・名詞も8割以上あれば「本文にあった」、そうでなければ「要確認」
  4. 否問（モデル）が、その結果を一文で報告する。次のときは、モデルの文を捨てて、定型文にする
       空（1回だけ聞き直す）／長すぎ／見当たらない語が文に入っていない／「本文にあった」なのに否定語がある
  5. 結果は checks.jsonl（本棚の置き場）に残し、ペアメモ（否問）にも1行残す。点数は付けない。
  6. 承認するのは人のまま。この係は、承認も却下もしない（承認待ちの一覧に、照合の結果が添えられるだけ）

使い方:
  python bookshelf_check.py                    未照合の候補を1件、照合して報告する
  python bookshelf_check.py --dry              書き込まない（画面に出すだけ）
  python bookshelf_check.py --try 001 "文"      候補の文を、コードだけで照合してみる（何も書かない・モデルも呼ばない）
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
import unicodedata

import requests
try:                                    # モデル呼び出しの入口（銀風のVL化 2026-11-25）。無くても従来どおり動く
    from llm_backend import post as _llm_post
except Exception:
    _llm_post = requests.post

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import bookshelf

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")
RESIDENT = "否問"
CHECKS = "checks.jsonl"
MAX_CHARS = 160
NUM_PREDICT = 400
TERM_OK_RATIO = 0.8
NEG_WORDS = ("見当たら", "無い", "ありません", "違", "誤", "要確認")

_KANJI_DIGITS = "〇一二三四五六七八九"


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def _kanji_num(n: int) -> str:
    """0〜999 の漢数字（3→三, 12→十二, 36→三十六）。"""
    if n < 10:
        return _KANJI_DIGITS[n]
    if n < 100:
        t, o = divmod(n, 10)
        return ("" if t == 1 else _KANJI_DIGITS[t]) + "十" + (_KANJI_DIGITS[o] if o else "")
    h, r = divmod(n, 100)
    return ("" if h == 1 else _KANJI_DIGITS[h]) + "百" + (_kanji_num(r) if r else "")


def extract(note: str) -> dict:
    """候補の文から、照合する材料を取り出す（コード）。"""
    n = unicodedata.normalize("NFKC", note)
    quotes = [q for q in re.findall(r"[「『]([^」』]{1,40})[」』]", n) if q.strip()]
    rest = re.sub(r"[「『][^」』]{0,40}[」』]", " ", n)
    numbers = re.findall(r"\d+", rest)
    rest2 = re.sub(r"\d+[一-龥]{0,2}", " ", rest)   # 「36回分」「3年」「300円」は、数字の部分だけ照合する
    terms = []
    for t in re.findall(r"[一-龥々ァ-ヴー]{2,}", rest2):
        if t not in terms and not re.fullmatch(r"[一二三四五六七八九十百〇]+", t):
            terms.append(t)
    return {"numbers": numbers, "quotes": quotes, "terms": terms}


def verify(note: str, book_text: str) -> dict:
    """照合して、判定する（コード）。"""
    body = _norm(book_text)
    mat = extract(note)
    miss_num, miss_q, miss_t = [], [], []
    for x in mat["numbers"]:
        forms = {x}
        try:
            forms.add(_kanji_num(int(x)))
        except Exception:
            pass
        if not any(f in body for f in forms):
            miss_num.append(x)
    for q in mat["quotes"]:
        if _norm(q) not in body:
            miss_q.append(q)
    for t in mat["terms"]:
        if t not in body:
            miss_t.append(t)
    n_terms = len(mat["terms"])
    ratio = 1.0 if n_terms == 0 else (n_terms - len(miss_t)) / n_terms
    ok = not miss_num and not miss_q and ratio >= TERM_OK_RATIO
    missing = [f"数字「{x}」" for x in miss_num] + [f"「{q}」" for q in miss_q] + miss_t
    nothing = not (mat["numbers"] or mat["quotes"] or mat["terms"])
    return {"ok": ok and not nothing, "nothing": nothing, "missing": missing,
            "counts": {"numbers": len(mat["numbers"]), "quotes": len(mat["quotes"]), "terms": n_terms}}


def template(no: str, v: dict) -> str:
    if v["nothing"]:
        return f"教材{no}の覚え書き候補：照合できる数字・名前・かぎ括弧が無く、確認できませんでした。人の目で見てください。"
    if v["ok"]:
        if v["missing"]:
            return (f"教材{no}の覚え書き候補：数字とかぎ括弧は本文にありました。"
                    f"見当たらない語が少しあります（{'、'.join(v['missing'][:4])}）。表記違いかもしれません。")
        return f"教材{no}の覚え書き候補：数字・かぎ括弧・名前の語は、本文にすべてありました。"
    return (f"教材{no}の覚え書き候補：本文に見当たらないものがあります（{'、'.join(v['missing'][:5])}）。"
            "人の目で確認してください。")


def ask_model(no: str, note: str, v: dict) -> str:
    if v["ok"] and not v["missing"]:
        res = "コードの照合では、数字・かぎ括弧・名前の語が、全部本文にありました。"
    elif v["ok"]:
        res = "コードの照合では、数字とかぎ括弧は本文にありました。見当たらない語が少しありました：" + "、".join(v["missing"][:4])
    else:
        res = "コードの照合では、本文に見当たらないものがありました：" + "、".join(v["missing"][:5])
    prompt = (
        f"あなたは{RESIDENT}です。事実チェック係として、教材{no}の覚え書き候補について、"
        "コードが照合した結果を、村の仲間に1文で報告してください。\n\n"
        f"=== 覚え書き候補 ===\n{note}\n=== ここまで ===\n\n"
        f"=== 照合の結果（コードが出したもの） ===\n{res}\n=== ここまで ===\n\n"
        "結果をそのまま伝えてください。結果に無いことは足さず、承認や却下の判断も書かず、点数も付けず、報告の1文だけを出力してください。"
    )
    import bookshelf_reader
    model = bookshelf_reader.model_of(RESIDENT)
    for k in (1, 2):
        r = _llm_post(OLLAMA_URL, json={"model": model, "prompt": prompt, "stream": False,
                                            "options": {"temperature": 0.3, "num_predict": NUM_PREDICT * k,
                                                        "num_ctx": 4096}},
                          timeout=600)
        body = r.json()
        if body.get("error"):
            raise RuntimeError(str(body["error"])[:200])
        raw = body.get("response", "") or ""
        out = " ".join(re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).split())
        if out or not raw:
            return out
    return ""


def form_ok(text: str, v: dict) -> str:
    """モデルの文の形の条件。満たせば ""、満たさなければ理由。"""
    if not text:
        return "空"
    if len(text) > MAX_CHARS or "\n" in text:
        return "長すぎ"
    shown = v["missing"][:3]
    if not v["ok"] or v["missing"]:
        for m in shown:
            core = m.replace("数字「", "").replace("」", "").replace("「", "")
            if core not in text:
                return f"見当たらない語が文に入っていない（{core}）"
    if v["ok"] and not v["missing"]:
        if any(w in text for w in NEG_WORDS):
            return "「全部ある」なのに否定語がある"
    if not v["ok"] and "すべてあり" in text and "見当たら" not in text:
        return "「要確認」なのに、全部あると言っている"
    return ""


def report(no: str, note: str, book_text: str, asker=ask_model) -> tuple[dict, str, str]:
    """(判定, 報告の文, 出どころ)。出どころは 'model' か 'template:理由'。"""
    v = verify(note, book_text)
    try:
        t = asker(no, note, v)
    except Exception as e:
        return v, template(no, v), f"template:モデル失敗 {type(e).__name__}"
    why = form_ok(t, v)
    if why:
        return v, template(no, v), f"template:{why}"
    return v, t, "model"


def key_of(r: dict) -> str:
    return hashlib.sha1(f"{r.get('at','')}|{r.get('id','')}|{r.get('text','')}".encode("utf-8")).hexdigest()[:12]


def checks_by_key() -> dict:
    return {c["key"]: c for c in bookshelf._jsonl(CHECKS)}


def get_check(r: dict):
    """承認待ちの1件に添える、照合の結果（無ければ None）。"""
    return checks_by_key().get(key_of(r))


def find_target():
    """まだ照合していない承認待ちの候補を、コードが1件選ぶ。無ければ None。"""
    done = checks_by_key()
    for i, r in enumerate(bookshelf._pending_all(), 1):
        if r.get("status") == "pending" and key_of(r) not in done:
            return dict(r, n=i)
    return None


def run(dry: bool = False, asker=ask_model) -> dict | None:
    tgt = find_target()
    if not tgt:
        print(f"[{RESIDENT}] 照合する候補が無い")
        return None
    book = bookshelf.read_book(tgt["id"])
    if not book:
        print(f"[{RESIDENT}] 教材{tgt['id']}の本文が読めない")
        return None
    v, text, src = report(tgt["id"], tgt["text"], book, asker)
    print(f"[{RESIDENT}] 候補{tgt['n']}（教材{tgt['id']}）: {'本文にあった' if v['ok'] else '要確認'}")
    print(f"  {text}   ({src})")
    if dry:
        return {"ok": True, "dry": True}
    bookshelf._append(CHECKS, {"at": bookshelf._now(), "key": key_of(tgt), "n": tgt["n"], "id": tgt["id"],
                               "verdict": "ok" if v["ok"] else "check", "missing": v["missing"],
                               "report": text, "src": src})
    try:
        import pair_memo
        pair_memo.append(RESIDENT, RESIDENT, f"事実チェック：{text}")
    except Exception:
        pass
    print(f"[{RESIDENT}] ok")
    return {"ok": True}


def main(argv: list[str]) -> int:
    if "--try" in argv:
        i = argv.index("--try")
        no, note = argv[i + 1], argv[i + 2]
        v = verify(note, bookshelf.read_book(no))
        print("判定:", "本文にあった" if v["ok"] else "要確認", v)
        print(template(no, v))
        return 0
    r = run(dry="--dry" in argv)
    return 0 if r is not None or True else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
