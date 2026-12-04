# 手順書: llama-swap の導入（試行1 = 銀風）

いつ: **12/1 の会議002（12:10）と昼のリレー011が終わってから。** それまでは、この手順のどれもしない。
誰が: 「本人」と書いた段は、PowerShell で本人が動かす（取ってきた exe の実行は、私からは自動の安全確認で止められるため）。それ以外は私がする。

準備済みの物（2026-11-30）
- `F:\llama_swap\v278\llama-swap.exe` … 公式リリース、ハッシュ照合済み（記録 `F:\llama_swap\PROVENANCE_llama-swap_v278.txt`）
- `gpu_box\llama-swap.config.ginpu.yaml` … 銀風だけの設定
- `gpu_box\llm_backend.after.py` … 差し替え後の llm_backend（`llm_backend.diff` が今との違い）。偽の llama-swap で 7/7 確認済み（`test_llm_backend_after.py`）
- `gpu_box\gpu_lock.py` … 順番待ち（selftest 8/8）

---

## 1. 始める前の確認（私）
- 会議002とリレー011が終わっていること。
- `llm_backend.log` の最後を見て、銀風を使うジョブが今走っていないこと。

## 2. llama-swap が動くか（本人）
```powershell
F:\llama_swap\v278\llama-swap.exe --version
```
版が v278 と出ればよい。

## 3. 今の銀風の llama-server を止める（私）
```powershell
cd F:\ai_agent\server; python llm_backend.py stop --name=lfm_1b
```
（巌の 8082 は触らない。）

## 4. llama-swap を立てる（本人、別の PowerShell 窓で開いたままにする）
```powershell
F:\llama_swap\v278\llama-swap.exe --config F:\ai_agent\server\gpu_box\llama-swap.config.ginpu.yaml --listen 127.0.0.1:8090
```
- 127.0.0.1 だけで待つ（外には開かない）。
- この段では、まだ村は llama-swap を使わない（models.json はそのまま）。銀風が呼ばれたら、今まで通り llm_backend が自分で 8081 に立てる。なので 4〜5 はなるべく続けて行う。

## 5. llama-swap だけで確かめる（私）
- `GET http://127.0.0.1:8090/v1/models` に lfm_1b が出る。
- `POST /v1/chat/completions {"model": "lfm_1b", ...}` で日本語の返事が来る（初回は読み込みで少し待つ）。画像つきでも1回。
- `GET /running` に lfm_1b が出る。nvidia-smi で使用量を測り、銀風の **vram_mib**（実測＋少し余裕）を決める。見込みは 5000 前後。
- `POST /api/models/unload/lfm_1b` でおろせて、メモリが戻る。
- ttl（600秒）は、手順7の後の観察で確かめる。

## 6. つなぎ替える（私）
1. 控えを取る: `llm_backend.py.bak_20261201`、`models.json.bak_20261201`。
2. `gpu_box\llm_backend.after.py` を `llm_backend.py` に写す。
3. models.json の `backends.lfm_1b` を次のように変える（今のキーは消さずに残す）:
   ```json
   "type": "llama_swap",
   "url": "http://127.0.0.1:8090",
   "swap_model": "lfm_1b",
   "vram_mib": <手順5の実測>
   ```
4. 確かめ: `python llm_backend.py status --name=lfm_1b`、`python llm_backend.py test --name=lfm_1b`（画像つきでも1回）。
5. `llm_backend.log` に「llama-swap で失敗」が出ていないこと。

**戻し方**: models.json の `backends.lfm_1b.type` を `"llama_server"`、`url` を `"http://127.0.0.1:8081"` に戻す（再起動は要らない。次の呼び出しから効く）。それでも変なら `llm_backend.py.bak_20261201` を戻す。llama-swap の窓は閉じてよい。

## 7. 観察（数日）
- 村のジョブで銀風が普通に答えるか。ttl で10分後におろされるか。
- `gpu_box\gpu_lock.log` に長い待ち（shared_waited）が出ていないか。
- llama-swap の窓を閉じたままだと、銀風は ollama_model（元の LFM2.5-1.2B-JP）で頼み直す。困るならログオン時に立てる係（la_logon_start.py）に足す。これは観察の後で決める。

## 8. 次の段（観察の後）
- 巌を config に足す（下書き `llama-swap.config.draft.yaml` の granite）。vram_mib は 12100 前後。group は「1度に1つ」なので、銀風と巌は入れ替わりになる。
- 両方移ったら、llm_backend の自前の起動・停止（PID・owner ファイル、atexit）を外す。
- tool_layer の重い道具（gpu_mib を書いた物）を gpu_lock.exclusive に入れる。

---

## Ollama の頭が乗ったまま巌を呼ぶとあふれる件（案）

起きること: llama-swap は Ollama を見えない。Ollama に qwen3:14b（約9GB）が乗ったまま巌（約12GB、-ngl 99 で全部 GPU）を立てると、メモリが足りずに巌が落ちる。今の llm_backend でも同じことが起きうる。

案（llm_backend.after.py に入れてある）:
- models.json の頭に `vram_mib` を書く。
- llama-swap の頭を呼ぶ時、**まだ乗っていなくて、空きが vram_mib に足りない時だけ**、順番を exclusive で取り、Ollama の頭を大きい順におろしてから立てる。足りたらそこで止める（要らない頭まではおろさない）。
- 乗った後の呼び出しや、空きが足りている時は、ふつうの順番（shared）で頼むだけ。
- llama-swap の頭どうしの入れ替えは llama-swap に任せる（Ollama の頭だけをおろす）。

逆向き（巌が乗っている時に Ollama の頭が呼ばれる）は、Ollama が自分で一部を CPU に回すので、落ちずに遅くなるだけ。今回は手を入れない。困ったら同じ形で「Ollama の頭を立てる前に llama-swap の頭をおろす」を足せる。

**本人の了承済み（2026-11-30）。** 申し送りの「Ollama は Ollama 自身に任せる」とは少しぶつかる（Ollama の頭をこちらからおろすため）。ただし、おろすのは「llama-swap の頭を立てるのに足りない時」だけで、Ollama の出し入れの仕組みそのものには触らない。
