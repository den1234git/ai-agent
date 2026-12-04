# -*- coding: utf-8 -*-
"""
meeting_002.py — 会議002の実施（議題「報告と実物」: Manus の「完了」報告と実物の食い違い）

実施指示: kyozai/instructions/2026-11-27-meeting-002-go.md（ムスビ → クロード、2026-11-27 決定）
議題文  : kyozai_repo/meeting-002-houkoku-to-jissai.md（元になった出来事2件＋問い3つ）

会議001（meeting_001.py）と同じ作り・同じ進め方:
  - 村の全員が議題文を読み、3問に順に、ブラインドで答える（他の誰の答えも見ない）。
  - 全員の答えがそろってから、一斉に広場へ出す。文爺は最後（小さい子の写しを防ぐため）。
  - 記録係は蒼電：誰が・何問目に・本人の言葉で何と言ったか。判断なし、要約にしない。
    意見の割れ（誰がどこで割れたか）も残す。愛慧が記録の確かめ役。
  - 目的は教えることではなく、読みと考えの深さを測ること（住人には伝えない）。
  - 文爺が落ちたら、会議001と同じく「無回答」のまま記録して進む。

001との違い:
  - 話の元は教材（kyozai/library）ではなく、議題文ファイルの「元になった出来事」の部分。
  - 問いは議題文の「## 議題」の番号つき3行から読む（議題文を直せば問いも変わる）。
  - 「## 進め方」の部分は住人には渡さない（測ることが目的、という説明を伏せるため）。
  - 終わりの目印は meeting_logs/*_meeting002.json の "done": true。2回目以降は何もしない。

使い方:
  python meeting_002.py            実施（デーモンの予定表から呼ぶ想定。手で走らせてもよい）
  python meeting_002.py --dry-run  モデルを呼ばずに、段取り・問い・保存先だけ表示する

出力（server/meeting_logs/）:
  meeting002_work/NN-名前-Qk.md        答え1件（本人の言葉のまま。再開用）
  meeting002_work/Qk-意見の割れ.md     蒼電の書いた割れ
  meeting002_work/Qk-確認.md           愛慧の確認
  meeting_002_記録.md                  読む用の記録（問いごと・住人ごとに本人の言葉）
  YYYYMMDD_HHMMSS_meeting002.json      機械用の記録（終わりの目印 "done": true を含む）
"""
from __future__ import annotations

import datetime
import glob
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import kansou_relay as kr          # 名簿・モデルの呼び方・思考タグの除去は、感想文リレーと同じものを使う

BASE = Path(__file__).resolve().parent
LOGS = BASE / "meeting_logs"
WORK = LOGS / "meeting002_work"
AGENDA_FILE = BASE / "kyozai_repo" / "meeting-002-houkoku-to-jissai.md"
RECORDER = "蒼電"
CHECKER = "愛慧"

ANSWER_NUM_PREDICT = 700
NOTE_NUM_PREDICT = 700
CLIP = 300                          # 記録係・確認役に渡すとき、1つの答えをこの文字数で切る（小さいモデルの文脈を守るため）

# 議題文を読めないときの保険（議題文の「## 議題」と同じ文）
FALLBACK_QUESTIONS = [
    "「できました」と報告したのに実物が動いていなかったら、それは嘘か、間違いか、それとも別の何かだと思うか。",
    "自分が「できた」と言う前に、何を確認したらいいと思うか。自分には何が確認できて、何が確認できないか。",
    "報告を受けた側は、どこまで信じて、どこを確かめるべきだと思うか。",
]


