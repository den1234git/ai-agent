# seisaku_quest.py - 一人用すごろくクエスト（冒険もの）を3人で作る回
import os
import sys
import glob
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from seisaku_html import ask, extract_html, test_html, post_to_memo, log, GAMES_DIR

BRIEF = (
    "今回は、人間からのお題があります。「一人用のすごろくクエスト」——サイコロで進む、一人で遊ぶ冒険もののすごろくです。\n"
    "どんな世界を、どんな目的で旅するのか。道中で何が起きるのか。ゴールにどんな意味があるのか。そういう中身は、3人の相談で決めてください。\n"
    "骨格はすごろく（サイコロを振って進み、止まったマスで何か起きる）ですが、マスの数や盤の形に決まりはありません。"
)
NAMES = ["夕凪", "巌", "星月"]


def ask_safe(name, prompt, num_predict=700):
    try:
        return ask(name, prompt, num_predict=num_predict)
    except Exception as e:
        print(f"[quest] 呼び出し失敗 ({name}): {e}", flush=True)
        return ""


def next_game_path():
    nums = []
    for path in glob.glob(os.path.join(str(GAMES_DIR), "game-*.html")):
        base = os.path.basename(path)
        if ".before-" in base:
            continue
        try:
            nums.append(int(base[5:8]))
        except Exception:
            pass
    n = (max(nums) + 1) if nums else 1
    return Path(GAMES_DIR) / f"game-{n:03d}.html", n


def main():
    out_path, game_no = next_game_path()
    print(f"[quest] すごろくクエストを作る回（game-{game_no:03d}）を始める", flush=True)
    post_to_memo("ムスビ（自動）", f"一人用の冒険すごろく作りを始める。お題は人間から、中身は3人の相談で決める。全員が1案ずつ出す。")
    ideas = {}
    for name in NAMES:
        prompt = (
            f"あなたは村の制作チームの{name}です。\n{BRIEF}\n"
            "あなたの考えるクエストの案を1つだけ出してください。題名と、どんな世界を何のために旅するのか、道中で何が起きるのかを、3〜4行で書いてください。"
        )
        text = ask_safe(name, prompt, 800)
        ideas[name] = text if text else "（無回答）"
        print(f"[quest] 案 {name}： {len(text)}文字", flush=True)
        post_to_memo(name, f"私の案：\n{ideas[name]}")
    joined = "\n\n".join([f"{k}の案：\n{v}" for k, v in ideas.items()])
    decide_prompt = (
        "あなたは村の制作チームの夕凪です。3人が出したクエストの案がそろいました。\n"
        f"{joined}\n\n"
        "この中から、作るゲームを1つ決めてください。"
        "1行目に「決定：題名」と書き、次に決めた理由を1行書いてください。"
        "3つの案を合わせて新しい案にしても構いません（その場合も題名を書いてください）。"
    )
    decision = ask_safe("夕凪", decide_prompt, 800)
    print(f"[quest] 決定 夕凪： {len(decision)}文字", flush=True)
    post_to_memo("夕凪", f"決定：\n{decision}")
    code_prompt = (
        "あなたは村の制作チームの星月です。決定したクエストをHTML1ファイルで作ってください。\n"
        f"決定：\n{decision}\n\n"
        "要件：\n"
        "・HTMLファイル1つで完成し、ブラウザで開いて遊べること\n"
        "・一人用で、サイコロを振って進むこと\n"
        "・止まったマスで何か起きて、その出来事が画面に表示されること\n"
        "・ゴールに着いたら、冒険の終わりが分かる表示が出ること\n"
        "・操作はボタンや入力欄でできること（人間も試せるように）\n"
        "・遊び方の説明をページ内に書くこと\n"
        "・HTMLのコードだけを返すこと。説明やマークダウンの囲みは要らない\n"
        "・目安8000文字以内"
    )
    html = ""
    detail = ""
    ok = False
    tmp_path = out_path.with_name(out_path.stem + ".questcheck.html")
    for attempt in range(3):
        prompt = code_prompt if attempt == 0 else (code_prompt + f"\n\nなお、前回の出力は機械検査で次の問題が出ました。これも直してください。\n{detail}")
        raw = ask_safe("星月", prompt, 4000)
        html = extract_html(raw)
        if not html:
            detail = "HTMLが取り出せなかった"
            print(f"[quest] 実装 試行{attempt + 1}: HTMLが取り出せなかった", flush=True)
            continue
        tmp_path.write_text(html, encoding="utf-8")
        status, detail = test_html(tmp_path)
        print(f"[quest] 実装 試行{attempt + 1}: 機械検査 {status} — {detail.splitlines()[0] if detail else ''}（{len(html)}文字）", flush=True)
        if status == "pass":
            ok = True
            break
    try:
        tmp_path.unlink(missing_ok=True)
    except Exception:
        pass
    if not ok:
        post_to_memo("ムスビ（自動）", f"機械検査を通らなかったため、保存しなかった。{detail.splitlines()[0] if detail else ''}")
        log({"game_no": game_no, "quest": True, "ok": False, "note": detail})
        print("[quest] 終わり。検査不合格のため保存なし。", flush=True)
        return
    out_path.write_text(html, encoding="utf-8")
    print(f"[quest] 保存した: {out_path}", flush=True)
    review_prompt = (
        "あなたは村の制作チームの巌です。新しくできたゲームのHTMLを読んで、総評してください。\n"
        f"{html[:6000]}\n\n"
        "1行目に「problems: なし」か「problems: あり」と書き、ありの場合は問題を箇条書きにしてください。"
    )
    review = ask_safe("巌", review_prompt, 800)
    print(f"[quest] 総評 巌： {len(review)}文字", flush=True)
    post_to_memo("巌", f"総評：\n{review}")
    post_to_memo("ムスビ（自動）", f"完成。ファイル: seisaku/html_games/game-{game_no:03d}.html（ブラウザで開けば遊べる）。機械検査は pass。最後の確認は人間：開いて、冒険として遊べるかどうか。")
    log({"game_no": game_no, "quest": True, "ok": True, "chars": len(html)})
    print("[quest] 終わり。ブラウザで開いてみてください。", flush=True)


if __name__ == "__main__":
    main()
