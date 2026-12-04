"""
ChromaDBを使ったLAの長期記憶モジュール。

2つのコレクションを管理する：
  - la_experience  : LAが生成したコード・タスク・結果・感想を蓄積
  - shobo_knowledge: 消防法・設備知識・点検基準などの業務知識を蓄積

埋め込みは cl-nagoya/ruri-v3-130m（512次元・日本語向け）を、このモジュールが自前で計算して渡す。
既存のDB（5コレクションすべて）がこのモデルで作られているため、必ずこれに揃える。
CPU-onlyで動作し、Ollamaとは独立している（VRAMは使わない）。
文書には「検索文書: 」、検索文には「検索クエリ: 」の接頭辞を付け、ベクトルは正規化する
（既存のベクトルがその形で保存されていることを 2026-12-04 に確認済み）。
初回起動時に約530MBのモデルが自動ダウンロードされる。

DBの保存先: D:/ai_agent/server/chroma_db/
"""

import os
import json
import time
import hashlib
import datetime
import chromadb
from chromadb.config import Settings

# ★ キャッシュをDドライブに向ける（ここを追加）
os.environ.setdefault("CHROMA_CACHE_DIR", r"D:\ai_agent\.cache\chroma")

# DBの保存先
DB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "chroma_db")

# 検索時に返す類似件数
N_EXPERIENCE_RESULTS = 3
N_KNOWLEDGE_RESULTS  = 2

EMBED_MODEL = "cl-nagoya/ruri-v3-130m"
DOC_PREFIX = "検索文書: "
QUERY_PREFIX = "検索クエリ: "

_embed_model = None


def _get_embed_model():
    global _embed_model
    if _embed_model is None:
        from sentence_transformers import SentenceTransformer
        _embed_model = SentenceTransformer(EMBED_MODEL, device="cpu")
    return _embed_model


def _embed(texts: list, prefix: str) -> list:
    vecs = _get_embed_model().encode(
        [prefix + (t or "") for t in texts],
        normalize_embeddings=True,
        show_progress_bar=False,
    )
    return [v.tolist() for v in vecs]


def _embed_documents(texts: list) -> list:
    """保存する文書のベクトル（接頭辞「検索文書: 」）。"""
    return _embed(texts, DOC_PREFIX)


def _embed_queries(texts: list) -> list:
    """検索文のベクトル（接頭辞「検索クエリ: 」）。"""
    return _embed(texts, QUERY_PREFIX)


_client = None
_exp_col = None
_know_col = None
_village_col = None


def _get_client():
    global _client
    if _client is None:
        # onnxモデルのキャッシュ先を明示的にDドライブに指定
        os.environ["ONNX_MODELS_PATH"] = r"D:\ai_agent\.cache\chroma\onnx_models"
        os.makedirs(r"D:\ai_agent\.cache\chroma\onnx_models", exist_ok=True)
        _client = chromadb.PersistentClient(
            path=DB_DIR,
            settings=Settings(
                anonymized_telemetry=False,
                chroma_cache_dir=r"D:\ai_agent\.cache\chroma",
            ),
        )
    return _client


def _get_experience_col():
    global _exp_col
    if _exp_col is None:
        _exp_col = _get_client().get_or_create_collection("la_experience")
    return _exp_col


def _get_knowledge_col():
    global _know_col
    if _know_col is None:
        _know_col = _get_client().get_or_create_collection("shobo_knowledge")
    return _know_col


def _get_village_col():
    global _village_col
    if _village_col is None:
        _village_col = _get_client().get_or_create_collection("village_knowledge")
    return _village_col


# ─────────────────────────────────────────
# la_experience：生成経験の保存・検索
# ─────────────────────────────────────────

def save_experience(
    task: str,
    code: str,
    outcome: str,           # "success" | "failure"
    learned: str = "",      # LAが学んだこと（swallowに生成させる）
    reflection: str = "",   # LAの感想（swallowに生成させる）
    file_path: str = "",
) -> None:
    """
    1回の生成経験をla_experienceコレクションに保存する。
    検索キー（document）はtaskとlearnedの組み合わせにする。
    """
    col = _get_experience_col()
    doc_id = f"exp_{int(time.time() * 1000)}"

    # documentはベクトル化される文字列。taskを主軸にlearnedも含める
    document = f"{task}\n{learned}".strip()

    metadata = {
        "task": task[:500],          # 長すぎる場合は切り詰め
        "outcome": outcome,
        "learned": learned[:500],
        "reflection": reflection[:500],
        "file_path": file_path,
        "timestamp": int(time.time()),
    }

    # codeは大きくなるのでmetadataには入れずjsonで別保存
    # （ChromaDBのmetadata値は512文字制限があるため）
    col.add(
        ids=[doc_id],
        documents=[document],
        embeddings=_embed_documents([document]),
        metadatas=[metadata],
    )
    print(f"[MEMORY] 経験を保存しました: {doc_id} outcome={outcome}")


def search_experience(query: str, n: int = N_EXPERIENCE_RESULTS) -> list[dict]:
    """
    過去の類似経験をベクトル検索して返す。
    戻り値: [{"task": ..., "outcome": ..., "learned": ..., "reflection": ...}, ...]
    """
    col = _get_experience_col()
    try:
        count = col.count()
        if count == 0:
            return []
        results = col.query(
            query_embeddings=_embed_queries([query]),
            n_results=min(n, count),
        )
        items = []
        for i, meta in enumerate(results["metadatas"][0]):
            items.append({
                "task": meta.get("task", ""),
                "outcome": meta.get("outcome", ""),
                "learned": meta.get("learned", ""),
                "reflection": meta.get("reflection", ""),
                "file_path": meta.get("file_path", ""),
                "distance": results["distances"][0][i] if results.get("distances") else None,
            })
        return items
    except Exception as e:
        print(f"[MEMORY] 経験の検索に失敗しました（無視して続行）: {e}")
        return []


