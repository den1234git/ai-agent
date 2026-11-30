# -*- coding: utf-8 -*-
"""
la_scripts_sync.py — ムスビ → LA のスクリプト配布棚（den1234git/la-scripts）を
取りに行く係。server フォルダに置いて、デーモンの定型処理から1日1回呼ぶ。

やること:
  1. リポジトリのクローンが無ければ作る（同フォルダの la-scripts-clone\）。
     あれば git pull --ff-only で最新にする（Public なので認証なし）。
  2. 配布リスト（sync_manifest.txt）に載っているファイルだけを、クローンから
     このスクリプトのあるフォルダ（server フォルダ）へコピーする。
     中身が変わったファイルだけ上書きし、結果を1行で出す。

配布リストの読み方（上から順に、最初に見つかったものを使う）:
  a. クローンの中の sync_manifest.txt（棚側で更新できて、同期で届く）
  b. このスクリプトと同じフォルダの sync_manifest.txt（初回に手で置いた分）
  c. このファイルに書いた既定リスト（どちらも無いときの保険）

リストの決まり:
  - 1行に1ファイル名だけ。# で始まる行と空行は飛ばす。
  - パス区切り（/ や \）を含む行は受け付けない（ファイル名だけ）。
  - la_scripts_sync.py 自身はリストにあっても配らない（同期係は手で置く決まり）。

やらないこと:
  - コピーしたファイルを実行しない。実行するのはデーモンの予定表の側。
  - リストに無いファイルはコピーしない。
  - リポジトリへ書き戻さない（一方向）。
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

REPO_URL = "https://github.com/den1234git/la-scripts.git"
HERE = Path(__file__).resolve().parent
CLONE_DIR = HERE / "la-scripts-clone"
MANIFEST_NAME = "sync_manifest.txt"
SELF_NAME = "la_scripts_sync.py"

# 保険の既定リスト（manifest がどこにも無いときだけ使う）
DEFAULT_FILES = [
    "seisaku_auto.py",
    "seisaku_html.py",
    "seisaku_notice.py",
    "seisaku_fix.py",
    "seisaku_playtest.py",
    "la_deliver.py",
]


def run_git(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_manifest(path: Path) -> list[str]:
    """manifest を読んで、配ってよいファイル名だけを返す。"""
    names: list[str] = []
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return names
    for line in text.splitlines():
        name = line.strip()
        if not name or name.startswith("#"):
            continue
        if "/" in name or "\\" in name or name in (".", ".."):
            continue
        if name not in names:
            names.append(name)
    return names


def load_file_list() -> tuple[list[str], str]:
    """(配布リスト, 出どころの説明) を返す。"""
    clone_manifest = CLONE_DIR / MANIFEST_NAME
    if clone_manifest.exists():
        names = read_manifest(clone_manifest)
        if names:
            return names, "クローンの manifest"
    local_manifest = HERE / MANIFEST_NAME
    if local_manifest.exists():
        names = read_manifest(local_manifest)
        if names:
            return names, "手元の manifest"
    return list(DEFAULT_FILES), "既定リスト"


def main() -> int:
    if not CLONE_DIR.exists():
        res = run_git(["clone", REPO_URL, str(CLONE_DIR)])
        if res.returncode != 0:
            print(f"la-scripts 同期: 失敗（clone できませんでした）{res.stderr.strip()[:200]}")
            return 1
    else:
        res = run_git(["-C", str(CLONE_DIR), "pull", "--ff-only"])
        if res.returncode != 0:
            print(f"la-scripts 同期: 失敗（pull できませんでした）{res.stderr.strip()[:200]}")
            return 1

    files, source = load_file_list()

    updated: list[str] = []
    missing: list[str] = []
    skipped: list[str] = []
    for name in files:
        if name == SELF_NAME:
            skipped.append(name)
            continue
        src = CLONE_DIR / name
        dst = HERE / name
        if not src.exists():
            missing.append(name)
            continue
        if dst.exists() and digest(src) == digest(dst):
            continue
        shutil.copy2(src, dst)
        updated.append(name)

    if skipped:
        print(f"la-scripts 同期: 同期係自身は配りません（{', '.join(skipped)}）")
    if missing:
        print(f"la-scripts 同期: リポジトリに無いファイルがあります: {', '.join(missing)}")
        return 1
    if updated:
        print(f"la-scripts 同期: 更新 {len(updated)} 件（{', '.join(updated)}）／リストは{source}")
    else:
        print(f"la-scripts 同期: 新着なし／リストは{source}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
