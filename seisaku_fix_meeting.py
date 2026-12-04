# -*- coding: utf-8 -*-
"""
seisaku_fix_meeting.py — HTMLゲームの直し回（3人で相談して直す版）

制作チームの3人（夕凪・巌・星月）が相談して直す形。本人の希望：
「AI 3 人に相談させて直させたい」。

流れ:
  1. 3人に症状とコードを渡し、まず各自バラバラに（ブラインドで）
     原因の見立てと直し方を書く。役は固定しない：
     夕凪＝遊び手の目、巌＝コードの目、星月＝作り手の目、とだけ伝える
  2. 3人の意見を全員に配り、もう1回ずつ書く
     （賛成・反論・自分の案の直し。相談はここで起きる）
  3. 星月が、相談の記録全部を読んで実装する
     意見が割れた点は星月が選び、選んだ理由を実装報告に書く
  4. 機械検査（構造＋JS文法）。通らなければエラー文を渡して直させる（最大2回）
  5. 元のコードは <ゲーム名>.before-fix.html に残し、上書きする
  6. 結果を3人に知らせて、一言ずつメモに残す（異議があれば書く）
  7. 相談の全発言は制作メモ帳に名前つきで残る

直しは1回だけ。通らなければ上書きせず、記録を残して止まる。
最後の確認（石が描かれるか・クリックで置けるか）は人間がブラウザで開いて行う。

使い方:
  python seisaku_fix_meeting.py [ゲームの.htmlファイル] [題名]
  （省略時は seisaku\\html_games\\game-004.html「オセロ」）

置き場所: F:\\ai_agent\\server\\seisaku_fix_meeting.py（seisaku_html.py と同じフォルダ）
"""

from __future__ import annotations

import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from seisaku_html import ask, extract_html, test_html, post_to_memo, log, GAMES_DIR

SYMPTOMS = (
    "コードを人間側で読んで特定した記録（8回目の直しの後）：\n"
    "・目が切り替わる処理は入った（0.1秒ごとに5回）。ただし速すぎて見えにくい。\n"
    "・一番の問題：回転のアニメーションが、目が止まった後に付き始めて、永遠に回り続ける。人間には「サイコロがその場で回り続けて、数字はずっと同じ」に見える。回転は転がっている間だけにして、止まったら回転も止めること。\n"
    "・前回から直っていない所：コマの進み方が左端の列を縦に下りるだけ（番号順ではない）。今いるマスを塗るCSS（.black）の定義が無く、コマが見えない。コマの列が常に0なので、ゴール（64番）に永遠に着けない。"
)
REQUIREMENTS = (
    "・サイコロの目が切り替わる時間は1秒くらい（0.1秒ごとに10回ほど）にして、切り替わっているのが目で見て分かるようにする\n"
    "・回転などの動きは「転がっている間」だけ。目が止まったら動きも止める（infinite の回転を付けっぱなしにしない）\n"
    "・コマの位置は、マスの番号（1〜64）で管理する。出た目を今の番号に足して進み、行と列は番号から計算する。これで進み方とゴール判定を間違えにくくなる\n"
    "・コマは1番からスタートし、番号の順番通りに進む。64番に着いたらゴール表示を出す\n"
    "・今いるマスは色で塗り、CSSの定義も必ず書く（クラス名だけ付けて定義が無い、をしない）\n"
    "・スタートとゴールのマスには、文字で「スタート」「ゴール」と表示する\n"
    "・サイコロはボタンを押した時だけ振る。自動で振るタイマーは入れない。転がっている間はボタンも押せないようにする\n"
    "・通ったマスが壁になる仕組みは入れない。オセロの部品は使わない。スコアを付けるなら付け方を画面に説明する"
)
EYES = {
    "夕凪": "あなたは遊び手の目で見てください。オセロのルールと「遊べる状態」から、症状の原因の見立てと、直ったと言える条件を書いてください。コードの細部には踏み込まなくてよいです。",
    "巌": "あなたはコードの目で見てください。症状の原因になっているコードの箇所を、実際の行・関数を指して特定してください。",
    "星月": "あなたは作り手の目で見てください。自分が書いたつもりで、症状の原因の見立てと、どう直すかの方針を書いてください。",
}
NAMES = ["夕凪", "巌", "星月"]


def ask_safe(name: str, prompt: str, num_predict: int, phase: str) -> str:
    try:
        return ask(name, prompt, num_predict=num_predict)
    except Exception as e:
        log({"phase": phase, "name": name, "error": f"{type(e).__name__}: {e}"})
        print(f"[fix-meeting] {name} の呼び出しに失敗（{phase}）")
        return ""