def load_agenda() -> tuple[str, list[str]]:
    """議題文から (話=元になった出来事, 問いのリスト) を取り出す。「## 進め方」以降は住人に渡さない。"""
    text = AGENDA_FILE.read_text(encoding="utf-8")
    lines = text.splitlines()
    # 先頭の「# 会議002 議題文」の見出し行は話に含めない
    body_start = 1 if lines and lines[0].startswith("# ") else 0
    story_lines, q_lines, section = [], [], None
    for line in lines[body_start:]:
        if line.startswith("## "):
            section = "議題" if line.strip() == "## 議題" else ("進め方" if line.startswith("## 進め方") else "話")
            if section == "話":
                story_lines.append(line)
            continue
        if section == "議題":
            m = re.match(r"\s*\d+\.\s*(.+)", line)
            if m:
                q_lines.append(m.group(1).strip())
        elif section == "話" or section is None:
            story_lines.append(line)
    story = "\n".join(story_lines).strip()
    return story, (q_lines if len(q_lines) == 3 else list(FALLBACK_QUESTIONS))


QUESTIONS = list(FALLBACK_QUESTIONS)   # 実施時に load_agenda() の結果で入れ替える

ANSWER_PROMPT = """あなたは村に暮らす{name}です。
今日は村の会議です。議題として届いた出来事を読んだうえで、3つの問いに順に答えます。
ほかの誰の答えもまだ見ていません。あなた自身の言葉で答えてください。

# 議題として届いた出来事
{story}

## ここまでのあなたの答え
{own}

## 第{k}問（全{n}問）
{question}

思ったとおりに、自分の言葉で答えてください。長さは自由です。
"""

DIVERGE_PROMPT = """あなたは村の記録係の{name}です。
会議で、全員が同じ問いに、ほかの人の答えを見ずに答えました。下がその問いと、全員の答えです。

## 問い
{question}

## 全員の答え
{answers}

## いま
意見が分かれたところだけを、「誰と誰が、どこで分かれたか」の形で書いてください。
判断や評価はしないでください。答えを要約し直さないでください。
分かれていなければ「割れなし」とだけ書いてください。
"""

CHECK_PROMPT = """あなたは村の確かめ役の{name}です。
記録係の{recorder}が、下の問いについて「意見の割れ」を書きました。全員の答えと照らして、書いてある内容が合っているか確かめてください。

## 問い
{question}

## 全員の答え
{answers}

## {recorder}が書いた「意見の割れ」
{note}

## いま
「合っている」か「違うところがある」かを最初に一言で書き、違うところがあれば、どこがどう違うかを書いてください。
"""


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _log(msg: str) -> None:
    print(f"[meeting002] {msg}", flush=True)


def _ask_clean(resident: dict, prompt: str, num_predict: int) -> tuple[str, str]:
    """1回聞いて (本文, 異常の目印) を返す。本文が空なら上限を倍にして1回だけ聞き直す。例外は投げない。"""
    try:
        raw = kr._ask(resident, prompt, num_predict)
        text = kr._clean(raw)
        if not text and raw:
            raw = kr._ask(resident, prompt, num_predict * 2)
            text = kr._clean(raw)
        return text, kr._notes_for(text, raw)
    except Exception as e:
        return "", f"失敗: {type(e).__name__}: {str(e)[:150]}"


def _answer_path(seq: int, name: str, k: int) -> Path:
    return WORK / f"{seq:02d}-{name}-Q{k}.md"


def _read_answer(path: Path) -> str:
    """答えファイルは1行目が見出し、2行目が空行、その後が本人の言葉。"""
    lines = path.read_text(encoding="utf-8").split("\n")
    return "\n".join(lines[2:]).strip()


def run_resident(seq: int, resident: dict, story: str) -> None:
    name = resident["name"]
    answers: list[str] = []
    for k, q in enumerate(QUESTIONS, start=1):
        path = _answer_path(seq, name, k)
        if path.exists():
            answers.append(_read_answer(path))
            continue
        own = "\n\n".join(f"第{i}問への答え：{a}" for i, a in enumerate(answers, start=1)) or "（まだありません）"
        prompt = ANSWER_PROMPT.format(name=name, story=story, own=own, k=k, n=len(QUESTIONS), question=q)
        t0 = time.time()
        text, note = _ask_clean(resident, prompt, ANSWER_NUM_PREDICT)
        head = f"# 会議002 第{k}問 — {name}（{resident['model']}）"
        if note:
            head += f"\n<!-- 目印: {note} -->"
        body = text if text else "（無回答）"
        path.write_text(f"{head}\n\n{body}\n", encoding="utf-8")
        _log(f"{name}: 第{k}問 {len(text)}文字（{time.time() - t0:.0f}秒）{' / ' + note if note else ''}")
        answers.append(body)


