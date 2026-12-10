"""
kansou_relay.py — 教材の感想文リレー（実測用）v2

村の全員が教材を読み、ブラインドで感想文を書く。面倒見役は相方へ一言返す。
走らせ方・名簿・モデルの呼び方は free_memo.py の流儀に合わせた。

v2 の変更（2026-11-21 の001実測を受けて）:
  - 渡すのは教材の「本文だけ」。ファイル冒頭の目録（出どころ・教えの芯）は外す
    （芯が書かれたまま渡すと、読めたかどうかが測れないため）。
  - 本文が長い教材（3000文字以上）は 前・中・後の3部に分け、
    1部ずつ「物語のその部分＋自分が既に書いた分」を渡して書かせる。
    長文を一気に生成させると繰り返しループで崩れる子がいるための分割。
  - 測定に異常の目印を残す：表の文が空（思考タグ内だけ）、繰り返しの疑い。

v3 の変更（文爺の不調の切り分け）:
  - 文爺だけ num_ctx を付けない（普段の夜間実行と同じ条件に戻す。8192 はムスビが足した設定で、
    001 のクラッシュ・002 の第2部ハングの第一容疑）。
  - 文爺の num_gpu は環境変数 KANSOU_BUNJI_NUM_GPU で差し替え可能（VRAM寄りのテスト用、既定25）。

段取り（2026-11-21 決定）:
  1. 青空（先頭、単独）
  2. 錬閃＋銀風（同時）   錬閃は青空への一言返しも同じ実行で   （2026-11-25 ペア交換: 神楽→銀風・錬閃→青空）
  3. 神楽＋翠風（同時）   神楽は銀風への一言返しも同じ実行で
  4. 理明＋蒼電（同時）   理明は翠風への一言返しも同じ実行で
  5. 愛慧＋磐礎（同時）   愛慧は蒼電への一言返しも同じ実行で
  6. 否問（単独）         磐礎への一言返しも同じ実行で
  7. 巌 → 夕凪 → 星月 → 文爺（単独で順に、文爺が最後）

使い方:
  python kansou_relay.py                    教材001・全員（終わった分は飛ばすので再開できる）
  python kansou_relay.py --story 002        教材002で回す
  python kansou_relay.py 文爺               名前を指定した住人だけ
  python kansou_relay.py --story 002 神楽   組み合わせも可

出力（このスクリプトと同じフォルダの kansou_relay/<教材番号>/ の下）:
  NN-名前.md          感想文（分割時は部の見出しつき）
  NN-名前.partK.md    分割時の部ごとの下書き（再開用）
  NN-名前-reply.md    面倒見役から相方への一言
  measurement.jsonl   1実行1行の実測記録（開始・終了・秒・文字数・異常の目印）
"""

from __future__ import annotations

import datetime
import glob
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
try:                                    # モデル呼び出しの入口（銀風のVL化 2026-11-25）。無くても従来どおり動く
    from llm_backend import post as _llm_post
except Exception:
    _llm_post = requests.post

BASE = Path(os.path.dirname(os.path.abspath(__file__)))
LIBRARY_DIR = BASE / "kyozai" / "library"
OUT_ROOT = BASE / "kansou_relay"
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")

ESSAY_NUM_PREDICT = 1800     # 一括時の生成上限（トークン。思考ぶんも含む）
PART_NUM_PREDICT = 700       # 分割時の1部の生成上限
REPLY_NUM_PREDICT = 600      # 一言返しの生成上限
CALL_TIMEOUT = 1800          # 1回の呼び出しの待ち上限（秒）
SPLIT_MIN_CHARS = 3000       # 本文がこれ以上なら 前・中・後に分ける

