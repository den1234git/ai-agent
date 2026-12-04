"""
village_memory.py — 村メンバー個別記憶の読み書き

保存先: data/village_memory/<role>.json
例:    data/village_memory/granite.json

構造:
{
  "about_user": ["プログラマー", "LAというElectronアプリを作っている"],
  "topics":     ["DeepSeek-R1の名前を検討中"],
  "last_chat":  "2026-11-23"
}
"""

import json
import os
import datetime

_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "village_memory")


def _path(role: str) -> str:
    os.makedirs(_DIR, exist_ok=True)
    return os.path.join(_DIR, f"{role}.json")


def load(role: str) -> dict:
    try:
        with open(_path(role), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"about_user": [], "topics": [], "last_chat": ""}


def save(role: str, mem: dict):
    mem["last_chat"] = datetime.datetime.now().strftime("%Y-%m-%d")
    with open(_path(role), "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=2)


def to_prompt(mem: dict) -> str:
    """記憶をpromptに差し込む文字列に変換"""
    lines = []
    if mem.get("about_user"):
        lines.append("【ユーザーについて知っていること】")
        lines.extend(f"- {x}" for x in mem["about_user"])
    if mem.get("topics"):
        lines.append("【過去に話したこと】")
        lines.extend(f"- {x}" for x in mem["topics"][-5:])  # 直近5件
    if mem.get("last_chat"):
        lines.append(f"【前回の会話】{mem['last_chat']}")
    return "\n".join(lines)


def add_topic(role: str, topic: str):
    """話題を1件追加して保存"""
    mem = load(role)
    if topic not in mem["topics"]:
        mem["topics"].append(topic)
    save(role, mem)


def add_user_fact(role: str, fact: str):
    """ユーザーに関する事実を追加して保存"""
    mem = load(role)
    if fact not in mem["about_user"]:
        mem["about_user"].append(fact)
    save(role, mem)