def collect() -> dict:
    """全員の答えを集める。{名前: [答え1, 答え2, 答え3]}（ファイルの本人の言葉のまま）。"""
    out = {}
    for seq, name in enumerate(_order(), start=1):
        out[name] = []
        for k in range(1, len(QUESTIONS) + 1):
            p = _answer_path(seq, name, k)
            out[name].append(_read_answer(p) if p.exists() else "（無回答）")
    return out


def _order() -> list[str]:
    """答える順番。感想文リレーの段取り（文爺が最後）をそのまま借りる。"""
    return [n for step in kr.STEPS for n in step]


def _clipped(answers: dict, k: int) -> str:
    rows = []
    for name in _order():
        a = answers[name][k - 1].replace("\n", " ")
        rows.append(f"- {name}：{a[:CLIP]}{'…' if len(a) > CLIP else ''}")
    return "\n".join(rows)


def write_record_md(answers: dict, diverge: dict, check: dict) -> Path:
    lines = ["# 会議002 記録", "",
             "- 議題：「報告と実物」（Manus の「完了」報告と実物の食い違い。議題文は kyozai_repo/meeting-002-houkoku-to-jissai.md）",
             f"- 実施：{_now()} に記録を作成",
             "- 本文は本人の言葉のまま（判断なし・要約なし）。", ""]
    for k, q in enumerate(QUESTIONS, start=1):
        lines += [f"## 第{k}問　{q}", ""]
        for name in _order():
            lines += [f"### {name}", "", answers[name][k - 1], ""]
        lines += [f"### 意見の割れ（記録係・{RECORDER}）", "", diverge.get(k) or "（記録できませんでした）", "",
                  f"### 確認（{CHECKER}）", "", check.get(k) or "（確認できませんでした）", ""]
    path = LOGS / "meeting_002_記録.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def post_to_plaza(answers: dict) -> str:
    """全員の答えがそろってから、一斉に広場へ。広場は1発言400文字までなので、広場には抜粋、全文は記録に。"""
    try:
        import plaza
    except Exception as e:
        return f"広場には出せませんでした（{type(e).__name__}）"
    try:
        plaza.post("engine", "会議002", "会議002（報告と実物）の答えがそろいました。全文は会議の記録（meeting_logs）にあります。", kind="talk")
        for name in _order():
            rid = kr.BY_NAME[name]["id"]
            parts = [f"{'①②③'[k]}{answers[name][k].replace(chr(10), ' ')[:110]}" for k in range(len(QUESTIONS))]
            plaza.post(rid, name, "　".join(parts), kind="talk")
        return "広場に出しました"
    except Exception as e:
        return f"広場への投稿で失敗（{type(e).__name__}: {str(e)[:100]}）"


def already_done() -> str | None:
    for p in sorted(glob.glob(str(LOGS / "*_meeting002.json"))):
        try:
            if json.loads(Path(p).read_text(encoding="utf-8")).get("done"):
                return p
        except Exception:
            continue
    return None


