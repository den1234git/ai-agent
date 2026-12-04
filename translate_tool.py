# -*- coding: utf-8 -*-
"""
translate_tool.py — 翻訳の道具（2026-11-30）

形（acroforge の PDF 道具と同じ型）:
  JSON を1つ受け取り、JSON を1つ返す。画面なし・1回呼び出し。
  入力:  {"text": "...", "src": "ja", "tgt": "en", "engine": "qwen3", "out": "名前(任意)"}
  出力:  {"ok": true, "result": {"translation": "...", "engine": "...", "src": "ja", "tgt": "en",
                                 "chars_in": 12, "chars_out": 20, "seconds": 1.2, "saved_to": "..."}}
         {"ok": false, "error": "..."}

決まり（仕様）:
  - 言語は ja / en の2つだけ（ja→en, en→ja）
  - 入力の上限 MAX_CHARS 文字（超えたら翻訳せずにエラーを返す。勝手に切らない）
  - モデル1回の呼び出しは CALL_TIMEOUT 秒まで
  - 保存は "out" を渡したときだけ。保存先は translate_out/ の中だけ（名前は安全な文字に置き換える）
  - 記録は tool_layer 経由で tool_log.jsonl に残る（本文は残さず、文字数・道具名・成否だけ）
  - engine は ENGINES に登録したものだけ使える
      qwen3 など models.json のキー : 今ある Ollama のモデルに翻訳させる（追加の導入なし）
      cat   : 既定。CAT-Translate 1.4B（MIT）。Ollama の名前は CAT_MODEL。
              元ファイルと Modelfile は translate_models/cat-translate-1.4b/
              --loop-mode では、作る＝cat（約2秒）、直す＝qwen3（FIX_ENGINE、cat は同じ訳を繰り返すため）
      opus  : opus-mt（Apache-2.0, CTranslate2, CPU）。OPUS_DIR に変換済みモデルを置いたあと使う

機械の確認（run_loop の check に使う）: mechanical_checks()
  空でない / 訳先の言語の文字になっている / 原文の数字が残っている / 長さが極端でない

使い方（PowerShell、F:\\ai_agent\\server で）:
  python translate_tool.py --selftest
  python translate_tool.py --json "{\"text\": \"こんにちは\", \"src\": \"ja\", \"tgt\": \"en\"}"
  python translate_tool.py --loop "{\"text\": \"こんにちは\", \"src\": \"ja\", \"tgt\": \"en\"}"   作る→確認→直す で回す
  python translate_tool.py --in req.json [--loop-mode]     PowerShell からはファイルで渡すのが確実
  （PowerShell 5.1 は外部コマンドに渡す引数から " を落とすため、--json の直書きは \" でエスケープが要る）
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
OUT_DIR = BASE / "translate_out"
OPUS_DIR = BASE / "translate_models"      # opus-mt-ja-en / opus-mt-en-ja の CTranslate2 版を置く場所
MAX_CHARS = 4000
CALL_TIMEOUT = 180
DEFAULT_ENGINE = "cat"                    # CAT-Translate 1.4B Q8_0（2026-11-30 導入、MIT）
CAT_MODEL = "cat-translate"               # CAT-Translate を Ollama に入れたときの名前
LANGS = {"ja": "Japanese", "en": "English"}

KANA = re.compile(r"[ぁ-んァ-ヶ]")
CJK = re.compile(r"[ぁ-んァ-ヶ一-龥]")
LATIN = re.compile(r"[A-Za-z]")
NUM_WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
             "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
             "nineteen", "twenty"]
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
          "october", "november", "december"]
WEEKDAYS = [("monday", "月"), ("tuesday", "火"), ("wednesday", "水"), ("thursday", "木"),
            ("friday", "金"), ("saturday", "土"), ("sunday", "日")]
FIX_ENGINE = "qwen3"   # cat は同じ入力に同じ訳を返すので、直す段はこちらに任せる


# ── エンジン ─────────────────────────────────────────────

def _engine_llm(key: str):
    def run(text: str, src: str, tgt: str, hint: list[str] | None = None) -> str:
        from loop_tool import llm_call, resolve_model
        p = (f"Translate the following {LANGS[src]} text into {LANGS[tgt]}.\n"
             "Output only the translation. Keep all numbers, names and line breaks.\n")
        if hint:
            p += "Fix these points from the previous attempt:\n" + "\n".join(f"- {h}" for h in hint) + "\n"
        p += f"\n{text}"
        name = resolve_model(key)
        if name.startswith("qwen3"):
            p = "/no_think\n" + p      # 翻訳に長い思考は要らない（1回 2分 → 短く）
        return llm_call(name, p, timeout=CALL_TIMEOUT)
    return run


def _engine_cat(text: str, src: str, tgt: str, hint: list[str] | None = None) -> str:
    # CAT-Translate のカードにある形。hint は使わない（翻訳専用モデルなので指示を足さない）
    from loop_tool import llm_call
    return llm_call(CAT_MODEL, f"Translate the following {LANGS[src]} text into {LANGS[tgt]}.\n\n{text}",
                    timeout=CALL_TIMEOUT)


_opus_cache: dict = {}


def _engine_opus(text: str, src: str, tgt: str, hint: list[str] | None = None) -> str:
    import ctranslate2
    import sentencepiece as spm
    d = OPUS_DIR / f"opus-mt-{src}-{tgt}"
    if not d.exists():
        raise FileNotFoundError(f"opus のモデルがありません: {d}")
    if d not in _opus_cache:
        _opus_cache[d] = (ctranslate2.Translator(str(d), device="cpu"),
                          spm.SentencePieceProcessor(model_file=str(d / "source.spm")),
                          spm.SentencePieceProcessor(model_file=str(d / "target.spm")))
    tr, sp_in, sp_out = _opus_cache[d]
    lines = text.split("\n")
    toks = [sp_in.encode(x, out_type=str) for x in lines if x.strip()]
    res = iter(tr.translate_batch(toks)) if toks else iter([])
    out = []
    for x in lines:
        out.append(sp_out.decode(next(res).hypotheses[0]) if x.strip() else "")
    return "\n".join(out)


def _engines() -> dict:
    eng = {"cat": _engine_cat, "opus": _engine_opus}
    try:
        keys = json.loads((BASE / "models.json").read_text(encoding="utf-8")).get("models", {})
    except Exception:
        keys = {}
    for k in keys:
        eng.setdefault(k, _engine_llm(k))
    return eng


# ── 本体（1回呼び出し） ───────────────────────────────────

def _check_args(args) -> tuple[str, str, str, str]:
    if not isinstance(args, dict):
        raise ValueError("入力は JSON のオブジェクトにしてください")
    text = args.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text が空です")
    if len(text) > MAX_CHARS:
        raise ValueError(f"text が長すぎます（{len(text)}文字。上限 {MAX_CHARS} 文字）。分けて渡してください")
    src, tgt = args.get("src", "ja"), args.get("tgt", "en")
    if src not in LANGS or tgt not in LANGS or src == tgt:
        raise ValueError("src/tgt は ja と en の組み合わせだけです")
    engine = str(args.get("engine") or DEFAULT_ENGINE)
    if engine not in _engines():
        raise ValueError(f"使えない engine です: {engine}")
    return text, src, tgt, engine


def _save(name: str, data: dict) -> str:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-z_\-ぁ-んァ-ン一-龥]", "_", str(name))[:40] or "translate"
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    p = OUT_DIR / f"{ts}_{safe}.json"
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(p)


def translate(args: dict, hint: list[str] | None = None) -> dict:
    """tool_layer に登録する本体。例外は呼ぶ側（call_tool）が ok:false にする。"""
    text, src, tgt, engine = _check_args(args)
    t0 = time.time()
    out = (_engines()[engine](text, src, tgt, hint) or "").strip()
    if not out:
        raise RuntimeError("翻訳の結果が空でした")
    r = {"translation": out, "engine": engine, "src": src, "tgt": tgt,
         "chars_in": len(text), "chars_out": len(out), "seconds": round(time.time() - t0, 2)}
    if args.get("out"):
        r["saved_to"] = _save(args["out"], {"source": text, **r})
    return r


# ── 機械の確認 ─────────────────────────────────────────────

def mechanical_problems(source: str, translation: str, tgt: str) -> list[str]:
    p: list[str] = []
    t = (translation or "").strip()
    if not t:
        return ["訳が空です"]
    if tgt == "en":
        if KANA.search(t):
            p.append("英訳にひらがな・カタカナが残っています")
        if len(LATIN.findall(t)) < max(1, len(t) * 0.3):
            p.append("英訳なのに英字が少なすぎます")
    else:
        if not CJK.search(t):
            p.append("和訳に日本語の文字がありません")
    src_n = source.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    t_low = t.lower().replace(",", "")
    for n in set(re.findall(r"\d+(?:[.,]\d+)?", src_n)):
        plain = n.replace(",", "")
        if re.search(rf"(?<!\d){re.escape(plain)}(?!\d)", t_low):
            continue
        ok_word = False
        if tgt == "en" and plain.isdigit():
            v = int(plain)
            if v < len(NUM_WORDS) and re.search(rf"\b{NUM_WORDS[v]}\b", t_low):
                ok_word = True          # 3台 → three
            if 1 <= v <= 12 and re.search(rf"{plain}\s*月", src_n) and MONTHS[v - 1] in t_low:
                ok_word = True          # 11月 → November
        if not ok_word:
            p.append(f"原文の数字「{n}」が訳にありません")
    # 曜日（CAT は Friday を「フリデイ」と音で写すことがある）
    for en_w, ja_w in WEEKDAYS:
        if tgt == "ja" and re.search(rf"\b{en_w}", source.lower()) and ja_w not in t:
            p.append(f"原文の「{en_w.capitalize()}」が「{ja_w}曜」になっていません")
        if tgt == "en" and re.search(rf"{ja_w}曜", source) and en_w not in t_low:
            p.append(f"原文の「{ja_w}曜」が「{en_w.capitalize()}」になっていません")
    ratio = len(t) / max(1, len(source))
    lo, hi = (0.8, 6.0) if tgt == "en" else (0.15, 1.5)
    if not lo <= ratio <= hi:
        p.append(f"長さが原文と比べて不自然です（{len(source)}文字 → {len(t)}文字）")
    return p


# ── run_loop に載せる ──────────────────────────────────────

def run_translate_loop(args: dict, max_rounds: int = 3) -> dict:
    """作る＝翻訳 / 確認＝機械の確認 / 直す＝見つかった点を伝えて訳し直す。"""
    from loop_tool import run_loop
    text, src, tgt, engine = _check_args(args)
    plain = {k: v for k, v in args.items() if k != "out"}

    def make(_task):
        return translate(plain)["translation"]

    def check(artifact, _task):
        probs = mechanical_problems(text, artifact, tgt)
        return {"ok": not probs, "problems": probs, "notes": "機械の確認"}

    fix_engine = str(args.get("fix_engine") or (FIX_ENGINE if engine == "cat" else engine))
    if fix_engine not in _engines():
        raise ValueError(f"使えない fix_engine です: {fix_engine}")
    fix_args = {**plain, "engine": fix_engine}

    def fix(artifact, problems, _task):
        hint = [f"Previous translation: {artifact}"] + list(problems)
        return translate(fix_args, hint=hint)["translation"]

    res = run_loop(f"[{engine} {src}->{tgt}] {text[:200]}", make=make, check=check, fix=fix,
                   max_rounds=max_rounds, name=f"translate_{engine}")
    res["engine"], res["fix_engine"] = engine, fix_engine
    if args.get("out") and res["status"] == "passed":
        res["translation_saved_to"] = _save(args["out"], {"source": text, "translation": res["artifact"],
                                                          "engine": engine, "src": src, "tgt": tgt})
    return res


# ── 自己テスト（モデルを呼ばない） ──────────────────────────

def selftest() -> int:
    ok_all = True

    def expect(label, cond):
        nonlocal ok_all
        print(("OK  " if cond else "NG  ") + label)
        ok_all = ok_all and cond

    def raises(args):
        try:
            _check_args(args)
            return False
        except ValueError:
            return True

    expect("空の text は弾く", raises({"text": "  "}))
    expect("上限を超える text は弾く（切らない）", raises({"text": "あ" * (MAX_CHARS + 1)}))
    expect("ja/en 以外は弾く", raises({"text": "x", "src": "fr", "tgt": "en"}))
    expect("同じ言語どうしは弾く", raises({"text": "x", "src": "en", "tgt": "en"}))
    expect("登録外の engine は弾く", raises({"text": "x", "engine": "rm -rf"}))
    expect("登録済み engine は通る", not raises({"text": "x", "engine": "qwen3"}))

    expect("正しい英訳は問題なし",
           mechanical_problems("消防車が3台来た。", "3 fire engines came.", "en") == [])
    expect("11月→November・3台→three は数字が残っている扱い",
           mechanical_problems("本日11月30日、消防車が3台出動しました。",
                               "Today, November 30th, three fire trucks were dispatched.", "en") == [])
    expect("13 の中の 3 は 3 と数えない",
           any("「3」" in x for x in mechanical_problems("3台と13台", "13 and some", "en")))
    expect("Friday が金曜になっていなければ見つける",
           any("金曜" in x for x in mechanical_problems("Submit by Friday.", "フリデイまでに提出", "ja")))
    expect("Friday → 金曜日 は問題なし",
           mechanical_problems("Submit by Friday.", "金曜日までに提出してください。", "ja") == [])
    expect("数字が落ちたら見つける",
           any("数字" in x for x in mechanical_problems("2026年11月30日", "Today", "en")))
    expect("英訳にかなが残ったら見つける",
           any("ひらがな" in x for x in mechanical_problems("こんにちは世界", "Hello せかい", "en")))
    expect("和訳に日本語が無ければ見つける",
           any("日本語" in x for x in mechanical_problems("Hello world", "Hello world", "ja")))
    expect("空の訳を見つける", mechanical_problems("abc", "  ", "ja") == ["訳が空です"])

    p = Path(_save("../../evil", {"x": 1}))
    expect("保存先は translate_out の中だけ", OUT_DIR.resolve() in p.resolve().parents)
    p.unlink(missing_ok=True)

    # 偽エンジンで run_loop まで通す（1回目はかなが残る → 直して通る）
    calls = {"n": 0}

    def fake(text, src, tgt, hint=None):
        calls["n"] += 1
        return "Hello せかい" if calls["n"] == 1 else "Hello world"
    orig = _engines
    globals()["_engines"] = lambda: {"fake": fake, FIX_ENGINE: fake}
    try:
        r = run_translate_loop({"text": "こんにちは世界", "engine": "fake"})
        expect("run_loop: 1回目の不備を直して passed", r["status"] == "passed" and r["artifact"] == "Hello world")
        Path(r.get("saved_to", "")).unlink(missing_ok=True)
    finally:
        globals()["_engines"] = orig

    print("\n自己テスト:", "すべて通った" if ok_all else "通らないものがある")
    return 0 if ok_all else 1


def main(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="翻訳の道具（JSON入出力）")
    ap.add_argument("--json", help="入力JSON（1回だけ翻訳）")
    ap.add_argument("--loop", help="入力JSON（作る→確認→直す で回す）")
    ap.add_argument("--in", dest="infile", help="入力JSONのファイル（PowerShell から渡すときはこれが確実）")
    ap.add_argument("--loop-mode", action="store_true", help="--in と一緒に使う: 作る→確認→直す で回す")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    if a.infile:
        raw = Path(a.infile).read_text(encoding="utf-8-sig")
        if a.loop_mode:
            a.loop = raw
    else:
        raw = a.json or a.loop or sys.stdin.read()
    try:
        args = json.loads(raw)
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"入力がJSONではありません: {e}"}, ensure_ascii=False))
        return 2
    if a.loop:
        try:
            res = run_translate_loop(args, a.rounds)
        except Exception as e:
            res = {"status": "failed", "reason": f"{type(e).__name__}: {e}"}
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("status") == "passed" else 1
    from tool_layer import call_tool
    r = call_tool("cli", "translate", args)
    print(json.dumps(r, ensure_ascii=False))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
