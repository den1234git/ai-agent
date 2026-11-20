"""
Tavily Web検索APIのラッパー。

TAVILY_API_KEY は .env に設定し、app.py起動時の load_dotenv() で
環境変数に読み込まれている前提（.env の場所・作り方は .env.example 参照）。
キー未設定の場合は available=False を返し、呼び出し側（router.py の
run_web_search）が「検索機能が未設定です」という案内をユーザーに
返せるようにする（例外を投げてルーティング全体を落とさない）。
"""
import os
import json
import time
import datetime
import requests

TAVILY_API_URL = "https://api.tavily.com/search"
TAVILY_TIMEOUT = 15

# 1日の呼び出し上限（無料枠は月1000回。30回/日なら月900回で収まる）。
# 勉強ジョブ・LAのチャット・今後の研究ジョブなど、このファイルを通る呼び出しを全部まとめて数える。
DAILY_LIMIT = int(os.environ.get("TAVILY_DAILY_LIMIT", "30"))
_DIR = os.path.dirname(os.path.abspath(__file__))
USAGE_PATH = os.environ.get("TAVILY_USAGE_PATH", os.path.join(_DIR, "tavily_usage.json"))
_LOCK_PATH = USAGE_PATH + ".lock"


def _lock() -> bool:
    """別プロセス（デーモンのジョブと uvicorn）が同時に数えても重ならないよう、ロックファイルで1本ずつにする。"""
    for _ in range(50):
        try:
            os.close(os.open(_LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(_LOCK_PATH) > 30:   # 落ちたプロセスの残骸は外す
                    os.remove(_LOCK_PATH)
                    continue
            except OSError:
                pass
            time.sleep(0.1)
    return False


def _unlock() -> None:
    try:
        os.remove(_LOCK_PATH)
    except OSError:
        pass


def _load_usage() -> dict:
    try:
        with open(USAGE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def take_quota() -> bool:
    """今日の枠が残っていれば1回分を使って True。尽きていれば False（API は呼ばない）。"""
    if not _lock():
        return False          # 数えられないときは呼ばない側に倒す（枠を守るのが優先）
    try:
        usage = _load_usage()
        today = datetime.date.today().isoformat()
        days = usage.setdefault("days", {})
        if days.get(today, 0) >= DAILY_LIMIT:
            return False
        days[today] = days.get(today, 0) + 1
        for d in sorted(days)[:-62]:                 # 2か月より前は畳む
            del days[d]
        tmp = USAGE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(usage, f, ensure_ascii=False, indent=1)
        os.replace(tmp, USAGE_PATH)
        return True
    finally:
        _unlock()


def usage_status() -> dict:
    """今日・今月の使用回数（見回り用）。"""
    days = _load_usage().get("days", {})
    today = datetime.date.today()
    month = today.strftime("%Y-%m")
    return {"today": days.get(today.isoformat(), 0), "limit": DAILY_LIMIT,
            "month": sum(n for d, n in days.items() if d.startswith(month))}


def tavily_search(query: str, max_results: int = 5) -> dict:
    """
    Tavily APIで検索を実行する。

    戻り値:
      {
        "available": bool,       # APIキーが設定されているか
        "error": str | None,     # 失敗時のエラー内容（available=Trueでも起きうる：通信失敗等）
        "answer": str | None,    # Tavilyが生成した簡潔な回答（include_answer=True時）
        "results": [
          {"title": str, "url": str, "content": str}, ...
        ],
      }
    """
    api_key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not api_key:
        return {
            "available": False,
            "error": "TAVILY_API_KEYが設定されていません。.envを確認してください。",
            "answer": None,
            "results": [],
        }

    if not take_quota():
        print(f"[WEB_SEARCH] 本日の上限（{DAILY_LIMIT}回）に達したので Tavily を呼びませんでした")
        return {
            "available": True,
            "error": f"本日のWeb検索の上限（{DAILY_LIMIT}回）に達しました。明日また使えます。",
            "answer": None,
            "results": [],
        }

    try:
        resp = requests.post(
            TAVILY_API_URL,
            json={
                "api_key": api_key,
                "query": query,
                "search_depth": "basic",
                "include_answer": True,
                "max_results": max_results,
            },
            timeout=TAVILY_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.exceptions.RequestException as e:
        print(f"[WEB_SEARCH] Tavily API呼び出しに失敗しました: {e}")
        return {
            "available": True,
            "error": f"Web検索に失敗しました: {e}",
            "answer": None,
            "results": [],
        }
    except Exception as e:
        print(f"[WEB_SEARCH] 予期しないエラー: {e}")
        return {
            "available": True,
            "error": f"Web検索中に予期しないエラーが発生しました: {e}",
            "answer": None,
            "results": [],
        }

    results = [
        {
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "content": r.get("content", ""),
        }
        for r in data.get("results", [])
    ]

    return {
        "available": True,
        "error": None,
        "answer": data.get("answer"),
        "results": results,
    }