def main() -> int:
    if len(sys.argv) >= 2:
        path = Path(sys.argv[1])
    else:
        path = GAMES_DIR / "game-004.html"
    title = sys.argv[2] if len(sys.argv) >= 3 else "オセロ"
    if not path.exists():
        print(f"ファイルが無い: {path}")
        return 0
    code = path.read_text(encoding="utf-8", errors="replace")
    print(f"[fix-meeting] 『{title}』の直し回（相談式）を始める（{path.name}、{len(code)}文字）")
    post_to_memo("ムスビ（自動）", f"『{title}』の直し回（相談式）を始める。\n=== 試遊の記録（症状） ===\n{SYMPTOMS}")
    # 1回目：各自バラバラに書く（ブラインド）
    round1: dict[str, str] = {}
    for name in NAMES:
        text = ask_safe(name, f"あなたは村の制作チームの一員、{name}です。3人で作ったHTMLゲーム『{title}』を、人間がブラウザで開いて試遊したら、次の症状が出ました。いまは相談の1回目で、他の2人の意見はまだ見ていません。\n\n=== 試遊の記録（症状） ===\n{SYMPTOMS}\n\n=== コード ===\n{code}\n\n今回の課題：{EYES[name]}", 900, "meeting-r1")
        round1[name] = text
        if text:
            post_to_memo(name, f"『{title}』直し回・相談1回目。\n{text}")
        print(f"[fix-meeting] 相談1回目 {name}: {len(text)}文字")
    # 2回目：全員の意見を読んで、もう1回ずつ書く
    all_r1 = "\n\n".join(f"--- {n} の意見 ---\n{round1[n] or '（無回答）'}" for n in NAMES)
    round2: dict[str, str] = {}
    for name in NAMES:
        text = ask_safe(name, f"あなたは村の制作チームの一員、{name}です。『{title}』の直し方の相談の2回目です。1回目の全員の意見は次の通りです。\n\n{all_r1}\n\n今回の課題：他の2人の意見を読んで、次を書いてください。\n- 賛成する点、反対する点（理由つき）\n- 自分の1回目の案を直すなら、どう直すか\n- 最後に「私の結論：」で始めて、直しの方針を1〜2行で書いてください。", 800, "meeting-r2")
        round2[name] = text
        if text:
            post_to_memo(name, f"『{title}』直し回・相談2回目。\n{text}")
        print(f"[fix-meeting] 相談2回目 {name}: {len(text)}文字")
    # 星月：相談の記録全部を読んで実装する
    discussion = all_r1 + "\n\n" + "\n\n".join(f"--- {n} の2回目 ---\n{round2[n] or '（無回答）'}" for n in NAMES)
    fix_prompt = (f"あなたは村の制作チームの一員、星月です。『{title}』の直し方について、3人で相談しました。相談の記録は次の通りです。\n\n=== 相談の記録 ===\n{discussion}\n\n=== 症状 ===\n{SYMPTOMS}\n\n=== 今のコード ===\n{code}\n\n今回の課題：相談の結論に沿って、直したHTML全体を書いてください。意見が割れている点は、あなたが1つ選んで実装してください。直した後は次を必ず満たすこと。\n{REQUIREMENTS}\n決まり：1つのHTMLファイルで完結、外部のライブラリや画像は使わない、画面の文字は日本語。出力はコードだけ（```html で囲む）。")
    new_code = ""
    tmp_path = path.with_name(path.stem + ".fixcheck.html")
    detail = ""
    for attempt in range(3):
        prompt = fix_prompt if attempt == 0 else (fix_prompt + f"\n\nなお、前回の出力は機械検査で次の問題が出ました。これも直してください。\n{detail}")
        fixed_text = ask_safe("星月", prompt, 4000, "meeting-fix")
        if not fixed_text:
            return 0
        candidate = extract_html(fixed_text)
        if not candidate:
            detail = "HTMLが取り出せなかった"
            print(f"[fix-meeting] 実装 試行{attempt + 1}: HTMLが取り出せなかった")
            continue
        tmp_path.write_text(candidate, encoding="utf-8")
        status, detail = test_html(tmp_path)
        print(f"[fix-meeting] 実装 試行{attempt + 1}: 機械検査 {status} — {detail.splitlines()[0] if detail else ''}")
        if status == "pass":
            new_code = candidate
            break
    try:
        tmp_path.unlink(missing_ok=True)
    except Exception:
        pass
    if not new_code:
        post_to_memo("ムスビ（自動）", f"『{title}』の直し結果：機械検査を通らなかったため、上書きせず中止（{detail.splitlines()[0] if detail else ''}）")
        print("[fix-meeting] 機械検査を通らなかったため、上書きせず中止します")
        return 0
    if new_code.strip() == code.strip():
        post_to_memo("星月", f"『{title}』の直し回：相談の結果、直す所は無かった（コード変更なし）")
        print("[fix-meeting] 相談の結果、変更なしで終わります")
        return 0
    # 星月：実装報告（割れた点で何を選んだか）
    report = ask_safe("星月", f"あなたは村の制作チームの一員、星月です。『{title}』の直しを実装しました。相談で意見が割れていた点があれば、どれを選んで、なぜ選んだかを書いてください。割れていなければ、何をどう直したかを2〜3行で書いてください。", 300, "meeting-report")
    if report:
        post_to_memo("星月", f"『{title}』直し回・実装報告。\n{report}")
    backup = path.with_name(path.stem + ".before-fix.html")
    n = 2
    while backup.exists():
        backup = path.with_name(path.stem + f".before-fix{n}.html")
        n += 1
    backup.write_text(code, encoding="utf-8")
    path.write_text(new_code, encoding="utf-8")
    print(f"[fix-meeting] 上書きした（元は {backup.name} に保存）")
    status, detail = test_html(path)
    result_line = (f"機械検査は {status}。残る確認は人間：ブラウザで開いて、実際に遊べるか（表示・操作・目的が分かるか）を確認すること。")
    post_to_memo("ムスビ（自動）", f"『{title}』の直し結果：上書き済み（元は {backup.name}）。{result_line}")
    # 締め：3人に結果を知らせて、一言ずつ
    for name in NAMES:
        text = ask_safe(name, f"あなたは村の制作チームの一員、{name}です。『{title}』の直しが終わりました。結果：星月が相談に沿って直し、上書き済み。{result_line}\n今回の課題：この結果への一言を書いてください。異議があれば、そのことも書いてください。", 200, "meeting-closing")
        if text:
            post_to_memo(name, f"『{title}』直し回・結果への一言。\n{text}")
    print("[fix-meeting] 終わり。最後にブラウザで開いて、実際に遊べるか確認してください")
    return 0


if __name__ == "__main__":
    sys.exit(main())
