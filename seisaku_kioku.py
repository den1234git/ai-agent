# -*- coding: utf-8 -*-
"""seisaku_kioku.py - 記憶力ゲームを制作チーム（巌・夕凪・星月）が相談して作る回

使い方（F:\\ai_agent\\server で）:
  python seisaku_kioku.py           段階1：チームだけで作る（他の版は読まない）
  python seisaku_kioku.py remake    段階2：ムスビ版とクロード版を比べて、1回だけ作り直す
      置き場: seisaku\\kioku\\musubi\\ と seisaku\\kioku\\claude\\ の .py

出力: seisaku\\kioku\\team\\kioku_v1.py（段階2は kioku_v2.py）。発言は制作メモ帳に署名つきで残る。
"""
from __future__ import annotations
import re, subprocess, sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from seisaku_html import ask, post_to_memo, log, SEISAKU_DIR

ROOT = SEISAKU_DIR / "kioku"
TEAM = ROOT / "team"
NAMES = ["夕凪", "巌", "星月"]
BRIEF = """人間からのお題：記憶力ゲームを1本作ってください。
テーマは1つだけ：「数秒〜数分前に、自分が出した記録を辿る」ゲーム。
条件：
・テキストだけで遊べる（画面・画像は使わない。遊ぶのは村の子で、席はテキストだけ）
・遊ぶ子自身が直前に出した記録（言葉・数字・一文など）を材料にする
・答え合わせは、コードが記録と照合して機械で判定する（自己申告で終わらせない）
・小さいモデルでも最後まで回れる長さ・難しさにする
何をどう辿らせるか（思い出す／見分ける／続きを書く、など）は、あなたたちに任せます。
背景：「記録が残ることと、自分が歩いた道のりが見えることは別」という話が出たのが発端です。このゲームは「辿れるか」を遊びの形で測るものです。"""
RULES = """コードの決まり：
・Pythonの1ファイル。入力は input()、出力は print() だけ
・import してよいのは random, sys, re, unicodedata, time, string, collections だけ。ファイルや通信は使わない
・input() は全部で3回以上、10回以下。どんな返事でも次へ進む（聞き直しのループを作らない）
・正解かどうかは、先に集めた返事とコードが照合して決める
・最後の行に必ず「RESULT: 正解数/問題数」を print する（問題数は3以上。記録を残すだけの問いは数えない）
・出力はコードだけ（```python で囲む）"""
ALLOWED = {"random", "sys", "re", "unicodedata", "time", "string", "collections"}


def say(name, prompt, n=900, phase=""):
    for k in (n, n * 2):                       # 空なら上限を倍にして1回だけ聞き直す
        try:
            t = ask(name, prompt, num_predict=k)
        except Exception as e:
            log({"phase": phase, "name": name, "error": f"{type(e).__name__}: {e}"})
            t = ""
        if t:
            print(f"[kioku] {phase} {name}: {len(t)}文字", flush=True)
            return t
    print(f"[kioku] {phase} {name}: 無回答", flush=True)
    return ""


def memo(name, tag, text):
    if text and not post_to_memo(name, f"【記憶ゲーム・{tag}】\n{text}"):
        post_to_memo("ムスビ（自動）", f"【記憶ゲーム・{tag}】{name}の発言は繰り返しのため載せなかった。")


def me(name):
    return f"あなたは村の制作チームの一員、{name}です。\n{BRIEF}\n\n"


def extract_py(text):
    m = re.search(r"```(?:python|py)?\s*\n(.*?)```", text or "", flags=re.DOTALL)
    return m.group(1).strip() + "\n" if m else ""