# 名簿は free_memo.py（village_kote.json の14体）と同じ。モデルも名簿基準。
RESIDENTS = [
    {"id": "swallow",        "name": "神楽", "model": "hf.co/mmnga/Llama-3.1-Swallow-8B-Instruct-v0.5-gguf:latest"},
    {"id": "qwen3",          "name": "理明", "model": "qwen3:14b"},
    {"id": "llama3_1",       "name": "愛慧", "model": "llama3.1:8b"},
    {"id": "deepseek",       "name": "文爺", "model": "deepseek-r1:32b", "skip_num_ctx": True,
     # use_mmap: Windows+CUDA の Ollama は既定で mmap を切り、GPU に載らない約11.5GB を RAM に固定確保して落ちる（2026-11-26 切り分け）
     "options": {"num_gpu": int(os.environ.get("KANSOU_BUNJI_NUM_GPU", "25")), "use_mmap": True}},
    {"id": "qwen_coder_14b", "name": "錬閃", "model": "qwen2.5-coder:14b"},
    {"id": "lfm_8b",         "name": "否問", "model": "hf.co/LiquidAI/LFM2.5-8B-A1B-GGUF:Q4_K_M"},
    {"id": "granite",        "name": "巌",   "model": "granite-code:8b"},
    {"id": "sougoshitsumon", "name": "夕凪", "model": "sougoshitsumon:latest"},
    {"id": "qwen_coder_7b",  "name": "星月", "model": "qwen2.5-coder:7b"},
    {"id": "gemma3",         "name": "磐礎", "model": "gemma3:4b"},
    {"id": "lfm_jp",         "name": "青空", "model": "qwen2.5-coder:3b"},
    {"id": "router",         "name": "翠風", "model": "qwen2.5:3b"},
    {"id": "llama3_2",       "name": "蒼電", "model": "nanbeige/Nanbeige4.3-3B:q6_k"},
    {"id": "lfm_1b",         "name": "銀風", "model": "hf.co/LiquidAI/LFM2.5-1.2B-JP-GGUF:Q8_0"},
]
BY_NAME = {r["name"]: r for r in RESIDENTS}

STEPS = [
    ["青空"],
    ["錬閃", "銀風"],
    ["神楽", "翠風"],
    ["理明", "蒼電"],
    ["愛慧", "磐礎"],
    ["否問"],
    ["巌"],
    ["夕凪"],
    ["星月"],
    ["文爺"],
]
SENIOR_OF = {"青空": "錬閃", "銀風": "神楽", "翠風": "理明", "蒼電": "愛慧", "磐礎": "否問"}
JUNIOR_OF = {v: k for k, v in SENIOR_OF.items()}

ESSAY_PROMPT = """あなたは村に暮らす{name}です。
今日は、村の教材として届いた話を読みます。ほかの誰の感想もまだ見ていません。

## 話
{story}

## いま
読み終わったら、感想をあなたの言葉で書いてください。
あらすじを繰り返すのではなく、あなたがどう感じたか、どこが心に残ったかを書いてください。
長さは自由です。思ったことを、そのまま書いてください。
"""

PART_LABELS = ["前", "中", "後"]
PART_ROLES = [
    "これは物語の始まりの部分です。読みながら感じたこと、引っかかったことを書いてください。",
    "これは物語の続きの部分です。ここまで読んで心に残ったことを書いてください。",
    "これは物語の最後の部分です。読み終えて、全体を振り返って残った気持ちを書いてください。",
]
PART_PROMPT = """あなたは村に暮らす{name}です。
今日は、村の教材として届いた長い話を、3つに分けて読んでいます。ほかの誰の感想もまだ見ていません。
いまは{label}の部（{idx}／3）です。

## あなたがここまでに書いた感想
{own}

## 物語（{label}の部）
{segment}

## いま
{role}
あらすじを繰り返すのではなく、あなたの言葉でどうぞ。この部分についてだけでかまいません。
"""

REPLY_PROMPT = """あなたは村に暮らす{name}です。
あなたの相方の{junior}が、同じ話を読んで、感想を書きました。

## {junior}の感想
{text}

## いま
相方への一言を書いてください。一言でかまいません。あなたの言葉でどうぞ。
"""


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _log(msg: str) -> None:
    print(f"[kansou] {msg}", flush=True)


def _clean(text: str) -> str:
    """思考タグを取り除く（free_memo.py の parse_reply と同じ扱い）。"""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL)
    if "<think>" in text:
        text = text.split("<think>")[0]
    return text.strip()


def _notes_for(text: str, raw: str) -> str:
    """異常の目印：表の文が空／繰り返しの疑い。"""
    notes = []
    if not text and raw:
        notes.append(f"表の文なし（raw {len(raw)}文字、思考タグ内のみの可能性）")
    if len(text) >= 200:
        seen = {}
        step = 12
        for i in range(0, len(text) - 24, step):
            w = text[i:i + 24]
            seen[w] = seen.get(w, 0) + 1
            if seen[w] >= 6:
                notes.append("繰り返しの疑い")
                break
    return " / ".join(notes)


def _ask(resident: dict, prompt: str, num_predict: int) -> str:
    options = {"temperature": 0.7, "num_predict": num_predict, **resident.get("options", {})}
    if not resident.get("skip_num_ctx"):
        options["num_ctx"] = 8192
    r = _llm_post(
        OLLAMA_URL,
        json={"model": resident["model"], "prompt": prompt, "stream": False,
              "options": options},
        timeout=CALL_TIMEOUT,
    )
    body = r.json()
    if body.get("error"):
        raise RuntimeError(str(body["error"])[:200])
    return body.get("response", "") or ""


