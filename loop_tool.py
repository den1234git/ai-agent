# -*- coding: utf-8 -*-
"""
loop_tool.py — 「作る → 自分で確認する → 自分で直す」を回す道具（2026-11-30）

目的:
  AIが自分で作ったものを、出す前に自分で見直して直す。その繰り返しの枠だけを作る。
  道具（翻訳・絵・3D など）の中身には依存しない。モデルも差し替え口（models.json のキー）で選ぶだけ。
  採点・他のAIとの比較・評価待ちの上限は、この枠ができたあとの話（ここには入れていない）。

形:
  1. make(task)                   作る
  2. check(artifact, task)        確認する。{"ok": bool, "problems": [str], "notes": str} を返す
  3. fix(artifact, problems, task)  確認で見つかった点だけを直す
  4. 通るか、回数の上限（既定3、最大5）か、時間の上限で止まる
  5. 経過（各回の成果物・見つかった点）を JSON で返し、loop_logs/ に残す

安全のための決まり:
  - 書き込み先は loop_logs/ の中だけ（呼ぶ側が任意のパスを渡す口は無い）
  - 回数・1回の呼び出し・全体の時間に上限がある
  - make/check/fix が例外を出しても止まらず、その回の問題として記録して終わる
  - 直らなかったときは「直らなかった」と status に書いて返す（できたふりをしない）

使い方（PowerShell、F:\\ai_agent\\server で）:
  python loop_tool.py --selftest                      モデルを呼ばずに、ループの動きだけ確かめる
  python loop_tool.py --dry-run "お題"                段取りだけ表示（モデルは呼ばない）
  python loop_tool.py "お題" [--model qwen3] [--rounds 3] [--rule "守る条件"]
                                                      実際にモデルで回す。--model は models.json の "models" のキー
  python loop_tool.py "お題" --json                   結果を JSON だけで出す（AIから呼ぶとき用）

AIから呼ぶとき（Python）:
  from loop_tool import run_loop, llm_make, llm_check, llm_fix
  result = run_loop("お題", make=..., check=..., fix=..., max_rounds=3)
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
import time
from pathlib import Path
from typing import Callable

BASE = Path(__file__).resolve().parent
LOG_DIR = BASE / "loop_logs"
RESULT_DIR = LOG_DIR / "results"
CONFIG_PATH = BASE / "models.json"

OLLAMA_GENERATE = "http://localhost:11434/api/generate"
MAX_ROUNDS_CAP = 5            # 回数の上限（これ以上は指定されても5）
DEFAULT_ROUNDS = 3
CALL_TIMEOUT = 300            # モデル1回の呼び出し（秒）
TOTAL_TIMEOUT = 20 * 60       # ループ全体（秒）
ARTIFACT_KEEP = 4000          # 記録に残す成果物の最大文字数（長いものは切って残す）


# ── 記録 ────────────────────────────────────────────────

def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _log(msg: str) -> None:
    print(f"[loop] {msg}", file=sys.stderr, flush=True)   # stdout は --json の結果だけにする
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        day = datetime.datetime.now().strftime("%Y%m%d")
        with open(LOG_DIR / f"{day}.log", "a", encoding="utf-8") as f:
            f.write(f"{_now()} {msg}\n")
    except Exception:
        pass


def _short(x, n: int = ARTIFACT_KEEP):
    s = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + f"…（{len(s)}文字のうち先頭{n}文字）"


def _save_result(name: str, result: dict) -> str:
    try:
        RESULT_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        safe = re.sub(r"[^0-9A-Za-z_\-ぁ-んァ-ン一-龥]", "_", name)[:40] or "loop"
        path = RESULT_DIR / f"{ts}_{safe}.json"
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(path)
    except Exception as e:
        _log(f"結果の保存に失敗: {type(e).__name__}: {e}")
        return ""


# ── ループ本体（道具に依存しない） ───────────────────────────

def _norm_check(r) -> dict:
    """check の返り値を {"ok","problems","notes"} にそろえる。形が違えば「通っていない」と扱う。"""
    if isinstance(r, dict) and "ok" in r:
        probs = r.get("problems") or []
        if isinstance(probs, str):
            probs = [probs]
        return {"ok": bool(r["ok"]) and not probs, "problems": [str(p) for p in probs],
                "notes": str(r.get("notes", ""))}
    return {"ok": False, "problems": ["確認の返り値が想定の形ではありません"], "notes": _short(r, 200)}


def run_loop(task: str, make: Callable, check: Callable, fix: Callable,
             *, max_rounds: int = DEFAULT_ROUNDS, name: str = "loop",
             total_timeout: float = TOTAL_TIMEOUT, save: bool = True) -> dict:
    """作る→確認→直す を、通るか上限まで回す。結果の dict を返す。"""
    rounds_cap = max(1, min(int(max_rounds), MAX_ROUNDS_CAP))
    started = time.time()
    history: list[dict] = []
    artifact = None
    status = "gave_up"
    reason = ""

    # 作る
    try:
        artifact = make(task)
    except Exception as e:
        reason = f"作る段で失敗: {type(e).__name__}: {str(e)[:200]}"
        history.append({"round": 0, "step": "make", "error": reason})
        _log(reason)
        result = _result(name, task, "failed", reason, artifact, history, started, rounds_cap)
        if save:
            result["saved_to"] = _save_result(name, result)
        return result
    history.append({"round": 0, "step": "make", "artifact": _short(artifact)})

    for rnd in range(1, rounds_cap + 1):
        if time.time() - started > total_timeout:
            reason = f"全体の時間上限（{int(total_timeout)}秒）に達した"
            break
        # 確認する
        try:
            chk = _norm_check(check(artifact, task))
        except Exception as e:
            chk = {"ok": False, "problems": [f"確認の段で失敗: {type(e).__name__}: {str(e)[:200]}"], "notes": ""}
        history.append({"round": rnd, "step": "check", "ok": chk["ok"],
                        "problems": chk["problems"], "notes": chk["notes"]})
        _log(f"{name} 第{rnd}回 確認: {'通った' if chk['ok'] else '見つかった点 ' + str(len(chk['problems'])) + '件'}")
        if chk["ok"]:
            status = "passed"
            break
        if rnd == rounds_cap:
            reason = f"{rounds_cap}回直しても通らなかった"
            break
        # 直す
        try:
            new_artifact = fix(artifact, chk["problems"], task)
            if new_artifact is None or (isinstance(new_artifact, str) and not new_artifact.strip()):
                raise ValueError("直した結果が空です")
            artifact = new_artifact
            history.append({"round": rnd, "step": "fix", "artifact": _short(artifact)})
        except Exception as e:
            reason = f"直す段で失敗: {type(e).__name__}: {str(e)[:200]}"
            history.append({"round": rnd, "step": "fix", "error": reason})
            _log(reason)
            break

    result = _result(name, task, status, reason, artifact, history, started, rounds_cap)
    if save:
        result["saved_to"] = _save_result(name, result)
    return result


def _result(name, task, status, reason, artifact, history, started, rounds_cap) -> dict:
    return {
        "name": name, "task": task, "status": status,   # passed / gave_up / failed
        "reason": reason, "artifact": artifact,
        "rounds_used": sum(1 for h in history if h.get("step") == "check"),
        "rounds_cap": rounds_cap, "seconds": round(time.time() - started, 1),
        "finished_at": _now(), "history": history,
    }


# ── モデル1つで回すための部品（作る・確認・直す） ──────────────

def resolve_model(key: str | None) -> str:
    """models.json の "models" のキー（例 qwen3）→ Ollama 側のモデル名。キーでなければそのまま名前として使う。"""
    d = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    models = d.get("models", {})
    if not key:
        key = d.get("default_model")
    return models.get(key, key)


def llm_call(model_name: str, prompt: str, timeout: int = CALL_TIMEOUT) -> str:
    """llm_backend.post 経由でモデルを1回呼ぶ（巌・銀風のように llama-server に回すモデルも同じ呼び方）。"""
    import llm_backend
    r = llm_backend.post(OLLAMA_GENERATE, json={"model": model_name, "prompt": prompt, "stream": False},
                         timeout=timeout)
    r.raise_for_status()
    text = (r.json().get("response") or "").strip()
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def llm_make(model_name: str, rule: str = "") -> Callable:
    def make(task: str) -> str:
        p = f"次のお題に答えてください。\n\nお題:\n{task}\n"
        if rule:
            p += f"\n守る条件:\n{rule}\n"
        p += "\n答えだけを書いてください。"
        return llm_call(model_name, p)
    return make


def _parse_check_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        return {"ok": False, "problems": ["確認の返事を読み取れませんでした"], "notes": _short(text, 200)}
    try:
        d = json.loads(m.group(0))
    except Exception:
        return {"ok": False, "problems": ["確認の返事がJSONになっていません"], "notes": _short(text, 200)}
    return {"ok": bool(d.get("ok")), "problems": d.get("problems") or [], "notes": str(d.get("notes", ""))}


def llm_check(model_name: str, rule: str = "",
              mechanical: list[Callable] | None = None) -> Callable:
    """機械でできる確認（mechanical: 関数のリスト。問題の文字列リストを返す）を先にやり、そのあと自分（モデル）が見直す。"""
    def check(artifact, task: str) -> dict:
        problems: list[str] = []
        for fn in (mechanical or []):
            try:
                problems += [str(x) for x in (fn(artifact, task) or [])]
            except Exception as e:
                problems.append(f"機械の確認で失敗: {type(e).__name__}: {str(e)[:120]}")
        p = ("あなたは、自分が作ったものを見直します。多角的に（お題に答えているか、条件を守っているか、"
             "事実や数字に誤りがないか、読みやすいか）確認してください。\n\n"
             f"お題:\n{task}\n\n")
        if rule:
            p += f"守る条件:\n{rule}\n\n"
        p += (f"作ったもの:\n{artifact}\n\n"
              "次のJSONだけを返してください。直す必要がなければ ok を true、problems は空にします。\n"
              '{"ok": true か false, "problems": ["直すべき点を1つずつ"], "notes": "一言"}')
        try:
            r = _parse_check_json(llm_call(model_name, p))
        except Exception as e:
            r = {"ok": False, "problems": [f"見直しの呼び出しに失敗: {type(e).__name__}: {str(e)[:120]}"], "notes": ""}
        problems += [str(x) for x in r["problems"]]
        return {"ok": r["ok"] and not problems, "problems": problems, "notes": r["notes"]}
    return check


def llm_fix(model_name: str, rule: str = "") -> Callable:
    def fix(artifact, problems: list[str], task: str) -> str:
        plist = "\n".join(f"- {x}" for x in problems)
        p = (f"お題:\n{task}\n\n")
        if rule:
            p += f"守る条件:\n{rule}\n\n"
        p += (f"前に作ったもの:\n{artifact}\n\n見つかった点:\n{plist}\n\n"
              "見つかった点だけを直した、全文を書いてください。直した全文だけを返してください。")
        return llm_call(model_name, p)
    return fix


# ── 自己テスト（モデルを呼ばない） ──────────────────────────

def selftest() -> int:
    ok_all = True

    def expect(label, cond):
        nonlocal ok_all
        print(("OK  " if cond else "NG  ") + label)
        ok_all = ok_all and cond

    # 1) 2回目で通る
    r = run_loop("t1", make=lambda t: "draft",
                 check=lambda a, t: {"ok": a == "fixed", "problems": [] if a == "fixed" else ["未修正"]},
                 fix=lambda a, p, t: "fixed", name="selftest_pass", save=False)
    expect("2回目で通る → passed / 確認2回", r["status"] == "passed" and r["rounds_used"] == 2)

    # 2) 通らない → gave_up（上限で止まる）
    r = run_loop("t2", make=lambda t: "x", check=lambda a, t: {"ok": False, "problems": ["常に不合格"]},
                 fix=lambda a, p, t: a + "x", max_rounds=3, name="selftest_giveup", save=False)
    expect("通らない → gave_up / 確認3回で止まる", r["status"] == "gave_up" and r["rounds_used"] == 3)

    # 3) 回数の上限は5
    r = run_loop("t3", make=lambda t: "x", check=lambda a, t: {"ok": False, "problems": ["NG"]},
                 fix=lambda a, p, t: a + "x", max_rounds=99, name="selftest_cap", save=False)
    expect("max_rounds=99 でも5回で止まる", r["rounds_used"] == 5 and r["rounds_cap"] == 5)

    # 4) 作る段で例外 → failed
    def boom(t): raise RuntimeError("壊れた")
    r = run_loop("t4", make=boom, check=lambda a, t: {"ok": True}, fix=lambda a, p, t: a,
                 name="selftest_make_err", save=False)
    expect("作る段の例外 → failed（止まらず記録）", r["status"] == "failed")

    # 5) 確認の段で例外 → 問題として記録して続く
    calls = {"n": 0}
    def flaky_check(a, t):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("一時的な失敗")
        return {"ok": True, "problems": []}
    r = run_loop("t5", make=lambda t: "x", check=flaky_check, fix=lambda a, p, t: "y",
                 name="selftest_check_err", save=False)
    expect("確認の例外 → 問題として扱い、直して再確認で通る", r["status"] == "passed" and r["rounds_used"] == 2)

    # 6) 直す段で空 → 止まって gave_up
    r = run_loop("t6", make=lambda t: "x", check=lambda a, t: {"ok": False, "problems": ["NG"]},
                 fix=lambda a, p, t: "", name="selftest_fix_empty", save=False)
    expect("直した結果が空 → 止まる（できたふりをしない）", r["status"] == "gave_up" and "直す段" in r["reason"])

    # 7) check の形が違う → 通っていない扱い
    r = run_loop("t7", make=lambda t: "x", check=lambda a, t: "ok", fix=lambda a, p, t: "y",
                 max_rounds=1, name="selftest_badshape", save=False)
    expect("確認の返り値が想定外 → 通ったことにしない", r["status"] == "gave_up")

    # 8) 保存先が loop_logs の中だけ
    r = run_loop("t8", make=lambda t: "x", check=lambda a, t: {"ok": True}, fix=lambda a, p, t: a,
                 name="selftest_save/../../evil", save=True)
    p = Path(r.get("saved_to", ""))
    expect("名前に ../ があっても保存先は loop_logs/results の中",
           p.exists() and RESULT_DIR.resolve() in p.resolve().parents)
    try:
        p.unlink()
    except Exception:
        pass

    print("\n自己テスト:", "すべて通った" if ok_all else "通らないものがある")
    return 0 if ok_all else 1


# ── 入口 ────────────────────────────────────────────────

def main(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="作る→自分で確認→自分で直す のループ")
    ap.add_argument("task", nargs="?", help="お題")
    ap.add_argument("--model", help="models.json の models のキー（既定は default_model）")
    ap.add_argument("--rounds", type=int, default=DEFAULT_ROUNDS)
    ap.add_argument("--rule", default="", help="守る条件（任意）")
    ap.add_argument("--json", action="store_true", help="結果をJSONだけで出す")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    if a.selftest:
        return selftest()
    if not a.task:
        ap.print_help()
        return 2
    model = resolve_model(a.model)
    if a.dry_run:
        print(f"お題: {a.task}\nモデル: {a.model or '(default)'} → {model}\n"
              f"回数: 最大{max(1, min(a.rounds, MAX_ROUNDS_CAP))}回 / 全体{TOTAL_TIMEOUT}秒\n"
              f"保存先: {RESULT_DIR}\n（モデルは呼んでいません）")
        return 0
    res = run_loop(a.task, make=llm_make(model, a.rule), check=llm_check(model, a.rule),
                   fix=llm_fix(model, a.rule), max_rounds=a.rounds, name="cli")
    if a.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(f"\n状態: {res['status']}（確認{res['rounds_used']}回 / {res['seconds']}秒）")
        if res["reason"]:
            print(f"理由: {res['reason']}")
        print(f"保存: {res.get('saved_to', '')}\n\n--- 成果物 ---\n{res['artifact']}")
    return 0 if res["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