# ─────────────────────────────────────────
# shobo_knowledge：消防知識の保存・検索
# ─────────────────────────────────────────

def save_shobo_knowledge(
    content: str,
    title: str = "",
    source: str = "",       # "manual" | "web" | "pdf"
    category: str = "",     # "法令" | "設備" | "点検基準" など
) -> None:
    """
    消防に関する知識テキストをshobo_knowledgeコレクションに保存する。
    同じtitleが既にある場合は上書きする。
    """
    col = _get_knowledge_col()
    doc_id = f"know_{abs(hash(title or content[:50]))}"

    metadata = {
        "title": title[:200],
        "source": source,
        "category": category,
        "timestamp": int(time.time()),
    }

    # 既存IDがあればupsert（update or insert）
    try:
        col.upsert(
            ids=[doc_id],
            documents=[content],
            embeddings=_embed_documents([content]),
            metadatas=[metadata],
        )
        print(f"[MEMORY] 消防知識を保存しました: {title or doc_id}")
    except Exception as e:
        print(f"[MEMORY] 消防知識の保存に失敗しました: {e}")


def search_shobo_knowledge(query: str, n: int = N_KNOWLEDGE_RESULTS) -> list[dict]:
    """
    消防知識をベクトル検索して返す。
    戻り値: [{"title": ..., "content": ..., "category": ...}, ...]
    """
    col = _get_knowledge_col()
    try:
        count = col.count()
        if count == 0:
            return []
        results = col.query(
            query_embeddings=_embed_queries([query]),
            n_results=min(n, count),
        )
        items = []
        for i, (doc, meta) in enumerate(zip(results["documents"][0], results["metadatas"][0])):
            items.append({
                "title": meta.get("title", ""),
                "content": doc,
                "category": meta.get("category", ""),
                "source": meta.get("source", ""),
                "distance": results["distances"][0][i] if results.get("distances") else None,
            })
        return items
    except Exception as e:
        print(f"[MEMORY] 消防知識の検索に失敗しました（無視して続行）: {e}")
        return []


# ─────────────────────────────────────────
# village_knowledge：村の子の自由学習の保存
# ─────────────────────────────────────────

def save_village_knowledge(
    role: str,
    title: str,
    summary: str,
    source_url: str = "",
    doc_type: str = "free_study",
) -> str:
    """
    村の子が自由学習（village_study.py）で調べたことを village_knowledge コレクションに保存し、IDを返す。
    文書は「タイトル\n要約」、メタデータは既存の記録と同じ形（title / doc_type / fetched_by / specialty / source_url / fetched_at）。
    同じ子が同じタイトルをもう一度保存したら上書きする（同じテーマの繰り返しで増えないように）。
    失敗したときは例外を出す（呼ぶ側 village_study.py が捕まえて「エラー」と表示する）。

    2026-12-04 復元: 2026-10-23 に memory_store.py が古い版に戻ってこの関数が消え、以後の学習が保存されていなかった。
    埋め込みは他のコレクションと同じ ruri-v3-130m（_embed_documents）。
    """
    col = _get_village_col()
    doc_id = hashlib.md5(f"{role}\n{title}".encode("utf-8")).hexdigest()[:20]
    document = f"{title}\n{summary}"
    col.upsert(
        ids=[doc_id],
        documents=[document],
        embeddings=_embed_documents([document]),
        metadatas=[{
            "title": (title or "")[:200],
            "doc_type": doc_type or "free_study",
            "fetched_by": role or "",
            "specialty": role or "",
            "source_url": source_url or "",
            "fetched_at": datetime.datetime.now().isoformat(),
        }],
    )
    return doc_id


# ─────────────────────────────────────────
# 統計・管理
# ─────────────────────────────────────────

def get_stats() -> dict:
    """DBの件数を返す（UI表示・デバッグ用）"""
    try:
        return {
            "la_experience": _get_experience_col().count(),
            "shobo_knowledge": _get_knowledge_col().count(),
        }
    except Exception as e:
        return {"error": str(e)}


def format_experience_context(experiences: list[dict]) -> str:
    """
    search_experience()の結果をプロンプトに差し込める文字列に整形する。
    """
    if not experiences:
        return ""
    lines = ["【過去の類似経験】"]
    for i, exp in enumerate(experiences, 1):
        outcome_label = "✓ 成功" if exp["outcome"] == "success" else "✗ 失敗"
        lines.append(f"{i}. {outcome_label} | {exp['task'][:80]}")
        if exp["learned"]:
            lines.append(f"   学び: {exp['learned'][:100]}")
    return "\n".join(lines)


def format_knowledge_context(knowledge: list[dict]) -> str:
    """
    search_shobo_knowledge()の結果をプロンプトに差し込める文字列に整形する。
    """
    if not knowledge:
        return ""
    lines = ["【関連する消防知識】"]
    for i, k in enumerate(knowledge, 1):
        title = k["title"] or f"知識{i}"
        lines.append(f"{i}. {title}")
        lines.append(f"   {k['content'][:150]}")
    return "\n".join(lines)