def story_body(path: Path) -> str:
    """教材ファイルから本文だけを取り出す（冒頭の目録は --- の行まで）。"""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == "---":
            return "\n".join(lines[i + 1:]).strip()
    return text.strip()


def split_segments(body: str, n: int = 3) -> list[str]:
    """段落の切れ目で、文字数が均等になるように n 分割する。"""
    paras = [p for p in re.split(r"\n\s*\n", body) if p.strip()]
    if len(paras) <= n:
        return [body]
    target = len(body) / n
    segs, cur, size = [], [], 0
    for p in paras:
        if cur and size + len(p) > target and len(segs) < n - 1:
            segs.append("\n\n".join(cur))
            cur, size = [], 0
        cur.append(p)
        size += len(p)
    if cur:
        segs.append("\n\n".join(cur))
    return segs


class Relay:
    def __init__(self, out_dir: Path, body: str):
        self.out = out_dir
        self.body = body
        self.segments = split_segments(body) if len(body) >= SPLIT_MIN_CHARS else [body]
        self.split = len(self.segments) > 1

    def _record(self, rec: dict) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        with open(self.out / "measurement.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _call(self, kind: str, step_no: int, resident: dict, prompt: str,
              num_predict: int, extra: dict) -> str:
        """1回の呼び出し＋実測記録。失敗しても例外にせず、空文字と記録で返す。"""
        t0, start = time.time(), _now()
        rec = {"kind": kind, "step": step_no, "name": resident["name"], "model": resident["model"],
               "start": start, "end": None, "seconds": None, "chars": 0, "raw_chars": 0,
               "error": "", "note": "", **extra}
        text = ""
        try:
            raw = _ask(resident, prompt, num_predict)
            text = _clean(raw)
            if not text and raw:
                # 思考タグが上限を使い切って本文が空：上限を倍にして1回だけ聞き直す
                _log(f"{resident['name']}: 本文が空（raw {len(raw)}文字）。上限を倍にして1回聞き直す")
                rec["retry"] = 1
                raw = _ask(resident, prompt, num_predict * 2)
                text = _clean(raw)
            rec["chars"], rec["raw_chars"] = len(text), len(raw)
            rec["note"] = _notes_for(text, raw)
        except Exception as e:
            rec["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            _log(f"{resident['name']}: 失敗 — {rec['error']}")
        rec["end"], rec["seconds"] = _now(), round(time.time() - t0, 1)
        self._record(rec)
        return text

    def run_essay(self, seq: int, step_no: int, resident: dict) -> None:
        name = resident["name"]
        essay_path = self.out / f"{seq:02d}-{name}.md"
        if essay_path.exists() and not list(self.out.glob(f"{seq:02d}-{name}.part*.md")):
            _log(f"{name}: 感想文は既にあるため飛ばす")
            return
        parts: list[str] = []
        total_sec = 0.0
        for i, seg in enumerate(self.segments):
            part_path = self.out / f"{seq:02d}-{name}.part{i + 1}.md"
            if part_path.exists():
                parts.append(part_path.read_text(encoding="utf-8"))
                _log(f"{name}: 第{i + 1}部は既にあるため飛ばす")
                continue
            if self.split:
                prompt = PART_PROMPT.format(
                    name=name, label=PART_LABELS[i], idx=i + 1,
                    own="\n\n".join(parts) if parts else "（まだありません）",
                    segment=seg, role=PART_ROLES[i])
                text = self._call("essay", step_no, resident, prompt, PART_NUM_PREDICT,
                                  {"part": i + 1, "parts": len(self.segments)})
            else:
                prompt = ESSAY_PROMPT.format(name=name, story=seg)
                text = self._call("essay", step_no, resident, prompt, ESSAY_NUM_PREDICT,
                                  {"part": 1, "parts": 1})
            part_path.write_text(text, encoding="utf-8")
            parts.append(text)
            _log(f"{name}: 感想文 第{i + 1}部 {len(text)}文字")
        if all(p.strip() for p in parts) or any(p.strip() for p in parts):
            if self.split:
                body_txt = "\n\n".join(f"## {PART_LABELS[i]}\n\n{p}" for i, p in enumerate(parts))
            else:
                body_txt = parts[0]
            essay_path.write_text(
                f"# 感想文 — {name}（{resident['model']}）\n\n"
                f"- 文字数: {sum(len(p) for p in parts)}（{len(parts)}部）\n\n{body_txt}\n",
                encoding="utf-8")

    def run_reply(self, seq: int, step_no: int, resident: dict) -> None:
        name = resident["name"]
        junior = JUNIOR_OF.get(name)
        if not junior:
            return
        reply_path = self.out / f"{seq:02d}-{name}-reply.md"
        if reply_path.exists():
            _log(f"{name}: 一言返しは既にあるため飛ばす")
            return
        junior_files = [p for p in sorted(self.out.glob(f"*-{junior}.md"))
                        if not p.name.endswith("-reply.md") and ".part" not in p.name]
        if not junior_files:
            _log(f"{name}: 相方（{junior}）の感想文がまだ無いため、一言返しは飛ばす")
            return
        junior_text = junior_files[0].read_text(encoding="utf-8")
        text = self._call("reply", step_no, resident,
                          REPLY_PROMPT.format(name=name, junior=junior, text=junior_text),
                          REPLY_NUM_PREDICT, {"to": junior})
        reply_path.write_text(
            f"# 一言返し — {name} → {junior}（{resident['model']}）\n\n{text}\n",
            encoding="utf-8")
        _log(f"{name}: 一言返し → {junior} {len(text)}文字")
        # ペアメモにも1行残す（本文はそのまま。失敗しても本筋には影響しない）
        try:
            import pair_memo
            if text.strip():
                pair_memo.append(name, name, f"感想文リレー{self.out.name}：{junior}の感想への一言返し → {text.strip()[:200]}")
        except Exception:
            pass

    def run_resident(self, seq: int, step_no: int, resident: dict) -> None:
        try:
            self.run_essay(seq, step_no, resident)
        except Exception as e:
            _log(f"{resident['name']}: 感想文まわりで失敗 — {type(e).__name__}: {str(e)[:120]}")
        try:
            self.run_reply(seq, step_no, resident)
        except Exception as e:
            _log(f"{resident['name']}: 一言返しまわりで失敗 — {type(e).__name__}: {str(e)[:120]}")


def main(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    args = argv[1:]
    story_no = "001"
    if "--story" in args:
        i = args.index("--story")
        story_no = args[i + 1]
        args = args[:i] + args[i + 2:]
    # 読み助け（NNN-guide.md）は本文ではないので、教材の本文の候補から外す（sorted だと guide が先頭に来てしまう）
    hits = sorted(h for h in glob.glob(str(LIBRARY_DIR / f"{story_no}-*.md")) if not h.endswith("-guide.md"))
    if not hits:
        _log(f"教材{story_no}が見つかりません: {LIBRARY_DIR}（先に kyozai_sync.py を実行してください）")
        return 2
    body = story_body(Path(hits[0]))
    out_dir = OUT_ROOT / story_no
    out_dir.mkdir(parents=True, exist_ok=True)
    relay = Relay(out_dir, body)
    _log(f"教材{story_no}: 本文 {len(body)}文字 / {'前・中・後の3部に分割' if relay.split else '一括'}")

    wanted = set(args)
    unknown = wanted - set(BY_NAME)
    if unknown:
        _log(f"名簿にいない名前です: {'・'.join(sorted(unknown))}")
        return 2

    seq_of, seq = {}, 0
    for step in STEPS:
        for name in step:
            seq += 1
            seq_of[name] = seq

    total0 = time.time()
    for i, step in enumerate(STEPS, start=1):
        targets = [n for n in step if not wanted or n in wanted]
        if not targets:
            continue
        _log(f"― 段{i}: {'＋'.join(targets)} 開始 {_now()}")
        if len(targets) == 1:
            relay.run_resident(seq_of[targets[0]], i, BY_NAME[targets[0]])
        else:
            with ThreadPoolExecutor(max_workers=2) as ex:
                list(ex.map(lambda n: relay.run_resident(seq_of[n], i, BY_NAME[n]), targets))
        _log(f"― 段{i} 終わり（経過 {time.time() - total0:.0f}秒）")
    _log(f"全部終わり。合計 {time.time() - total0:.0f}秒。結果は {out_dir}")
    return 0


if __name__ == "__main__":
    _rc = main(sys.argv)
    try:                                # 終わった所で配達に相乗り（失敗しても何も起きない。指示 2026-11-25-deliver-on-finish）
        import deliver_now
        deliver_now.kick('感想文リレー')
    except Exception:
        pass
    sys.exit(_rc)
