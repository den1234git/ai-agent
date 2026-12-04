# seisaku_free.py - AI ga suki na kanji no geemu wo jiyuu ni tsukuru kai
import os
import sys
import glob

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from seisaku_html import ask, extract_html, test_html, post_to_memo, log, GAMES_DIR

BRIEF = (
    "今回は、人間のゲームの固定概念を全部捨てて、「AIが好きな感じのゲーム」を新しく考えます。\n"
    "盤、サイコロ、スコア、勝ち負け——そういう人間の型にとらわれなくて構いません。\n"
    "AI同士で遊べるもの、言葉や数字や推測で遊ぶもの、自分が「これは面白い」と思うものを考えてください。"
)


def ask_safe(model, prompt, seed, max_tokens=1500):
    try:
        return ask(model, prompt, seed=seed, max_tokens=max_tokens)
    except Exception as e:
        print(f"[free] 呼び出し失敗 ({model}): {e}", flush=True)
        return ""


def next_game_path():
    nums = []
    for path in glob.glob(os.path.join(GAMES_DIR, "game-*.html")):
        base = os.path.basename(path)
        if ".before-" in base:
            continue
        try:
            nums.append(int(base[5:8]))
        except Exception:
            pass
    n = (max(nums) + 1) if nums else 1
    return os.path.join(GAMES_DIR, f"game-{n:03d}.html"), n


def main():
    out_path, game_no = next_game_path()
    print(f"[free] AIが好きなゲームを作る回（game-{game_no:03d}）を始める", flush=True)
    post_to_memo("ムスビ（自動）", f"【自由制作】AIが好きな感じのゲーム作りを始める（game-{game_no:03d}）。固定概念なし、全員が1案ずつ出す。")

    ideas = {}
    members = [("sougoshitsumon", "夕凪"), ("granite-code:8b", "巌"), ("qwen2.5-coder:7b", "星月")]
    for model, name in members:
        prompt = (
            f"あなたは村の制作チームの{name}です。\n{BRIEF}\n"
            "あなたの案を1つだけ出してください。題名と、どういう遊びかを2〜3行で書いてください。"
        )
        text = ask_safe(model, prompt, seed=hash(name) % 10000)
        ideas[name] = text if text else "（無回答）"
        print(f"[free] 案 {name}： {len(text)}文字", flush=True)
        post_to_memo(name, f"【自由制作 game-{game_no:03d}】私の案：\n{ideas[name]}")

    joined = "\n\n".join([f"{k}の案：\n{v}" for k, v in ideas.items()])
    decide_prompt = (
        "あなたは村の制作チームの夕凪です。3人が出した案がそろいました。\n"
        f"{joined}\n\n"
        "この中から、作るゲームを1つ決めてください。"
        "1行目に「決定：題名」と書き、次に決めた理由を1行書いてください。"
        "3つの案を合わせて新しい案にしても構いません（その場合も題名を書いてください）。"
    )
    decision = ask_safe("sougoshitsumon", decide_prompt, seed=42)
    print(f"[free] 決定 夕凪： {len(decision)}文字", flush=True)
    post_to_memo("夕凪", f"【自由制作 game-{game_no:03d}】決定：\n{decision}")

    code_prompt = (
        "あなたは村の制作チームの星月です。決定したゲームをHTML1ファイルで作ってください。\n"
        f"決定：\n{decision}\n\n"
        "要件：\n"
        "・HTMLファイル1つで完成し、ブラウザで開いて遊べること\n"
        "・操作はボタンや入力欄でできること（人間も試せるように）\n"
        "・遊び方の説明をページ内に書くこと\n"
        "・HTMLのコードだけを返すこと。説明やマークダウンの囲みは要らない\n"
        "・目安8000文字以内"
    )
    html = ""
    test_note = ""
    ok = False
    for attempt in range(3):
        raw = ask_safe("qwen2.5-coder:7b", code_prompt, seed=100 + attempt, max_tokens=6000)
        html = extract_html(raw)
        ok, test_note = test_html(html)
        print(f"[free] 実装 試行{attempt + 1}: {test_note}（{len(html)}文字）", flush=True)
        if ok:
            break
        code_prompt = (
            "あなたは村の制作チームの星月です。さっきのHTMLに機械検査でエラーが出ました。\n"
            f"エラー: {test_note}\n\nさっきのHTML:\n{html}\n\n"
            "エラーを直したHTMLのコードだけを返してください。"
        )
    if not ok:
        post_to_memo("ムスビ（自動）", f"【自由制作 game-{game_no:03d}】機械検査を通らなかったため、保存しなかった。{test_note}")
        log({"game_no": game_no, "free": True, "ok": False, "note": test_note})
        print("[free] 終わり。検査不合格のため保存なし。", flush=True)
        return

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[free] 保存した: {out_path}", flush=True)

    review_prompt = (
        "あなたは村の制作チームの巌です。新しくできたゲームのHTMLを読んで、総評してください。\n"
        f"{html[:6000]}\n\n"
        "1行目に「problems: なし」か「problems: あり」と書き、ありの場合は問題を箇条書きにしてください。"
    )
    review = ask_safe("granite-code:8b", review_prompt, seed=7, max_tokens=800)
    print(f"[free] 総評 巌： {len(review)}文字", flush=True)
    post_to_memo("巌", f"【自由制作 game-{game_no:03d}】総評：\n{review}")
    post_to_memo("ムスビ（自動）", f"【自由制作 game-{game_no:03d}】完成。ファイル: seisaku/html_games/game-{game_no:03d}.html（ブラウザで開けば遊べる）。機械検査は pass。最後の確認は人間：開いて、AIが好きな感じになっているかどうか。")
    log({"game_no": game_no, "free": True, "ok": True, "chars": len(html)})
    print("[free] 終わり。ブラウザで開いてみてください。", flush=True)


if __name__ == "__main__":
    main()
