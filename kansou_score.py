# -*- coding: utf-8 -*-
"""
kansou_score.py — 感想文リレーの出力を数える（読むだけ。何も書き換えない）

使い方:
  python kansou_score.py 003            # kansou_relay\003 を数える
  python kansou_score.py 001 002 003    # 並べて出す
  python kansou_score.py 003 --json     # 機械可読

指標（議題 2026-11-23 の返信 §3）:
  M1 完走      空でない感想文の人数 / 全員
  M2 繰り返し率  同じ文の2回目以降の割合。30%超は「繰り返し」として M3 の対象から外す
  M3 固有語     教材の本文にある語が、重複を除いた感想に何種類出たか
  M4 一言返し   空でなく、相方の感想の語を1つ以上含むか
  M6 異常文字   簡体字など想定外の文字の件数
語リスト: kansou_relay/terms_NNN.txt（1行1語）があればそれを使う。
         無ければ教材本文の漢字・カタカナ語から自動で作る（仮。ムスビの語リストが来たら置き換え）。
"""
from __future__ import annotations
import json, re, sys
from collections import Counter
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

HERE = Path(__file__).resolve().parent
RELAY = HERE / "kansou_relay"
LIBRARY = HERE / "kyozai" / "library"
DUP_LIMIT = 0.30
NAMES = ["青空","神楽","銀風","錬閃","翠風","理明","蒼電","愛慧","磐礎","否問","巌","夕凪","星月","文爺"]
SIMPLIFIED = set("银这们说话为见过还时对没从样让关长电门问间闪风难觉读书无动")  # 日本語では使わない字体


def _split_sents(t: str) -> list[str]:
    return [s.strip() for s in re.split(r"[。！？\n]", t) if len(s.strip()) > 6]


def _strip_head(t: str) -> str:
    """essay/reply ファイルの見出し・文字数の行を除く"""
    lines = [l for l in t.splitlines() if not l.startswith("#") and not l.startswith("- 文字数")]
    return "\n".join(lines).strip()


def dedup(t: str) -> tuple[str, float, int]:
    s = _split_sents(t)
    c = Counter(s)
    rate = (len(s) - len(c)) / len(s) if s else 0.0
    return "。".join(c.keys()), rate, len(s)


def story_terms(no: str) -> tuple[list[str], str]:
    f = RELAY / f"terms_{no}.txt"
    if f.exists():
        return [l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip()], "terms_%s.txt" % no
    hits = [h for h in LIBRARY.glob(f"{no}-*.md") if not h.name.endswith("-guide.md")]
    if not hits:
        return [], "なし"
    t = hits[0].read_text(encoding="utf-8")
    t = t.split("\n---\n", 1)[1] if "\n---\n" in t else t
    runs = re.findall(r"[一-龥]{2,}|[ァ-ヶー]{3,}", t)
    return sorted(set(runs)), "自動（本文の漢字・カタカナ語）"


def score(no: str) -> dict:
    d = RELAY / no
    terms, src = story_terms(no)
    rows, replies = [], []
    for p in sorted(d.glob("[0-9][0-9]-*.md")):
        n = p.stem
        if n.endswith("-reply") or ".part" in n:
            continue
        name = n.split("-", 1)[1]
        text = _strip_head(p.read_text(encoding="utf-8"))
        dd, rate, ns = dedup(text)
        hit = [w for w in terms if w in dd]
        rows.append({"name": name, "chars": len(text), "dup_rate": round(rate, 2),
                     "terms": len(hit), "repeat": rate > DUP_LIMIT,
                     "odd": sum(ch in SIMPLIFIED for ch in text), "_text": text})
    by = {r["name"]: r for r in rows}
    for p in sorted(d.glob("[0-9][0-9]-*-reply.md")):
        name = p.stem.split("-")[1]
        text = _strip_head(p.read_text(encoding="utf-8"))
        # 相方 = reply 内ではなく measurement の "to" から
        junior = None
        m = d / "measurement.jsonl"
        if m.exists():
            for l in m.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(l)
                except Exception:
                    continue
                if r.get("kind") == "reply" and r.get("name") == name and r.get("to"):
                    junior = r["to"]
        jt = by.get(junior, {}).get("_text", "")
        jwords = set(re.findall(r"[一-龥]{2,}|[ァ-ヶー]{3,}", dedup(jt)[0]))
        touch = [w for w in jwords if w in text and not any(n in w for n in NAMES)]
        replies.append({"name": name, "to": junior, "chars": len(text),
                        "ok": bool(text) and bool(touch), "touch": touch[:3],
                        "odd": sum(ch in SIMPLIFIED for ch in text)})
    for r in rows:
        r.pop("_text")
    n_ok = sum(1 for r in rows if r["chars"] > 0)
    expected = set(by)
    m = d / "measurement.jsonl"
    if m.exists():
        for l in m.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(l)
            except Exception:
                continue
            if r.get("kind") == "essay":
                expected.add(r["name"])
    missing = sorted(expected - {r["name"] for r in rows if r["chars"] > 0})
    return {"story": no, "terms_source": src, "terms_n": len(terms),
            "M1": f"{n_ok}/{len(expected)}", "missing": missing, "essays": rows, "replies": replies,
            "M4": f"{sum(1 for r in replies if r['ok'])}/{len(replies)}",
            "M6": sum(r["odd"] for r in rows) + sum(r["odd"] for r in replies)}


def show(s: dict) -> None:
    print(f"=== {s['story']}  語リスト: {s['terms_source']}（{s['terms_n']}語）")
    print(f"M1 完走 {s['M1']}   M4 一言返し成立 {s['M4']}   M6 異常文字 {s['M6']}件")
    if s["missing"]:
        print(f"  欠け: {'・'.join(s['missing'])}")
    print(f"{'名前':<4}{'文字':>5}{'重複率':>7}{'固有語':>6}  備考")
    for r in s["essays"]:
        note = "繰り返し→M3対象外" if r["repeat"] else ""
        if r["odd"]:
            note += f" 異常文字{r['odd']}"
        print(f"{r['name']:<4}{r['chars']:>5}{r['dup_rate']:>7.0%}{r['terms']:>6}  {note}")
    ok = [r["terms"] for r in s["essays"] if not r["repeat"] and r["chars"] > 0]
    if ok:
        ok.sort()
        print(f"M3 中央値 {ok[len(ok)//2]}種（繰り返しを除く{len(ok)}人）  最小 {ok[0]}")
    for r in s["replies"]:
        print(f"  返し {r['name']}→{r['to']} {r['chars']}字 {'○' if r['ok'] else '×'} {'・'.join(r['touch'])}")


def main(argv: list[str]) -> int:
    nos = [a for a in argv[1:] if not a.startswith("--")]
    if not nos:
        print(__doc__)
        return 0
    res = [score(n) for n in nos if (RELAY / n).is_dir()]
    if "--json" in argv:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        for s in res:
            show(s)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
