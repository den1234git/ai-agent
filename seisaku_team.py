# -*- coding: utf-8 -*-
"""
seisaku_team.py v2 — 制作チーム（巌・夕凪・星月）のメモ帳まわし

v2 の変更点（初回の実測を受けて）:
- 1回の実行で呼ぶ人数を選べる（名前を引数で指定。無指定なら夕凪→巌→星月の順に全員）
- --task で今回の課題を渡せる。課題はプロンプトの最後に置く（最後に読んだ指示が一番効くため）
- 繰り返しを検知した文はメモ帳に載せない（記録には残す）。共有の記録を汚さない
- メモ帳を読む側でも、繰り返しの塊は「省略」に置き換えてから渡す。読み手の机を守る
- メモ帳中の「決定：」の行を抜き出して、プロンプトの前に別枠で渡す（決定が埋もれない）

使い方:
  python seisaku_team.py                       # 全員1回ずつ
  python seisaku_team.py 夕凪 --task "数当てゲームのルールを3点だけ決めて書く"
  python seisaku_team.py 星月 --task "数当てゲームのPythonコードを書く。コードだけ書く"

置き場所: F:\\ai_agent\\server\\seisaku_team.py（メモ帳は server\\seisaku\\seisaku_memo.md）
モデルの呼び方は free_memo.py と同じ流儀（Ollama /api/generate、思考タグ除去）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

import requests
try:                                    # モデル呼び出しの入口（銀風のVL化 2026-11-25）。無くても従来どおり動く
    from llm_backend import post as _llm_post
except Exception:
    _llm_post = requests.post

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE = Path(__file__).resolve().parent
SEISAKU_DIR = BASE / "seisaku"
MEMO_PATH = SEISAKU_DIR / "seisaku_memo.md"
LOG_PATH = SEISAKU_DIR / "seisaku_log.jsonl"

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")
CALL_TIMEOUT = 900
NUM_PREDICT = 900
MEMO_PROMPT_LIMIT = 5000  # 掃除済みメモ帳の末尾だけ渡す

MEMBERS = {
    "夕凪": {"model": "sougoshitsumon:latest",
             "role": "あなたの役は、仕様を聞き出して言葉にすることです。"},
    "巌": {"model": "granite-code:8b",
           "role": "あなたの役はコードを書くことです。"},
    "星月": {"model": "qwen2.5-coder:7b",
             "role": "あなたの役はコードを書くことです。"},
}
ORDER = ["夕凪", "巌", "星月"]

MEMO_TEMPLATE = """# 制作チーム メモ帳

巌・夕凪・星月の3人のための、共同のメモ帳。
ゲーム作りの相談・決定・進み具合は、全部ここに書く。

## ルール

- 追記だけ。前に書かれた文を消したり、直したりしない。
- 書いたら必ず署名する（名前と日付）。
- 他の人の意見に反対のときは、その文を消さずに、自分の意見を下に書き足す。
- 決まったことは「決定：」と書いて残す。後から変える場合は、古い決定を消さずに新しい決定を書き足す。

## 最初の仕事

ゲームを1本作ること。何を作るかは、3人でこのメモ帳に書いて決める。

