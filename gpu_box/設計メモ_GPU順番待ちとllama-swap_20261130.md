# GPU の順番待ちと llama-swap（設計メモ 2026-11-30）

申し送り（toolbox-overview）第6節に沿った案。**12/1 12:10 の会議002と昼のリレー011が終わるまで、モデル供給層には触らない。**
今日やったのは、読み取りと、どこにもつないでいない下書きだけ。llama-server・llm_backend.py・models.json・Ollama には触っていない。

## 1. 今日できた物（F:\ai_agent\server\gpu_box\）

| ファイル | 中身 | 状態 |
| --- | --- | --- |
| gpu_lock.py | GPU の順番待ち。shared（頭を1回呼ぶ）と exclusive（重い道具）。足りない分だけ頭をおろす free_vram | selftest 8/8 通過。どこからも import していない |
| llama-swap.config.draft.yaml | 巌・銀風の cmd、ttl、1度に1つの group。星月は書くだけ | 下書き。llama-swap はまだ取ってきていない |
| gpu_box.example.json | gpu_lock の家ごとの設定の見本（入口のURL、待つ上限、おろす順） | 見本 |

`python gpu_lock.py status` と `plan --need <MiB>` は読むだけ（何もおろさない）。

## 2. 順番の決まり

- **shared(誰が)**: 頭を1回呼ぶ間。何人でも同時。重い道具が持っている・待っている間は待つ（上限 30分、超えたら GpuBusy）。
- **exclusive(誰が, need_mib)**: 重い道具。1人だけ。新しい shared を止める → 動いている shared の終わりを待つ → 空きが need_mib に足りなければ頭をおろす → 足りなければ何もせずエラー。
- 重い道具が優先（待ち始めたら、後から来た shared は追い越せない）。
- 処理が落ちても順番は残らない（OS のファイルロック。落ちた札は次に見た人が消す）。
- 同じスレッドの中は入れ子にできる（OCR の道具が中で頭を呼んでも、自分を待たない）。別スレッドはふつうに待つ。

## 3. 絵の道具の VRAM 運用（どの頭を降ろすか）

- 道具は「何MiB要るか」（need_mib）を宣言する。箱は、**足りない分だけ**頭をおろす。全部は降ろさない。
- おろす順は設定 `unload_order`（家ごと）。書いていない物は、Ollama（大きい順）→ llama-swap の順。
- `never_unload` に書いた頭はおろさない（小さい頭を常駐させたい家向け）。
- おろした頭は、道具が終わっても戻さない。次に呼ばれた時に、llama-swap／Ollama がそれぞれ立てる（ttl で勝手に消えるのと同じ扱い）。
- 巌（約12GB）が乗っている時は、ほぼどの道具でも巌をおろすことになる。
- 長くかかる道具（3D など）で、順番を守らない呼び出しが llama-swap に来るのが心配なら、`POST /api/models/pause` を足す（今は入れていない。順番を守る限り要らない）。
- llama-swap は ComfyUI も「頭の1つ」として出し入れできる（/comfyui/...）。絵の道具を ComfyUI にするなら、その時に検討。

## 3b. 軽い道具（話す・聞く・見る）の扱い（追加申し送り 2026-11-30 を受けて）

- 道具ごとに、登録のときに `gpu_mib` を書く。**書かない・0 の道具は CPU の道具として扱い、順番を取らない**（GPU に触らないので待たせる理由がない）。
- **話す（Kokoro-82M、kokoro.cpp の GGUF 経路）**: 既定は CPU で動かす（`gpu_mib` なし）。82M・約330MB で CPU でも実時間より速いので、GPU を取り合う必要がない。巌が12GB乗っている時でもそのまま話せる。
  - もし kokoro.cpp を GPU で動かす家があれば、`gpu_mib` に実測の値（数百MiB の見込み）を書く。exclusive に入るが、空きが足りていれば頭は1つもおろさない（足りない分だけおろす決まりなので）。
  - llama-swap には載せない。llama-swap は「呼ばれたら立てて、しばらく置いておく」サーバ向けで、1回呼んで WAV を返して終わる道具には要らない。常駐サーバ型（HTTP）にする時だけ、llama-swap の1項目にするか考える。
- **聞く（文字起こし）・見る（画像を文字で返す）**: 同じ決まり。CPU で動く物は順番なし、GPU を使う物は `gpu_mib` を書いて exclusive。見るを銀風（VL）で行う場合は、道具ではなく「頭の呼び出し」なので shared。
- VOICEVOX（家が足す選択肢）は CPU 版なら順番なし、GPU 版なら `gpu_mib` を書く。

## 4. 12/1 以降のつなぎ方（試行は1つの頭から）

1. llama-swap v278 の Windows 版を取ってきて、公開ハッシュ（sha256:418ff47f…7eb7）と照合、記録を残す。置き場所 `F:\llama_swap\`。
2. 下書きの config を、まず**銀風か巌の片方だけ**にして、手で立てて `/running`・おろす・ttl を確かめる。
3. llm_backend.py: models.json の backends に `"type": "llama_swap"` を足す（今の `"llama_server"` はそのまま残し、enabled の切り替えで戻れる）。
   - llama_swap 型は、立てない・止めない・持ち主を持たない。`http://127.0.0.1:8090/v1/chat/completions` に `"model": "<頭の名前>"` で頼むだけ。
   - post() の頭の呼び出しを `gpu_lock.shared(モデル名)` で包む（Ollama 行きも含む）。
   - フォールバックは「別サーバを立てる」ではなく「別のモデル名で頼み直す」（今の fallback_to_ollama は、ollama_model の名前で頼み直す形として残る）。
4. tool_layer.py: TOOLS の登録に `"gpu_mib": <数>` を書いた道具は、call_tool が自動で `gpu_lock.exclusive` に入れる（抜け道を作らない）。書かない道具（CPU の道具。Kokoro など）は順番を取らない。
5. 試した頭で数日動かしてから、もう片方を移す。最後に llm_backend の自前の起動・停止（PID・owner ファイル）を外す。

## 5. 決めてほしいこと・確かめること

- llama-swap の取得（約24MB、GitHub 公式リリース）の可否。
- 試行をどちらの頭から始めるか（おすすめは銀風。小さく、読み込みが速いので、何かあっても村への影響が小さい）。
- Ollama の頭と llama-swap の頭が同時に乗るとあふれる問題（例: qwen3:14b が乗ったまま巌を呼ぶ）。今もある問題で、llama-swap は Ollama を見えない。案: llm_backend が llama-swap の頭を呼ぶ前に、空きが足りなければ Ollama の頭をおろす。申し送りの「Ollama は Ollama 自身に任せる」と少しぶつかるので、要相談。
- 確かめること: llama-swap の cmd で Windows のパスがそのまま通るか（下書きは / で書いた）、aliases に `:` や `/` を含む名前が使えるか。

## 6. 入れる物の確認（llama-swap）

- LICENSE: MIT（GitHub API で確認、2026-11-30）。
- 組み込みの主な依存: gin・gojq・golib（MIT）、tailscale・tailcat・gopsutil・sqlite（BSD-3）、k8s（Apache-2.0）、goose（MIT）。GPL 系は go.mod に無し。商用で使える。
- 単体の exe。インストール・常駐サービスの登録は不要。