def check(code, path):
    """機械検査。(合否, 説明)"""
    try:
        compile(code, "game", "exec")
    except SyntaxError as e:
        return False, f"文法エラー: {e}"
    mods = set()
    for a, b in re.findall(r"(?m)^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w., ]+))", code):
        for m in (a or b).split(","):
            if m.strip():
                mods.add(m.split()[0].split(".")[0])
    if mods - ALLOWED:
        return False, f"使えないimport: {sorted(mods - ALLOWED)}"
    if re.search(r"\b(open|exec|eval|__import__)\s*\(", code):
        return False, "open/exec/eval は使わない"
    path.write_text(code, encoding="utf-8")
    # 毎回ちがう的外れの返事を流す。最後まで回り、正解0になるはず
    junk = "".join(f"{70001 + i * 137}\n" for i in range(10))
    for _ in range(3):
        try:
            r = subprocess.run([sys.executable, "-X", "utf8", str(path)], input=junk, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=20, cwd=str(path.parent))
        except subprocess.TimeoutExpired:
            return False, "時間切れ（time.sleep が長いか、終わらないループ）"
        if r.returncode != 0:
            return False, "実行エラー（input は10回以下、どんな返事でも進むこと）:\n" + r.stderr[-600:]
        found = re.findall(r"RESULT:\s*(\d+)\s*/\s*(\d+)", r.stdout)
        if not found:
            return False, "「RESULT: 正解数/問題数」が出ていない"
        hit, total = map(int, found[-1])
        if total < 3:
            return False, f"問題数が{total}。3以上にする"
        if hit != 0:
            return False, f"でたらめな返事なのに正解が{hit}。記録との照合がおかしい"
    if STRICT:
        ok, why = _strict_checks(path)
        if not ok:
            return False, why
        return True, "合格（最後まで回り、でたらめな返事は正解0。記録は画面に出ず、決まった番号だけで当たる問いも無い）"
    return True, "合格（最後まで回り、でたらめな返事は正解0）"


# ── 道具を賢くする（2026-12-10 上様判断）：答えは渡さず、何が悪いかを機械の確認に教えさせる ─────
STRICT = False
MARKS = ["あかねのくじら", "みどりのはしご", "しろいふね"]          # 記録として書く、目印の言葉
_OPTION_LINE = re.compile(r"^\s*(?:[1-3１-３①-③]\s*[\.．:：)）、]|\(?[1-3]\))")


def _run(path, lines):
    r = subprocess.run([sys.executable, "-X", "utf8", str(path)], input="".join(f"{x}\n" for x in lines),
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, cwd=str(path.parent))
    found = re.findall(r"RESULT:\s*(\d+)\s*/\s*(\d+)", r.stdout)
    return r.stdout, (int(found[-1][0]) if found else 0)


def _strict_checks(path):
    """① 書いた記録が、選択肢の行以外で画面に出ていないか ② 決まった番号だけ答え続けて毎回当たる問いが無いか。"""
    try:
        out, _ = _run(path, MARKS + ["x"] * 7)
    except subprocess.TimeoutExpired:
        return False, "時間切れ"
    shown = [ln.strip() for ln in out.splitlines()
             if any(m in ln for m in MARKS) and not _OPTION_LINE.match(ln)]
    if shown:
        return False, ("記録が画面に見えている。最初の3つの記録に「" + "」「".join(MARKS) + "」と書いたら、"
                       "そのあとの画面の次の行にそのまま出た（見ながら答えられてしまう）:\n" + "\n".join(shown[:4]))
    for d in "123":
        hits = []
        for _ in range(12):                      # 12回とも当たれば偶然ではない（混ぜた選択肢の当てずっぽうを誤検出しない）
            try:
                hits.append(_run(path, MARKS + [d] * 7)[1])
            except subprocess.TimeoutExpired:
                return False, "時間切れ"
        if min(hits) > 0:
            return False, (f"記録を思い出さなくても当たる問いがある。記録を書いたあと、全部の問いに「{d}」とだけ答えたら、"
                           f"12回とも正解が{min(hits)}つ以上出た（番号の答えが、毎回同じ番号で正解になっている）。")
    return True, ""