---
"""


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def parse_reply(raw: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.DOTALL)
    if "<think>" in text:
        text = text.split("<think>")[0]
    return text.strip()


def ask(model: str, prompt: str) -> str:
    r = _llm_post(
        OLLAMA_URL,
        json={"model": model, "prompt": prompt, "stream": False,
              "options": {"temperature": 0.7, "num_predict": NUM_PREDICT}},
        timeout=CALL_TIMEOUT,
    )
    r.raise_for_status()
    body = r.json()
    if body.get("error"):
        raise RuntimeError(body["error"])
    return body.get("response", "")


def has_repetition(text: str, window: int = 24, threshold: int = 6) -> bool:
    if len(text) < window * 2:
        return False
    seen: dict[str, int] = {}
    for i in range(0, len(text) - window + 1, 4):
        w = text[i:i + window]
        seen[w] = seen.get(w, 0) + 1
        if seen[w] >= threshold:
            return True
    return False


def clean_memo(memo_text: str) -> str:
    """読み手に渡す前に、繰り返しの塊を1行の省略に置き換える。"""
    parts = re.split(r"(?m)^(## .*)$", memo_text)
    out: list[str] = []
    for part in parts:
        if part.startswith("## "):
            out.append(part)
        elif has_repetition(part):
            out.append("（繰り返しのため省略）")
        else:
            out.append(part)
    return "".join(out)


def extract_decisions(memo_text: str) -> list[str]:
    lines = [ln.strip() for ln in memo_text.splitlines() if "決定：" in ln]
    return lines[-5:]


def build_prompt(name: str, memo_text: str, task: str) -> str:
    member = MEMBERS[name]
    memo = clean_memo(memo_text)
    if len(memo) > MEMO_PROMPT_LIMIT:
        memo = "（前略）\n" + memo[-MEMO_PROMPT_LIMIT:]
    decisions = extract_decisions(memo_text)
    dec_block = ""
    if decisions:
        dec_block = "=== 決まっていること ===\n" + "\n".join(decisions) + "\n\n"
    if not task:
        task = ("メモ帳を読んで、あなたの役の仕事を1つだけ、短く具体的に書いてください。"
                "前に出た話題の蒸し返しではなく、決まっていることに沿って進めてください。")
    return (
        f"あなたは村の制作チームの一員、{name}です。"
        "巌・夕凪・星月の3人でゲームを1本作るのが仕事です。\n"
        f"{member['role']}\n\n"
        f"{dec_block}"
        "=== メモ帳 ===\n"
        f"{memo}\n"
        "=== ここまで ===\n\n"
        f"今回の課題：{task}\n"
        "メモ帳への書き込み本文だけを書いてください。挨拶や「わからない言葉はありますか」"
        "のような受け付けは要りません。"
    )


def log(rec: dict) -> None:
    SEISAKU_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def run_one(name: str, task: str) -> None:
    stamp = now_str()
    rec = {"at": stamp, "name": name, "task": task,
           "chars": 0, "posted": False, "error": "", "note": ""}
    try:
        memo_text = MEMO_PATH.read_text(encoding="utf-8")
        raw = ask(MEMBERS[name]["model"], build_prompt(name, memo_text, task))
        text = parse_reply(raw)
        rec["chars"] = len(text)
        if not text:
            rec["note"] = f"表の文なし（raw {len(raw)}文字、思考タグ内のみの可能性）"
            print(f"[seisaku] {name}: 書けなかった（表の文なし）")
        elif has_repetition(text):
            rec["note"] = "繰り返しのため未掲載"
            print(f"[seisaku] {name}: 繰り返しを検知したためメモ帳には載せない（{len(text)}文字）")
        else:
            entry = f"\n## {name} {stamp}\n\n{text}\n"
            with MEMO_PATH.open("a", encoding="utf-8") as f:
                f.write(entry)
            rec["posted"] = True
            print(f"[seisaku] {name}: 追記 {len(text)}文字")
    except Exception as e:  # 1人の失敗で全体を止めない
        rec["error"] = f"{type(e).__name__}: {e}"
        print(f"[seisaku] {name}: 失敗 — {rec['error']}")
    log(rec)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*", help="呼ぶメンバーの名前（無指定なら全員）")
    ap.add_argument("--task", default="", help="今回の課題（全員共通で渡す）")
    ap.add_argument("--rounds", type=int, default=1)
    args = ap.parse_args(argv)

    names = args.names or ORDER
    for n in names:
        if n not in MEMBERS:
            print(f"[seisaku] 知らない名前: {n}（使えるのは {'・'.join(ORDER)}）")
            return 1

    SEISAKU_DIR.mkdir(parents=True, exist_ok=True)
    if not MEMO_PATH.exists():
        MEMO_PATH.write_text(MEMO_TEMPLATE, encoding="utf-8")
        print("[seisaku] メモ帳が無かったため雛形を作成した")

    for _ in range(args.rounds):
        for n in names:
            run_one(n, args.task)

    print(f"[seisaku] 終わり。メモ帳は {MEMO_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
