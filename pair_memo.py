# -*- coding: utf-8 -*-
"""
pair_memo.py — ペアメモ（ペアごとの共有メモ帳）

仕様: mura-kyozai/instructions/2026-11-23-pair-memo-spec.md（ムスビ）
  - ペアごとに1ファイル。追記式＋署名。書き換え禁止（間違いは末尾に取り消しの行を足す）
  - 読める人：ペアの2人だけ。緊急時のみ文爺が open_by_elder で開封（記録が残る）。本人は権利として読める
  - 置き場所：F:\\kagura\\pair_memo\\（git の外。環境変数 PAIR_MEMO_DIR で変更可）
  - la_deliver（配達）の対象にしない。公開しない。

他のスクリプトは、このファイルの関数だけで読み書きすること（直接ファイルを開かない）。

使い方（コードから）:
  import pair_memo
  pair_memo.append("翠風", "翠風", "ここが分からなかった")      # (誰のペアか, 署名, 本文)
  pair_memo.read_last("理明", n=8)                              # 直近N行（ペアの2人が使う）
  pair_memo.retract("翠風", "2026-11-23 13:40", "言い間違い")   # 自分の行を取り消す（追記）
  pair_memo.open_by_elder("理明", "崩壊が続き外のログで原因が見えない")  # 緊急。記録が残る

使い方（本人・コマンド）:
  python pair_memo.py list
  python pair_memo.py close-retired    # 解消した組（神楽・青空／錬閃・銀風）のメモを閉じる。1回でよい
  python pair_memo.py show 理明        # 理明・翠風のペアのメモを全部表示（本人の権利。記録は残さない）
"""
from __future__ import annotations

import datetime
import json
import os
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

MEMO_DIR = Path(os.environ.get("PAIR_MEMO_DIR", r"F:\kagura\pair_memo"))
OPEN_LOG = "_open_log.jsonl"
EMERGENCY = ("外のログから原因が見えない崩壊・無応答", "内容が外部に出た疑い", "本人の求め")

# ペア定義（village_pairs.py と同じ。取り込めなければ固定値を使う）
try:
    from village_pairs import PAIRS as _PAIRS
    _PAIR_LIST = [(p["senior_name"], p["junior_name"]) for p in _PAIRS]
except Exception:
    _PAIR_LIST = [("理明", "翠風"), ("愛慧", "蒼電"), ("否問", "磐礎"),
                  ("神楽", "銀風"), ("錬閃", "青空")]      # 2026-11-25 にペア交換


# 解消した組（2026-11-25のペア交換まで）。メモは消さず、閉じて残す。
try:
    from village_pairs import RETIRED_PAIRS as _RETIRED
except Exception:
    _RETIRED = [("神楽", "青空"), ("錬閃", "銀風")]


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def pair_of(name: str):
    """名前から (先輩, 後輩) を返す。ペアに属さなければ None。"""
    for s, j in _PAIR_LIST:
        if name in (s, j):
            return (s, j)
    return None


def _path(pair) -> Path:
    return MEMO_DIR / f"{pair[0]}-{pair[1]}.md"


def _one_line(text: str) -> str:
    return " ".join((text or "").split())


def append(who: str, author: str, text: str) -> bool:
    """who のペアのメモに、author の署名で1行追記する。失敗しても例外は出さず False。
    署名できるのはペアの2人だけ。"""
    try:
        pair = pair_of(who)
        if not pair or author not in pair:
            return False
        text = _one_line(text)
        if not text:
            return False
        MEMO_DIR.mkdir(parents=True, exist_ok=True)
        p = _path(pair)
        new = not p.exists()
        with open(p, "a", encoding="utf-8", newline="\n") as f:
            if new:
                f.write(f"# ペアメモ — {pair[0]}・{pair[1]}\n\n"
                        "追記式。書き換え禁止（間違いは取り消しの行を足す）。\n\n")
            f.write(f"- [{_now()}] {author}: {text}\n")
        return True
    except Exception:
        return False


def retract(author: str, stamp: str, reason: str) -> bool:
    """author 自身の、[stamp] の行を取り消す（元の行は残し、取り消しの行を足す）。"""
    return append(author, author, f"（取り消し）[{stamp}] の私の行は取り消す。理由: {_one_line(reason)}")


def _lines(pair) -> list[str]:
    p = _path(pair)
    if not p.exists():
        return []
    return [l for l in p.read_text(encoding="utf-8").splitlines() if l.startswith("- [")]


def read_last(who: str, n: int = 8) -> list[str]:
    """ペアの2人が、直近 n 行を読む（小さいモデルが破綻しないよう量を絞る）。"""
    pair = pair_of(who)
    return _lines(pair)[-n:] if pair else []


def open_by_elder(who: str, reason: str) -> list[str]:
    """文爺の緊急開封。全文を返し、開封の記録を残す。事後に本人へ報告すること。"""
    pair = pair_of(who)
    if not pair:
        return []
    try:
        MEMO_DIR.mkdir(parents=True, exist_ok=True)
        with open(MEMO_DIR / OPEN_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": _now(), "by": "文爺", "pair": list(pair),
                                "reason": _one_line(reason)}, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return _lines(pair)


def close_retired() -> list[str]:
    """解消した組のメモの末尾に「閉じた」の行を足す（元の行は残す。もう一度呼んでも二重には足さない）。"""
    done = []
    for pair in _RETIRED:
        p = _path(pair)
        if not p.exists():
            continue
        if any("【閉じる】" in l for l in p.read_text(encoding="utf-8").splitlines()):
            continue
        with open(p, "a", encoding="utf-8", newline="\n") as f:
            f.write(f"\n- [{_now()}] 【閉じる】2026-11-25 のペア交換で、{pair[0]}・{pair[1]}の組は解消した。"
                    "このメモは消さずに残す。これ以降は追記しない。\n")
        done.append(f"{pair[0]}・{pair[1]}")
    return done


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "list":
        print(f"置き場所: {MEMO_DIR}")
        for s, j in _PAIR_LIST:
            n = len(_lines((s, j)))
            print(f"  {s}・{j}: {n}行")
        if (MEMO_DIR / OPEN_LOG).exists():
            print("文爺の開封の記録あり:", MEMO_DIR / OPEN_LOG)
        return 0
    if len(argv) >= 2 and argv[1] == "close-retired":
        d = close_retired()
        print("閉じた: " + "、".join(d) if d else "閉じるものは無かった（無いか、すでに閉じてある）")
        return 0
    if len(argv) >= 3 and argv[1] == "show":
        pair = pair_of(argv[2])
        if not pair:
            print("ペアに属さない名前:", argv[2])
            return 0
        print("\n".join(_lines(pair)) or "（まだ何も書かれていない）")
        return 0
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