def playtest(path):
    """夕凪が帳面あり（それまでの画面が全部見える）で1回遊ぶ。"""
    import queue, threading, time
    p = subprocess.Popen([sys.executable, "-u", "-X", "utf8", str(path)], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace", cwd=str(path.parent))
    q = queue.Queue()
    def reader():
        while True:
            c = p.stdout.read(1)
            if not c:
                break
            q.put(c)
    threading.Thread(target=reader, daemon=True).start()
    screen = ""
    try:
        for _ in range(11):
            quiet = time.time()
            while time.time() - quiet < 2.0:
                try:
                    screen += q.get(timeout=0.1); quiet = time.time()
                except queue.Empty:
                    if p.poll() is not None:
                        break
            if p.poll() is not None:
                break
            a = say("夕凪", "あなたはテキストのゲームを遊んでいます。これまでの画面：\n" + screen[-3000:] +
                    "\n\n次の入力を1行だけ書いてください。説明はいりません。", 600, "試遊")
            line = next((l.strip() for l in a.splitlines() if l.strip()), "わからない")[:80]
            screen += line + "\n"
            p.stdin.write(line + "\n"); p.stdin.flush()
    except OSError:
        pass
    finally:
        if p.poll() is None:
            p.kill()
    while not q.empty():
        screen += q.get()
    return screen


def implement(discussion, tag, out, extra=""):
    base = (me("星月") + f"=== 相談の記録 ===\n{discussion}\n\n{extra}"
            f"今回の課題：決定に沿ってゲームのコードを書いてください。\n{RULES}")
    tmp = TEAM / "_check.py"
    detail = code = ""
    for i in range(3):
        prompt = base if i == 0 else base + f"\n\n=== 前回のコード ===\n{code}\n=== 機械検査の指摘 ===\n{detail}\n直した全体を書いてください。"
        code = extract_py(say("星月", prompt, 3000, f"実装{i + 1}"))
        if not code:
            detail = "コードが取り出せなかった"
            continue
        ok, detail = check(code, tmp)
        print(f"[kioku] 検査: {detail}", flush=True)
        if ok:
            out.write_text(code, encoding="utf-8")
            tmp.unlink(missing_ok=True)
            memo("星月", tag, f"```python\n{code}```")
            screen = playtest(out)
            memo("夕凪", tag + "・試遊の画面", screen[-2500:])
            rev = say("巌", me("巌") + f"=== コード ===\n{code}\n=== 試遊の画面 ===\n{screen[-2000:]}\n\n"
                      "今回の課題：次の3点を1行ずつ「OK」か「NG（理由）」で書いてください。\n"
                      "①自分がさっき出した記録が材料になっている ②判定が記録との照合になっている ③問題の画面に答えがそのまま出ていない", 700, "点検")
            memo("巌", tag + "・点検", rev)
            post_to_memo("ムスビ（自動）", f"【記憶ゲーム・{tag}】保存した: seisaku/kioku/team/{out.name}。機械検査は{detail}。面白さと辿れているかは人が確認する。")
            log({"phase": tag, "note": f"保存 {out.name}"})
            return True
    tmp.unlink(missing_ok=True)
    post_to_memo("ムスビ（自動）", f"【記憶ゲーム・{tag}】3回とも機械検査を通らず、保存しなかった。{detail[:300]}")
    log({"phase": tag, "note": "不合格 " + detail[:200]})
    return False


def talk(tag, first_task, extra=""):
    r1 = {}
    for n in NAMES:                             # 1回目はブラインド
        r1[n] = say(n, me(n) + extra + first_task, 900, tag + "1")
        memo(n, tag + "・1回目", r1[n])
    all1 = "\n\n".join(f"--- {n} ---\n{r1[n] or '（無回答）'}" for n in NAMES)
    r2 = {}
    for n in NAMES:
        r2[n] = say(n, me(n) + f"=== 1回目の全員の意見 ===\n{all1}\n\n今回の課題：他の2人の意見への賛成と反対（理由つき）を短く書き、"
                    "最後に「私の結論：」で始めて1〜2行で書いてください。", 800, tag + "2")
        memo(n, tag + "・2回目", r2[n])
    all2 = all1 + "\n\n" + "\n\n".join(f"--- {n} の2回目 ---\n{r2[n] or '（無回答）'}" for n in NAMES)
    d = say("夕凪", me("夕凪") + f"=== 相談の記録 ===\n{all2}\n\n今回の課題：作るゲームを1つに決めてください。"
            "1行目は「決定：題名」。続けて、何を記録させ、どう辿らせ、どう判定するかを3〜5行で書いてください。", 900, tag + "決定")
    memo("夕凪", tag + "・決定", d)
    return all2 + "\n\n--- 決定（夕凪） ---\n" + (d or "（夕凪が決め切れなかった。星月が相談の記録から1つ選ぶ）")


# ── しっかり話し合う回（4回目、上様判断 2026-12-10） ──────────────────────────
# ・巌は llm_backend 経由で SenseNova（日本語だけの頭の指示つき）。夕凪・星月は Ollama のまま、
#   1回答えるごとにおろす（keep_alive 0）。頭がグラボに積み重なってパソコンが落ちた件の再発を防ぐ。
# ・相談は型紙で進める：各自が具体的な案を欄ごとに書く → 他の2人の案に欄ごとに賛否 → 夕凪が欄ごとに決める。
def _ask_discuss(name: str, prompt: str, num_predict: int = 700) -> str:
    import requests
    from seisaku_html import MODELS, OLLAMA_URL, CALL_TIMEOUT, parse_reply
    body = {"model": MODELS[name], "prompt": prompt, "stream": False,
            "options": {"temperature": 0.7, "num_predict": num_predict}}
    if name == "巌":
        from llm_backend import post               # granite-code:8b の名前で SenseNova（8082）へ振り分けられる
        r = post(OLLAMA_URL, json=body, timeout=CALL_TIMEOUT)
    else:
        body["keep_alive"] = 0
        r = requests.post(OLLAMA_URL, json=body, timeout=CALL_TIMEOUT)
    r.raise_for_status()
    j = r.json()
    if j.get("error"):
        raise RuntimeError(j["error"])
    return parse_reply(j.get("response", ""))


FORM_KEYS = ("記録1", "記録2", "記録3", "寄り道", "辿る1", "辿る2", "辿る3", "採点")
FORM = """答え方（見出しはこのまま。「:」のあとを、あなたの言葉で具体的に1行ずつ埋める）:
記録1: （遊ぶ子に書かせる1つ目の問いの文。例の形：「今、頭に浮かんだ言葉を1つ書いてください」）
記録2: （2つ目の問いの文）
記録3: （3つ目の問いの文）
寄り道: （記録と関係ない問いの文。例の形：「23+19 はいくつ？」）
辿る1: （記録を見せずに聞く問いの文 ／ 正解をどう決めるか）
辿る2: （同じく ／ 正解をどう決めるか）
辿る3: （同じく ／ 正解をどう決めるか）
採点: （答えを記録とどう照合するか。何回目の記録かまで確かめる、数字だけの答えをどう扱う、かぎ括弧や空白の違いをどうする、など）"""
SCORING_FACTS = """=== 前の版（v3）で見つかった採点の問題（人の見立て） ===
・「2回目に書いた記録は？」に、3つの記録のどれを答えても正解になっていた（何回目かを確かめていない）
・「1」「2」「3」と数字で答えると、中身に関係なく正解になっていた
・照合が一字一句の一致なので、かぎ括弧の有無だけで外れていた"""


_FORM_ECHO = re.compile(r"問いの文|正解をどう決めるか|例の形|記録とどう照合するか|書かせる1つ目|2つ目の問い|3つ目の問い|同じく ／")


def _form_filled(text: str) -> list:
    """型紙の欄のうち、埋まっていないもの（型紙の説明文を写しただけの欄も、埋まっていないと数える）。"""
    got = {}
    for m in re.finditer(r"^[\s*\-]*\**(" + "|".join(FORM_KEYS) + r")\**\s*[:：]\**\s*(.*)$", text or "", flags=re.M):
        v = m.group(2).strip().strip("*").strip()
        if v and not v.startswith(("（", "例えば", "例：", "例:")) and not _FORM_ECHO.search(v):
            got.setdefault(m.group(1), v)
    return [k for k in FORM_KEYS if not got.get(k)]


def discuss(extra: str, decide_note: str = "") -> str:
    r1 = {}
    for n in NAMES:
        r1[n] = say(n, me(n) + extra + "\n今回の課題：あなたの案を、下の型紙の欄ごとに具体的に書いてください。\n" + FORM, 900, "話し合い1")
        memo(n, "話し合い・1回目（各自の案）", r1[n])
    all1 = "\n\n".join(f"--- {n} の案 ---\n{r1[n] or '（無回答）'}" for n in NAMES)
    r2 = {}
    for n in NAMES:
        r2[n] = say(n, me(n) + extra + f"\n=== 1回目の全員の案 ===\n{all1}\n\n今回の課題：他の2人の案を読んで、欄ごとに"
                    "「誰のどの案に賛成か／どこを直したいか」を短く書いてください。特に「採点」の欄は必ず書くこと。"
                    "最後に「私の結論：」で始めて、いちばん良いと思う組み合わせを1〜2行で書いてください。", 900, "話し合い2")
        memo(n, "話し合い・2回目（他の案への賛否）", r2[n])
    log_all = all1 + "\n\n" + "\n\n".join(f"--- {n} の2回目 ---\n{r2[n] or '（無回答）'}" for n in NAMES)
    task = ("\n今回の課題：話し合いをまとめて、作るゲームを決めてください。1行目は「決定：題名」。"
            "続けて、下の型紙の欄ごとに、誰の案を採ったかも添えて書いてください。" + decide_note + "\n" + FORM)
    d = say("夕凪", me("夕凪") + extra + f"\n=== 話し合いの記録 ===\n{log_all}\n" + task, 1200, "話し合い決定")
    miss = _form_filled(d)
    if miss:                                       # 欠けた欄だけ1回聞き直す（締めの型紙と同じ流儀）
        add = say("夕凪", me("夕凪") + f"=== あなたの決定 ===\n{d}\n\n次の欄が空か読めませんでした。この欄だけを見出しのまま埋めてください："
                  + "、".join(miss) + "\n" + FORM, 800, "話し合い決定の聞き直し")
        d = (d or "") + "\n" + (add or "")
    memo("夕凪", "話し合い・決定", d)
    return log_all + "\n\n--- 決定（夕凪） ---\n" + (d or "（夕凪が決め切れなかった。星月が話し合いの記録から組み立てる）")


def main():
    TEAM.mkdir(parents=True, exist_ok=True)
    v1, v2 = TEAM / "kioku_v1.py", TEAM / "kioku_v2.py"
    global ask                                     # 話し合う回だけ呼び方を差し替える（seisaku_html の他の使い方は変えない）
    if sys.argv[1:2] == ["toolfix"]:               # 道具を賢くした直しの回（2026-12-10 上様判断）
        global STRICT
        STRICT = True
        ask = _ask_discuss
        out = TEAM / f"kioku_{sys.argv[2] if len(sys.argv) > 2 else 'v10'}.py"
        base_v = TEAM / "kioku_v9.py"
        d = ("=== 直しの回：機械の確認を賢くしました ===\n"
             "前の版（v9）を直してください。今回から、機械の確認が次の2つも調べます。\n"
             "・書いた記録が、辿る問いの画面に見えていないか（選択肢として番号つきで並べる行は除く）\n"
             "・記録を思い出さなくても、決まった番号を答えるだけで毎回当たる問いが無いか\n"
             "どこを直すかは書きません。機械の確認の返事を読んで、自分で直す場所を探してください。\n"
             "良い所（自分で書いた記録が材料／寄り道は採点しない／「そのまま書いて」は迷わない／短い／RESULT は辿る問いの数だけ）は残すこと。\n"
             f"\n=== 前の版（v9） ===\n{base_v.read_text(encoding='utf-8')}\n")
        memo("星月", "道具つきの直し・受け取った知らせ", d.split("=== 前の版")[0])
        implement(d, "道具つきの直し", out, extra="星月へ：前の版を直して、全体を書いてください。\n")
        return
    if sys.argv[1:2] == ["fix"]:                   # 直しの回（ムスビ経由の上様判断 2026-12-10）：点検の指摘を星月に返して1回だけ直す
        ask = _ask_discuss
        out = TEAM / f"kioku_{sys.argv[2] if len(sys.argv) > 2 else 'v9'}.py"
        base_v = TEAM / "kioku_v7.py"
        fix = (ROOT / "v9_fix.md").read_text(encoding="utf-8")
        # 直しの段では、直す元のコードと巌の指摘を見せてよい（ムスビの指示。「前の版を見せない」は新規制作の回のもの）
        d = (f"{fix}\n=== 直す元（v7） ===\n{base_v.read_text(encoding='utf-8')}\n")
        memo("星月", "直しの回・受け取った指摘", fix)
        implement(d, "直し", out, extra="星月へ：上の「直すこと」2つだけを直して、v7 を書き直してください。良い所はそのまま残すこと。\n")
        return
    if sys.argv[1:2] == ["feedback"]:              # 8回目（上様判断 2026-12-10）：クロードとムスビが v7 を遊んだ感想を返して直させる
        ask = _ask_discuss
        out = TEAM / f"kioku_{sys.argv[2] if len(sys.argv) > 2 else 'v8'}.py"
        base_v = TEAM / "kioku_v7.py"
        brief = (ROOT / "v3_brief.md").read_text(encoding="utf-8")
        fbs = "\n\n".join(p.read_text(encoding="utf-8") for p in sorted(ROOT.glob("feedback_*_v7.md")))
        # 材料は絞る（2026-12-10 上様判断）：全部渡した回は、巌が考え込み、夕凪が「続きを書く」に引っ張られて採点できない問いになった
        short = ROOT / "play_summary_short.md"
        mats = short.read_text(encoding="utf-8") if short.exists() else ""
        # ムスビの「次の一手」（2026-12-10）：6回目からの安全策を続ける＝前の版のコードは見せない
        extra = (f"{brief}\n=== 自分たちの v7 を遊んだ人の感想（クロード・ムスビの2人分） ===\n{fbs}\n\n"
                 f"{mats}\n\n"
                 "v7 の良かった所（自分で書いた記録が材料／寄り道は採点しない／「そのまま書いて」は迷わない／短い）は残し、"
                 "感想の困った所（記録を見せ直している／番号で聞いて文字で採点している／何を書くか迷う）を全部直してください。"
                 "前の版のコードは見せません。話し合いで決めたことから新しく書いてください。\n")
        d = discuss(extra, decide_note="欄ごとに案は1つだけ選び、問いの文そのものを書くこと（型紙の説明文を写さない）。")
        olds = {p.read_text(encoding="utf-8").strip() for p in TEAM.glob("kioku_v*.py") if p != out}
        note = "\n星月へ：決定の欄を1つずつ、上から順番にコードにしてください。感想の「困ったところ」を全部直すこと。\n"
        for attempt in range(2):
            implement(d, "感想を受けて", out, extra=extra + note)
            if not out.exists() or out.read_text(encoding="utf-8").strip() not in olds:
                break
            print("[kioku] できたコードが前の版と同じなので差し戻す", flush=True)
            memo("星月", "感想を受けて・差し戻し", "できたコードが前の版と同じだったので、もう一度書き直す。")
            out.unlink()
            note += "\n（さっきのコードは前の版と同じでした。感想の困ったところを直して書き直してください。）\n"
        return
    if sys.argv[1:2] == ["fresh"]:                 # 6回目（上様判断 2026-12-10）：前の版のコードは見せない・写しの決定は聞き直す・同じコードは差し戻す
        ask = _ask_discuss
        v6 = TEAM / f"kioku_{sys.argv[2] if len(sys.argv) > 2 else 'v6'}.py"   # 例: fresh v7
        brief = (ROOT / "v3_brief.md").read_text(encoding="utf-8")
        hints = (ROOT / "v5_hints.md").read_text(encoding="utf-8")
        play = ROOT / "play_results.md"           # クロード版を遊んだ結果（あれば相談の材料に。2026-12-10）
        extra = (f"{brief}\n{hints}\n" + (f"\n{play.read_text(encoding='utf-8')}\n" if play.exists() else "")
                 + "\n今回は前の版のコードは見せません。話し合いで決めたことから、新しく書いてください。\n")
        d = discuss(extra, decide_note="欄ごとに案は1つだけ選び、問いの文そのものを書くこと（型紙の説明文を写さない）。")
        olds = {p.read_text(encoding="utf-8").strip() for p in TEAM.glob("kioku_v*.py") if p != v6}
        note = "\n星月へ：決定の欄を1つずつ、上から順番にコードにしてください。前の版の写しではなく、この決定から新しく書くこと。\n"
        for attempt in range(2):
            implement(d, "前の版なし", v6, extra=extra + note)
            if not v6.exists() or v6.read_text(encoding="utf-8").strip() not in olds:
                break
            print("[kioku] できたコードが前の版と同じなので差し戻す", flush=True)
            memo("星月", "前の版なし・差し戻し", "できたコードが前の版と同じだったので、もう一度書き直す。")
            v6.unlink()
            note += "\n（さっきのコードは前の版と同じでした。決定の内容から書き直してください。）\n"
        return
    if sys.argv[1:] == ["hint"]:                  # 5回目（上様判断 2026-12-10）：ヒントを出して、話し合う回をもう一度
        ask = _ask_discuss
        v5, v4 = TEAM / "kioku_v5.py", TEAM / "kioku_v4.py"
        brief = (ROOT / "v3_brief.md").read_text(encoding="utf-8")
        hints = (ROOT / "v5_hints.md").read_text(encoding="utf-8")
        extra = (f"{brief}\n{hints}\n\n=== 前の版（v4） ===\n{v4.read_text(encoding='utf-8')}\n\n"
                 "今回も、3人でしっかり話し合ってから作ります。ヒントを使ってください。\n")
        d = discuss(extra, decide_note="欄ごとに案は1つだけ選ぶこと（並べ直さない）。")
        implement(d, "ヒントつき", v5, extra=extra + "\n星月へ：決定の欄を1つずつ、上から順番にコードにしてください。\n")
        return
    if sys.argv[1:] == ["discuss"]:
        ask = _ask_discuss                         # この回だけ呼び方を差し替える（seisaku_html の他の使い方は変えない）
        v4, v3 = TEAM / "kioku_v4.py", TEAM / "kioku_v3.py"
        brief = (ROOT / "v3_brief.md").read_text(encoding="utf-8")
        cur = v3 if v3.exists() else v1
        extra = (f"{brief}\n{SCORING_FACTS}\n\n=== 前の版（v3） ===\n{cur.read_text(encoding='utf-8')}\n\n"
                 "今回は、3人でしっかり話し合ってから作ります。前の版の採点の問題も直してください。\n")
        d = discuss(extra)
        implement(d, "話し合い", v4, extra=extra)
        return
    if sys.argv[1:] == ["retry"]:                 # 3回目（上様判断 2026-12-10）：良くなかった所と骨組みを渡して作り直す
        v3 = TEAM / "kioku_v3.py"
        brief = (ROOT / "v3_brief.md").read_text(encoding="utf-8")
        cur = v2 if v2.exists() else v1
        extra = f"{brief}\n=== 前の版（直す元） ===\n{cur.read_text(encoding='utf-8')}\n\n"
        d = talk("やり直し", "今回の課題：上の「良くなかった所」と「骨組み」を読んで、①②③をどうするかを相談して決めてください。", extra)
        implement(d, "やり直し", v3, extra=extra)
        return
    if sys.argv[1:] == ["remake"]:
        if not v1.exists() or v2.exists():
            print("[kioku] v1 が無いか、作り直し済み（作り直しは1回だけ）")
            return
        others = {}
        for key, label in (("musubi", "ムスビ版"), ("claude", "クロード版")):
            files = sorted((ROOT / key).glob("*.py"))
            if not files:
                print(f"[kioku] {label}がまだ無い: {ROOT / key}")
                return
            others[label] = "\n".join(f.read_text(encoding="utf-8")[:5000] for f in files)
        shown = f"=== 自分たちの版 ===\n{v1.read_text(encoding='utf-8')[:5000]}\n" + "".join(
            f"=== {k} ===\n{v}\n" for k, v in others.items())
        review = ROOT / "v1_review.md"            # 人からの v1 への見立て（ムスビ了承、2026-12-10）。あれば一緒に見せる
        if review.exists():
            shown += "\n" + review.read_text(encoding="utf-8") + "\n"
        d = talk("比べる", "今回の課題：3つの版を比べて、良い所・違う所・自分たちに無いものを短く書いてください。", shown + "\n")
        implement(d, "作り直し", v2, extra=f"=== 自分たちの今の版 ===\n{v1.read_text(encoding='utf-8')}\n\n")
        return
    if v1.exists():
        print("[kioku] v1 はもうある。比べて作り直すなら: python seisaku_kioku.py remake")
        return
    post_to_memo("ムスビ（自動）", f"【記憶ゲーム】新しいお題。\n{BRIEF}")
    d = talk("相談", "今回の課題：あなたの案を1つだけ、題名と遊び方（何を記録させ、どう辿らせ、どう判定するか）を3〜5行で書いてください。")
    implement(d, "制作", v1)


if __name__ == "__main__":
    main()