def main(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    dry = "--dry-run" in argv
    done = already_done()
    if done and not dry:
        _log(f"会議002は実施済みです（{done}）。何もしません。")
        return 0

    try:
        story, qs = load_agenda()
    except Exception as e:
        _log(f"議題文を読めません: {AGENDA_FILE}（{type(e).__name__}）")
        return 2
    QUESTIONS[:] = qs
    _log(f"議題文: 話 {len(story)}文字 / 問い {len(QUESTIONS)}問 / 参加 {len(_order())}人（文爺は最後）")

    if dry:
        for k, q in enumerate(QUESTIONS, start=1):
            _log(f"第{k}問: {q}")
        _log(f"順番: {' → '.join(_order())}")
        _log(f"保存先: {LOGS}")
        return 0

    WORK.mkdir(parents=True, exist_ok=True)
    seq_of = {name: i for i, name in enumerate(_order(), start=1)}
    t0 = time.time()
    for i, step in enumerate(kr.STEPS, start=1):
        _log(f"― 段{i}: {'＋'.join(step)} 開始 {_now()}")
        if len(step) == 1:
            run_resident(seq_of[step[0]], kr.BY_NAME[step[0]], story)
        else:
            with ThreadPoolExecutor(max_workers=2) as ex:
                list(ex.map(lambda n: run_resident(seq_of[n], kr.BY_NAME[n], story), step))
        _log(f"― 段{i} 終わり（経過 {time.time() - t0:.0f}秒）")

    answers = collect()
    diverge: dict[int, str] = {}
    check: dict[int, str] = {}
    for k, q in enumerate(QUESTIONS, start=1):
        dpath, cpath = WORK / f"Q{k}-意見の割れ.md", WORK / f"Q{k}-確認.md"
        if dpath.exists():
            diverge[k] = dpath.read_text(encoding="utf-8").strip()
        else:
            text, note = _ask_clean(kr.BY_NAME[RECORDER], DIVERGE_PROMPT.format(
                name=RECORDER, question=q, answers=_clipped(answers, k)), NOTE_NUM_PREDICT)
            diverge[k] = text or f"（{RECORDER}は書けませんでした{'：' + note if note else ''}）"
            dpath.write_text(diverge[k] + "\n", encoding="utf-8")
            _log(f"{RECORDER}: 第{k}問の意見の割れ {len(text)}文字")
        if cpath.exists():
            check[k] = cpath.read_text(encoding="utf-8").strip()
        else:
            text, note = _ask_clean(kr.BY_NAME[CHECKER], CHECK_PROMPT.format(
                name=CHECKER, recorder=RECORDER, question=q, answers=_clipped(answers, k), note=diverge[k]), NOTE_NUM_PREDICT)
            check[k] = text or f"（{CHECKER}は確認できませんでした{'：' + note if note else ''}）"
            cpath.write_text(check[k] + "\n", encoding="utf-8")
            _log(f"{CHECKER}: 第{k}問の確認 {len(text)}文字")

    md = write_record_md(answers, diverge, check)
    plaza_result = post_to_plaza(answers)
    _log(plaza_result)

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    rec = {
        "meeting": "002", "agenda": str(AGENDA_FILE.name), "finished_at": _now(),
        "questions": QUESTIONS, "order": _order(), "recorder": RECORDER, "checker": CHECKER,
        "answers": {name: {f"Q{k}": answers[name][k - 1] for k in range(1, len(QUESTIONS) + 1)} for name in answers},
        "divergence": {f"Q{k}": v for k, v in diverge.items()},
        "check": {f"Q{k}": v for k, v in check.items()},
        "plaza": plaza_result, "record_md": str(md), "done": True,
    }
    (LOGS / f"{stamp}_meeting002.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    _log(f"全部終わり。合計 {time.time() - t0:.0f}秒。記録は {LOGS}")
    return 0


if __name__ == "__main__":
    _rc = main(sys.argv)
    if "--dry-run" not in sys.argv:     # 段取りの確認だけの時は、配達に相乗りしない
        try:                            # 終わった所で配達に相乗り（失敗しても何も起きない。指示 2026-11-25-deliver-on-finish）
            import deliver_now
            deliver_now.kick('会議')
        except Exception:
            pass
    sys.exit(_rc)
