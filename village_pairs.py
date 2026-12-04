"""
village_pairs.py — 面倒見ペア定義（中央ストア）

仕様:
  自立(8B+)が対象(1-4B)を1対1で担当。
  - 先導: 板の多段手順は senior が先行・代理投稿
  - 肩代わり: junior が無効出力→ senior が代替
  - 見守り: 問題があれば pair_task.log に記録

tier 参照:
  自立   8B+  → senior 候補
  準自立 7B   → 単独可
  対象   1-4B → junior 候補（要ペア）
"""

PAIRS = [
    # ── 稼働予定（free_memo ですでに同時間帯に動く組）──
    {
        "senior_id":    "qwen3",
        "senior_name":  "理明",
        "senior_model": "qwen3:14b",
        "junior_id":    "router",
        "junior_name":  "翠風",
        "junior_model": "qwen2.5:3b",
        "cat":          "f03",
    },
    {
        "senior_id":    "llama3_1",
        "senior_name":  "愛慧",
        "senior_model": "llama3.1:8b",
        "junior_id":    "llama3_2",
        "junior_name":  "蒼電",
        "junior_model": "llama3.2:3b",
        "cat":          "f11",
    },
    {
        "senior_id":    "lfm_8b",
        "senior_name":  "否問",
        "senior_model": "hf.co/LiquidAI/LFM2.5-8B-A1B-GGUF:Q4_K_M",
        "junior_id":    "gemma3",
        "junior_name":  "磐礎",
        "junior_model": "gemma3:4b",
        "cat":          "f03",
    },
    # ── 2026-11-25 ペア交換（本人決定。指示: mura-kyozai/instructions/2026-11-25-shobo-team-and-pair-swap.md）──
    # 新しい組: 神楽→銀風、錬閃→青空。 解消した組（神楽→青空、錬閃→銀風）は RETIRED_PAIRS に残す（ペアメモは消さず閉じて残す）。
    # 銀風の頭は models.json の backends で VL-3B に回る（呼び出し側は今までのモデル名のまま）。
    {
        "senior_id":    "swallow",
        "senior_name":  "神楽",
        "senior_model": "hf.co/mmnga/Llama-3.1-Swallow-8B-Instruct-v0.5-gguf:latest",
        "junior_id":    "lfm_1b",
        "junior_name":  "銀風",
        "junior_model": "hf.co/LiquidAI/LFM2.5-1.2B-JP-GGUF:Q8_0",
        "cat":          "f11",
    },
    {
        "senior_id":    "qwen_coder_14b",
        "senior_name":  "錬閃",
        "senior_model": "qwen2.5-coder:14b",
        "junior_id":    "lfm_jp",
        "junior_name":  "青空",
        "junior_model": "qwen2.5-coder:3b",
        "cat":          "f11",
    },
]

# 解消した組（2026-11-25まで）。ペアメモは消さず、閉じて残す（pair_memo.py close-retired）。
RETIRED_PAIRS = [("神楽", "青空"), ("錬閃", "銀風")]
