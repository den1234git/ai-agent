"""
kyozai_sync.py — 教材リポジトリを pull して、LA 側の教材置き場へ格納する同期ジョブ。

village_daemon.py の SCHEDULE から毎朝 02:50 に起動される想定
（03:00 の神楽の夜間処理より前に、その日の教材を届けるため）。

やること:
  1. 教材リポジトリを clone（初回だけ）または pull する
  2. リポジトリの library/ にある話のうち、新しいものだけを置き場の library/ へコピーする
  3. shelf.md（目録）を置き場へコピーする（毎回上書き）
  4. instructions/ にある指示ファイルのうち、新しいものだけを置き場へコピーする
     ※指示は「置くだけ」。このスクリプトは指示を実行しない（実行はデーモンの定型処理かクロードの仕事）
  5. 新しく届いた話・指示を kyozai_inbox.txt に追記する（受け取り係が題名を報告するための元ネタ）

失敗しても例外で落ちず、結果を標準出力に書いて正常終了（rc=0）する。
後ろに並ぶジョブを止めないため（free_memo.py と同じ流儀）。
"""

import datetime
import json
import os
import shutil
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))

# ===== 設定（ここだけ環境に合わせて直す） =====
REPO_URL = "https://github.com/den1234git/mura-kyozai.git"
REPO_DIR = os.path.join(BASE, "kyozai_repo")   # clone 先
STORE_DIR = os.path.join(BASE, "kyozai")       # 教材の置き場
STATE_FILE = os.path.join(BASE, "kyozai_sync_state.json")
INBOX_FILE = os.path.join(BASE, "kyozai_inbox.txt")
GIT_TIMEOUT = 120  # 秒
# =============================================


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _git(args, cwd=None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git"] + args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=GIT_TIMEOUT,
    )


def _load_state() -> set:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return set(json.load(f).get("delivered", []))
    except Exception:
        return set()


def _save_state(delivered: set) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"delivered": sorted(delivered)}, f, ensure_ascii=False, indent=1)


def _title_of(path: str, fallback: str) -> str:
    """Markdown の最初の見出し（# 〜）を題として拾う。無ければファイル名。"""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("#"):
                    return line.lstrip("#").strip() or fallback
                if line:
                    break
    except Exception:
        pass
    return fallback


def _sync_dir(src_dir: str, dst_dir: str, kind: str, delivered: set, arrivals: list) -> None:
    """src の .md のうち未配達のものだけ dst へコピーし、arrivals に (種別, 題) を積む。"""
    if not os.path.isdir(src_dir):
        return
    os.makedirs(dst_dir, exist_ok=True)
    for name in sorted(os.listdir(src_dir)):
        if not name.endswith(".md"):
            continue
        key = f"{kind}/{name}"
        if key in delivered:
            continue
        src = os.path.join(src_dir, name)
        shutil.copyfile(src, os.path.join(dst_dir, name))
        delivered.add(key)
        arrivals.append((kind, _title_of(src, name)))


def main() -> int:
    print(f"kyozai_sync 開始 {_now()}")
    try:
        # 1. clone / pull
        if os.path.isdir(os.path.join(REPO_DIR, ".git")):
            r = _git(["-C", REPO_DIR, "pull", "--ff-only"])
            if r.returncode != 0:
                print(f"kyozai_sync: git pull 失敗 rc={r.returncode}: {(r.stderr or '').strip()[-300:]}")
                return 0
        elif os.path.exists(REPO_DIR):
            print(f"kyozai_sync: {REPO_DIR} はあるが git リポジトリではないため中止")
            return 0
        else:
            r = _git(["clone", REPO_URL, REPO_DIR])
            if r.returncode != 0:
                print(f"kyozai_sync: git clone 失敗 rc={r.returncode}: {(r.stderr or '').strip()[-300:]}")
                return 0
            print("kyozai_sync: 初回 clone 完了")

        # 2〜4. 格納
        delivered = _load_state()
        arrivals = []
        _sync_dir(
            os.path.join(REPO_DIR, "library"),
            os.path.join(STORE_DIR, "library"),
            "教材",
            delivered,
            arrivals,
        )
        _sync_dir(
            os.path.join(REPO_DIR, "instructions"),
            os.path.join(STORE_DIR, "instructions"),
            "指示",
            delivered,
            arrivals,
        )
        shelf_src = os.path.join(REPO_DIR, "shelf.md")
        if os.path.isfile(shelf_src):
            os.makedirs(STORE_DIR, exist_ok=True)
            shutil.copyfile(shelf_src, os.path.join(STORE_DIR, "shelf.md"))
        _save_state(delivered)

        # 5. 受け取り係への申し送り
        if arrivals:
            with open(INBOX_FILE, "a", encoding="utf-8") as f:
                for kind, title in arrivals:
                    f.write(f"{_now()} 届きました [{kind}] {title}\n")
            for kind, title in arrivals:
                print(f"kyozai_sync: 新着 [{kind}] {title}")
        print(f"kyozai_sync 完了（新着 {len(arrivals)} 件）")
    except FileNotFoundError:
        print("kyozai_sync: git コマンドが見つからないため中止")
    except subprocess.TimeoutExpired:
        print("kyozai_sync: git がタイムアウトしたため中止")
    except Exception as e:
        print(f"kyozai_sync: 予期しないエラー: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
