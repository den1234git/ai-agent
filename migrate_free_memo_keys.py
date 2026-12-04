r"""
migrate_free_memo_keys.py — 自由メモ第2弾の移行：鍵を作り、平文メモを暗号化して置き換える（2026-12-02）

使い方（F:\ai_agent\server で）:
  python migrate_free_memo_keys.py            予行（何も書かない。誰に何が起きるかだけ表示）
  python migrate_free_memo_keys.py --apply    実行

やること（住人ごと）:
  1. 金庫 F:\kagura\vault に鍵が無ければ作る（あれば使う。上書きは絶対にしない）
  2. 平文 memo.jsonl があれば、先に金庫内 backup_plain\<日付>\<id>_memo.jsonl へ控えを取る
  3. 平文を暗号化して memo.enc.jsonl に書き、読み戻して元の文と全行一致するか確かめる
  4. 一致したときだけ、メモのフォルダから平文 memo.jsonl を消す（控えは金庫内に残る）
  5. 件数だけの控え memo.meta.json を作る
どれかが失敗した住人は、その住人だけ何も変えずに止める（他の住人は続ける）。
鍵の中身は表示しない・記録しない。平文の控えの破棄は、上様の指示があるまでしない。
"""
import datetime
import json
import os
import shutil
import sys

import free_memo as fm


def main(argv):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    apply = "--apply" in argv
    try:
        import cryptography  # noqa: F401
    except Exception:
        print("cryptography が入っていません。この python で `pip install cryptography` を先にしてください。")
        return 1
    day = datetime.date.today().strftime("%Y%m%d")
    backup_dir = fm.VAULT / "backup_plain" / day
    print(f"{'実行' if apply else '予行（何も書きません）'}  金庫={fm.VAULT}  メモ置き場={fm.ROOT}")
    fails = 0
    for r in fm.RESIDENTS:
        rid, name = r["id"], r["name"]
        d = fm.ROOT / rid
        plain, enc = d / fm.PLAIN_NAME, d / fm.ENC_NAME
        kp = fm.key_path(rid)
        acts = []
        if not kp.exists():
            acts.append("鍵を作る")
        if plain.exists():
            if enc.exists():
                print(f"  ×{name}: 平文と暗号の両方がある。手を付けずに止める（要確認）")
                fails += 1
                continue
            acts.append("平文を控えて暗号化→一致確認→平文を消す")
        if not acts:
            print(f"  ・{name}: 何もなし（鍵あり、平文なし）")
            continue
        if not apply:
            print(f"  ○{name}: {' / '.join(acts)}")
            continue
        try:
            fm.VAULT.mkdir(parents=True, exist_ok=True)
            if not kp.exists():
                with open(kp, "xb") as f:          # x: 既にあれば失敗（上書きしない）
                    f.write(fm.new_key_bytes())
            cipher = fm.load_cipher(rid)
            n_rec = 0
            if plain.exists():
                backup_dir.mkdir(parents=True, exist_ok=True)
                bk = backup_dir / f"{rid}_memo.jsonl"
                if bk.exists():
                    raise RuntimeError("同じ日の控えが既にある（上書きしない）")
                shutil.copy2(plain, bk)
                if bk.read_bytes() != plain.read_bytes():
                    raise RuntimeError("控えが元と一致しない")
                recs = []
                for line in open(plain, encoding="utf-8"):
                    if line.strip():
                        recs.append(json.loads(line))       # 平文が壊れていたらここで止まる（何も変えない）
                tmp = enc.with_suffix(".tmp")
                with open(tmp, "wb") as f:
                    for rec in recs:
                        f.write(cipher.encrypt(json.dumps(rec, ensure_ascii=False).encode("utf-8")) + b"\n")
                back = [json.loads(cipher.decrypt(l.strip()).decode("utf-8")) for l in open(tmp, "rb") if l.strip()]
                if back != recs:
                    tmp.unlink()
                    raise RuntimeError("復号の往復が元と一致しない")
                os.replace(tmp, enc)
                plain.unlink()
                n_rec = len(recs)
            book = fm.MemoBook(rid)
            book.dir.mkdir(parents=True, exist_ok=True)
            book.write_meta()
            print(f"  ○{name}: 完了（{n_rec}行を暗号化、往復一致）" if n_rec else f"  ○{name}: 鍵を作った（メモはまだ無い）")
        except Exception as e:
            fails += 1
            print(f"  ×{name}: 失敗して止めた（{type(e).__name__}: {str(e)[:100]}）")
    print("終わり" + (f"（失敗 {fails} 人）" if fails else ""))
    if apply:
        print(f"平文の控え: {backup_dir}（破棄は指示があるまでしない）")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
