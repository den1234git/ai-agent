"""
jishin_precursor.py — 前震モニタリング・事前予測モジュール
=============================================================
工程:
  ① 気象庁APIから最新地震リストを取得
  ② 日本の主要地域ごとに過去48hの活動量を集計
  ③ 蓄積ログと比較してベースラインとの乖離を計算
  ④ LAが「この地域でM5以上が今後24h以内に起きる確率」を予測
  ⑤ precursor_ledger.jsonl に記録

注: 開始直後はベースラインが薄い。2〜3週間蓄積すると比較精度が上がる。
"""
from __future__ import annotations

import os
import json
import math
import datetime
import statistics
import concurrent.futures
from pathlib import Path

import requests
try:                                    # モデル呼び出しの入口（銀風のVL化 2026-11-25）。無くても従来どおり動く
    from llm_backend import post as _llm_post
except Exception:
    _llm_post = requests.post

import yosou_calib

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")

LEDGER_PATH = os.environ.get(
    "PRECURSOR_LEDGER",
    r"C:\Users\USER\workspace\yosouya\jishin_precursor_ledger.jsonl"
)

JMA_LIST_URL = "https://www.jma.go.jp/bosai/quake/data/list.json"

# NOAA宇宙天気API
NOAA_KP_URL     = "https://services.swpc.noaa.gov/json/planetary_k_index_1m.json"
NOAA_IMF_URL    = "https://services.swpc.noaa.gov/json/rtsw/rtsw_mag_1m.json"
NOAA_XRAY_URL   = "https://services.swpc.noaa.gov/json/goes/primary/xrays-1-day.json"
NOAA_SCALES_URL = "https://services.swpc.noaa.gov/products/noaa-scales.json"

# USGS地震API（日本周辺のM5以上照合用）
USGS_QUAKE_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"

# ── 地域定義（緯度・経度の矩形） ────────────────────────────────
REGIONS = {
    "北海道":   {"lat": (42.0, 46.0), "lon": (139.0, 146.0)},
    "東北":     {"lat": (37.0, 42.0), "lon": (139.0, 142.0)},
    "関東":     {"lat": (34.5, 37.0), "lon": (138.5, 141.5)},
    "東海":     {"lat": (33.5, 36.0), "lon": (136.0, 139.5)},
    "北陸":     {"lat": (35.5, 38.0), "lon": (135.5, 138.5)},
    "近畿":     {"lat": (33.0, 35.5), "lon": (134.0, 137.0)},
    "中国四国": {"lat": (32.0, 35.0), "lon": (130.0, 135.0)},
    "九州":     {"lat": (30.0, 34.0), "lon": (129.0, 132.5)},
    "沖縄":     {"lat": (24.0, 28.0), "lon": (122.0, 130.0)},
}

# 2026-11-12: 同じモデル・同じプロンプトだと全員ほぼ同じ数字になるので、モデルと「見方」をばらした。
# deepseek-r1:32b は 10回中10回 回答が取れていなかったので外した（戻すなら model を書き換えるだけ）。
# モデルが呼べなかったときは FALLBACK_MODEL で1回だけやり直す。
DEFAULT_MEMBERS = [
    {"kote": "[震]巌",   "model": "llama3.1:8b", "temp": 0.2,
     "lens": "統計屋。M5以上はめったに起きない前提から出発し、材料が強いときだけ上げる。"},
    {"kote": "[震]理明", "model": "gemma3:4b", "temp": 0.3,
     "lens": "活動量が通常の何倍かを最も重く見る。"},
    {"kote": "[震]否問", "model": "hf.co/mmnga/Llama-3.1-Swallow-8B-Instruct-v0.5-gguf:latest", "temp": 0.4,
     "lens": "疑い役。活動が多くても本震につながらない例の方が多いと考え、根拠が弱ければ低く出す。"},
    {"kote": "[震]夕凪", "model": "sougoshitsumon:latest", "temp": 0.5,
     "lens": "M3以上・M4以上がまとまって出ている地域だけを重く見る。小さい地震の数は軽く見る。"},
    {"kote": "[震]神楽", "model": "qwen2.5:3b", "temp": 0.4,
     "lens": "電磁気・宇宙天気の乱れを重く見る。乱れが無ければ全地域を低めにする。"},
    {"kote": "[震]銀風", "model": "llama3.2:3b", "temp": 0.6,
     "lens": "地域ごとの差をはっきり付ける役。全地域に同じ数字を並べない。"},
]

FALLBACK_MODEL = "gemma3:4b"

# 式の村人（AIが式に勝てているかを台帳で比べるための比較相手）
FORMULA_BASE = "[式]基準率"   # 過去の発生率だけで出す
FORMULA_ACT  = "[式]活動比"   # 基準率 × 活動量の倍率
FORMULA_KOTES = (FORMULA_BASE, FORMULA_ACT)

# 基準率の出発点。「1地域・24時間でM5以上が起きる割合」を約3%と置いた粗い仮の値。
# 採点済みの実績が貯まるほど実績側に寄るので、ここは最初の足場でしかない。
PRIOR_RATE = 0.03
PRIOR_N    = 30   # 上の仮の値を「30地域日ぶんの実績」と同じ重さで扱う

_SYSTEM_PRECURSOR = """\
あなたは地震の専門家です。与えられた地域別の地震活動データを分析し、
今後24時間以内にその地域でM5以上の地震が発生する確率を推定してください。

以下の形式のみで回答してください（余計な説明不要）。9地域すべてについて1行ずつ:

地域名: XX%

考え方:
- 1つの地域で24時間以内にM5以上が起きるのは、普段はまれな出来事である
- 通常より地震活動が活発な地域は確率が上がる（前震の可能性）
- M3以上が短時間に複数発生している地域は注意
- 数字は自分で決めること。切りのいい数字を並べるだけにしない
"""


# ── 電磁気・宇宙天気データ取得 ──────────────────────────────────

import re


def fetch_geomagnetic() -> dict:
    """
    NOAA 惑星Kp指数を取得（過去3時間平均・最大値）。
    Kp≥5で地磁気嵐、Kp≥7で大規模嵐。
    """
    try:
        r = requests.get(NOAA_KP_URL, timeout=10)
        data = r.json()
        # 末尾3時間分（1分値 → 180件）
        recent = [d for d in data if d.get("kp") is not None][-180:]
        if not recent:
            return {"ok": False, "reason": "データなし"}
        def _kp_float(v) -> float:
            # "5P" "3o" "4-" など記号混じり → 数値部分だけ取り出す
            return float(re.sub(r"[^0-9.]", "", str(v)) or "0")
        kp_vals = [_kp_float(d["kp"]) for d in recent]
        kp_avg  = round(sum(kp_vals) / len(kp_vals), 2)
        kp_max  = round(max(kp_vals), 2)
        level   = "STORM" if kp_max >= 5 else "ACTIVE" if kp_max >= 3 else "QUIET"
        return {
            "ok": True,
            "kp_avg_3h": kp_avg,
            "kp_max_3h": kp_max,
            "level": level,
            "latest_time": recent[-1].get("time_tag", ""),
        }
    except Exception as e:
        return {"ok": False, "reason": str(e)}


def fetch_imf() -> dict:
    """
    NOAA リアルタイム太陽風磁場（IMF）を取得。
    Bz南向き（負値）が強いほど地磁気活動が活発。
    """
    try:
        r = requests.get(NOAA_IMF_URL, timeout=10)
        data = r.json()
        # 末尾1時間分（1分値 → 60件）
        recent = [d for d in data
                  if d.get("bz_gsm") is not None and d.get("bt") is not None][-60:]
        if not recent:
            return {"ok": False, "reason": "データなし"}
        bz_vals = [float(d["bz_gsm"]) for d in recent]
        bt_vals = [float(d["bt"])     for d in recent]
        bz_avg  = round(sum(bz_vals) / len(bz_vals), 2)
        bt_avg  = round(sum(bt_vals) / len(bt_vals), 2)
        bz_min  = round(min(bz_vals), 2)
        level   = "STORM" if bz_min <= -10 else "ACTIVE" if bz_min <= -5 else "QUIET"
        return {
            "ok": True,
            "bz_gsm_avg_1h": bz_avg,
            "bz_gsm_min_1h": bz_min,
            "bt_avg_1h": bt_avg,
            "level": level,
            "latest_time": recent[-1].get("time_tag", ""),
        }
    except Exception as e:
        return {"ok": False, "reason": str(e)}


def fetch_xray() -> dict:
    """
    NOAA GOES衛星X線フラックスを取得（電離層擾乱の指標）。
    0.1-0.8nm帯域: C1=1e-6, M1=1e-5, X1=1e-4
    """
    try:
        r = requests.get(NOAA_XRAY_URL, timeout=10)
        data = r.json()
        # 0.1-0.8nm帯のみ（電離層影響が大きい帯域）
        band = [d for d in data if d.get("energy") == "0.1-0.8nm"][-60:]
        if not band:
            return {"ok": False, "reason": "データなし"}
        flux_vals = [float(d["flux"]) for d in band if d.get("flux") is not None]
        if not flux_vals:
            return {"ok": False, "reason": "フラックスデータなし"}
        flux_max = max(flux_vals)
        # フレアクラス判定
        if flux_max >= 1e-4:
            flare_class = "X"
        elif flux_max >= 1e-5:
            flare_class = "M"
        elif flux_max >= 1e-6:
            flare_class = "C"
        elif flux_max >= 1e-7:
            flare_class = "B"
        else:
            flare_class = "A"
        return {
            "ok": True,
            "flux_max_1h": flux_max,
            "flare_class": flare_class,
            "level": "ACTIVE" if flare_class in ("M", "X") else "QUIET",
            "latest_time": band[-1].get("time_tag", ""),
        }
    except Exception as e:
        return {"ok": False, "reason": str(e)}


def fetch_ionosphere_r() -> dict:
    """
    NOAA宇宙天気スケールのRスケール（電波障害 = 電離層擾乱）を取得。
    R0=なし, R1〜R2=軽度, R3〜R5=重度
    """
    try:
        r = requests.get(NOAA_SCALES_URL, timeout=10)
        data = r.json()
        # キー "0" が現在, "-1"〜"-27" が過去27日
        current = data.get("0", {})
        r_scale = current.get("R", {})
        s_scale = current.get("S", {})
        g_scale = current.get("G", {})
        r_val = int(r_scale.get("Scale", 0) or 0)
        level = "ACTIVE" if r_val >= 2 else "QUIET"
        return {
            "ok": True,
            "R": r_val,          # 電波障害 (電離層擾乱)
            "S": int(s_scale.get("Scale", 0) or 0),  # 太陽放射線嵐
            "G": int(g_scale.get("Scale", 0) or 0),  # 地磁気嵐 (Gスケール)
            "level": level,
            "timestamp": current.get("DateStamp", "") + " " + current.get("TimeStamp", ""),
        }
    except Exception as e:
        return {"ok": False, "reason": str(e)}


# ── 前震モニタリング答え合わせ ──────────────────────────────────

def resolve_precursor_past(days_back: int = 7) -> dict:
    """
    precursor_ledger.jsonl の resolved=null エントリに対して
    USGS APIから翌24h以内の日本周辺M5以上地震を照合し、resolved を埋める。

    resolved フィールド形式:
      {
        地域名: {"hit": bool, "quakes": [{"mag": float, "place": str, "time": str}]},
        ...
        "resolved_at": "ISO8601",
        "source": "usgs",
      }
    """
    path = Path(LEDGER_PATH)
    if not path.exists():
        return {"ok": False, "error": "台帳が見つかりません"}

    lines = [l.strip() for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    entries = []
    for line in lines:
        try:
            entries.append(json.loads(line))
        except Exception:
            entries.append({"_raw": line})

    cutoff = datetime.date.today() - datetime.timedelta(days=1)  # 昨日以前のみ
    targets = [
        e for e in entries
        if isinstance(e, dict) and "_raw" not in e
        and e.get("resolved") is None
        and e.get("at", "") <= cutoff.isoformat()
    ]

    n_resolved = 0
    n_missing  = 0

    for entry in targets:
        at_str = entry.get("at", "")
        try:
            at_dt = datetime.datetime.fromisoformat(at_str)
        except Exception:
            n_missing += 1
            continue

        # 予測対象: 翌24h以内
        start = at_dt
        end   = at_dt + datetime.timedelta(hours=24)

        try:
            resp = requests.get(USGS_QUAKE_URL, params={
                "format": "geojson",
                "starttime": start.strftime("%Y-%m-%dT%H:%M:%S"),
                "endtime":   end.strftime("%Y-%m-%dT%H:%M:%S"),
                "minmagnitude": 5.0,
                "minlatitude":  24.0, "maxlatitude":  46.0,
                "minlongitude": 122.0, "maxlongitude": 146.0,
            }, timeout=15)
            features = resp.json().get("features", [])
        except Exception:
            n_missing += 1
            continue

        # 地域ごとにヒット判定
        region_resolved: dict[str, dict] = {}
        for region, bbox in REGIONS.items():
            hits = []
            for f in features:
                coords = f.get("geometry", {}).get("coordinates", [])
                if len(coords) < 2:
                    continue
                lon, lat = coords[0], coords[1]
                if (bbox["lat"][0] <= lat <= bbox["lat"][1] and
                        bbox["lon"][0] <= lon <= bbox["lon"][1]):
                    props = f.get("properties", {})
                    hits.append({
                        "mag":   props.get("mag"),
                        "place": props.get("place", ""),
                        "time":  datetime.datetime.utcfromtimestamp(
                            props["time"] / 1000).strftime("%Y-%m-%dT%H:%M:%SZ")
                            if props.get("time") else "",
                    })
            # 予測確率
            pred_prob = entry.get("aggregated_probs", {}).get(region)
            region_resolved[region] = {
                "hit":    len(hits) > 0,
                "quakes": hits,
                "pred_prob": pred_prob,
            }

        entry["resolved"] = {
            **region_resolved,
            "resolved_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "source": "usgs",
        }
        n_resolved += 1

        hit_regions = [r for r, v in region_resolved.items() if v["hit"]]
        print(f"[precursor] resolved: {entry['id']} ヒット地域={hit_regions or 'なし'}")

    # 台帳書き戻し
    updated = []
    for e in entries:
        if isinstance(e, dict) and "_raw" not in e:
            updated.append(json.dumps(e, ensure_ascii=False))
        elif isinstance(e, dict):
            updated.append(e["_raw"])
    path.write_text("\n".join(updated) + "\n", encoding="utf-8")

    print(f"[precursor] resolve_past 完了: 解決={n_resolved} 未確定={n_missing}")
    return {"ok": True, "n_resolved": n_resolved, "n_missing": n_missing}


def precursor_stats(days: int = 30) -> dict:
    """
    ledger から過去N日分の前震モニタリング予測精度を集計。
    resolved済みのみ対象。
    """
    path = Path(LEDGER_PATH)
    if not path.exists():
        return {"ok": False, "error": "台帳が見つかりません"}

    cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                entries.append(json.loads(line))
            except Exception:
                pass

    resolved = [e for e in entries if e.get("resolved") and e.get("date", "") >= cutoff]
    if not resolved:
        return {"ok": True, "n": 0, "regions": {}}

    region_stats: dict[str, dict] = {r: {"n": 0, "hits": 0, "probs": []} for r in REGIONS}

    for e in resolved:
        res = e["resolved"]
        for region in REGIONS:
            rv = res.get(region, {})
            if not isinstance(rv, dict):
                continue
            region_stats[region]["n"] += 1
            if rv.get("hit"):
                region_stats[region]["hits"] += 1
            pred = rv.get("pred_prob")
            if pred is not None:
                region_stats[region]["probs"].append(pred)

    result = {}
    for region, s in region_stats.items():
        if s["n"] == 0:
            continue
        hit_rate = round(s["hits"] / s["n"] * 100, 1)
        avg_pred = round(sum(s["probs"]) / len(s["probs"]), 1) if s["probs"] else None
        # Brier スコア: (pred/100 - outcome)^2 の平均
        brier_scores = []
        for e in resolved:
            rv = e["resolved"].get(region, {})
            if not isinstance(rv, dict):
                continue
            pred = rv.get("pred_prob")
            hit  = rv.get("hit")
            if pred is not None and hit is not None:
                brier_scores.append((pred / 100 - (1 if hit else 0)) ** 2)
        avg_brier = round(sum(brier_scores) / len(brier_scores), 4) if brier_scores else None
        result[region] = {
            "n": s["n"], "hits": s["hits"],
            "hit_rate_pct": hit_rate,
            "avg_pred_prob": avg_pred,
            "avg_brier": avg_brier,  # 低いほど良い（0.0〜1.0）
        }

    return {"ok": True, "n": len(resolved), "regions": result}


def precursor_history(region: str | None = None, days: int = 30) -> dict:
    """
    台帳から過去N日分の確率推移を返す。
    region 指定あり: {series: [{date, at, id, prob, consensus_pct}]}
    region 指定なし: {entries: [{date, at, id, probs, alert_regions}]}
    """
    path = Path(LEDGER_PATH)
    if not path.exists():
        return {"ok": True, "entries": [], "series": []}

    cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except Exception:
            continue
        if e.get("date", "") < cutoff:
            continue
        entries.append(e)

    entries.sort(key=lambda x: x.get("date", ""))

    if region:
        series = []
        for e in entries:
            prob = e.get("aggregated_probs", {}).get(region)
            cons = (e.get("consensus_scores", {}).get(region) or {}).get("consensus_pct")
            series.append({
                "date": e.get("date", ""),
                "at":   e.get("at", ""),
                "id":   e.get("id", ""),
                "prob": prob,
                "consensus_pct": cons,
                "alert": region in e.get("alert_regions", []),
            })
        return {"ok": True, "region": region, "days": days, "series": series}
    else:
        rows = []
        for e in entries:
            rows.append({
                "date":          e.get("date", ""),
                "at":            e.get("at", ""),
                "id":            e.get("id", ""),
                "probs":         e.get("aggregated_probs", {}),
                "alert_regions": e.get("alert_regions", []),
            })
        return {"ok": True, "days": days, "entries": rows}


# ── データ取得・集計 ────────────────────────────────────────────

def _parse_cod(cod: str) -> tuple[float | None, float | None]:
    m = re.match(r"([+-]\d+\.?\d*)([+-]\d+\.?\d*)", cod or "")
    if not m:
        return None, None
    return float(m.group(1)), float(m.group(2))


def fetch_recent_quakes(limit: int = 500) -> list[dict]:
    try:
        r = requests.get(JMA_LIST_URL, timeout=15,
                         headers={"User-Agent": "Mozilla/5.0"})
        items = r.json()
    except Exception:
        return []

    quakes = []
    for item in items[:limit]:
        mag_str = item.get("mag", "")
        if not mag_str:
            continue
        try:
            mag = float(mag_str)
        except ValueError:
            continue
        lat, lon = _parse_cod(item.get("cod", ""))
        quakes.append({
            "eid":  item.get("eid", ""),
            "at":   item.get("at", ""),
            "mag":  mag,
            "lat":  lat,
            "lon":  lon,
            "area": item.get("anm", ""),
            "maxi": item.get("maxi", ""),
        })
    return quakes


def _region_of(lat: float | None, lon: float | None) -> str | None:
    if lat is None or lon is None:
        return None
    for name, bbox in REGIONS.items():
        if bbox["lat"][0] <= lat <= bbox["lat"][1] and bbox["lon"][0] <= lon <= bbox["lon"][1]:
            return name
    return None


def aggregate_activity(quakes: list[dict], hours_back: int = 48, min_mag: float = 2.0) -> dict[str, dict]:
    """
    地域ごとに過去N時間の地震活動を集計。
    戻り値: {地域名: {count_all, count_m3, count_m4, max_mag, quakes}}
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    cutoff = now - datetime.timedelta(hours=hours_back)

    activity: dict[str, dict] = {r: {"count_all": 0, "count_m3": 0, "count_m4": 0,
                                      "max_mag": 0.0, "quakes": []} for r in REGIONS}

    for q in quakes:
        if q["mag"] < min_mag:
            continue
        try:
            at_str = q["at"]
            # 気象庁のat形式: "20261108010400" (UTC+9)
            if len(at_str) == 14 and at_str.isdigit():
                naive = datetime.datetime.strptime(at_str, "%Y%m%d%H%M%S")
                at = naive.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=9)))
            else:
                at = datetime.datetime.fromisoformat(at_str)
        except Exception:
            continue
        if at < cutoff:
            continue

        region = _region_of(q["lat"], q["lon"])
        if region is None:
            continue

        a = activity[region]
        a["count_all"] += 1
        if q["mag"] >= 3.0:
            a["count_m3"] += 1
        if q["mag"] >= 4.0:
            a["count_m4"] += 1
        if q["mag"] > a["max_mag"]:
            a["max_mag"] = q["mag"]
        a["quakes"].append({"at": q["at"], "mag": q["mag"], "area": q["area"]})

    return activity


def load_baseline(days: int = 30) -> dict[str, dict]:
    """
    過去ログからベースライン（地域別の日平均活動量）を計算。
    ログが少ない場合は日本の経験的平均値にフォールバック。
    """
    # 経験的フォールバック（全国平均を地域別に按分した概算）
    fallback = {
        "北海道":   {"daily_avg": 3.0},
        "東北":     {"daily_avg": 5.0},
        "関東":     {"daily_avg": 4.0},
        "東海":     {"daily_avg": 3.5},
        "北陸":     {"daily_avg": 2.0},
        "近畿":     {"daily_avg": 2.0},
        "中国四国": {"daily_avg": 1.5},
        "九州":     {"daily_avg": 3.0},
        "沖縄":     {"daily_avg": 2.5},
    }

    path = Path(LEDGER_PATH)
    if not path.exists():
        return fallback

    cutoff_date = datetime.date.today() - datetime.timedelta(days=days)
    region_counts: dict[str, list[int]] = {r: [] for r in REGIONS}

    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        try:
            rec_date = datetime.date.fromisoformat(rec.get("date", ""))
        except Exception:
            continue
        if rec_date < cutoff_date:
            continue
        for region, data in rec.get("activity_48h", {}).items():
            if region in region_counts:
                # 48h → 1日換算
                region_counts[region].append(data.get("count_all", 0) / 2)

    result = {}
    for region in REGIONS:
        counts = region_counts[region]
        if len(counts) >= 7:
            result[region] = {"daily_avg": round(statistics.mean(counts), 2)}
        else:
            result[region] = fallback.get(region, {"daily_avg": 2.0})

    return result


def compute_anomaly(activity: dict[str, dict], baseline: dict[str, dict]) -> dict[str, dict]:
    """活動量のベースラインとの比（anomaly_ratio）を計算。"""
    result = {}
    for region, act in activity.items():
        base_daily = baseline.get(region, {}).get("daily_avg", 2.0)
        base_48h = base_daily * 2
        ratio = act["count_all"] / base_48h if base_48h > 0 else 1.0
        result[region] = {
            **act,
            "base_48h": round(base_48h, 2),
            "anomaly_ratio": round(ratio, 2),
            "anomaly_level": (
                "HIGH"   if ratio >= 3.0 else
                "MEDIUM" if ratio >= 1.5 else
                "NORMAL" if ratio >= 0.5 else
                "QUIET"
            ),
        }
    return result


# ── 成績・式の村人 ─────────────────────────────────────────────

def _read_resolved_unique() -> list[dict]:
    """採点済みエントリを日付順に返す。同じ日付が複数あれば最後の1件だけ使う（二重記録対策）。"""
    path = Path(LEDGER_PATH)
    if not path.exists():
        return []
    by_date: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except Exception:
            continue
        if isinstance(e.get("resolved"), dict) and e.get("date"):
            by_date[e["date"]] = e
    return [by_date[d] for d in sorted(by_date)]


def _entry_outcomes(e: dict) -> dict[str, int]:
    out = {}
    for region in REGIONS:
        rv = e["resolved"].get(region)
        if isinstance(rv, dict) and rv.get("hit") is not None:
            out[region] = 1 if rv["hit"] else 0
    return out


def _base_rates(past: list[dict]) -> dict[str, float]:
    """
    過去の採点済みエントリから地域別の基準率（0〜1）を出す。
    全地域まとめた発生率を PRIOR_RATE でならし、地域別はそこへ寄せる。
    """
    tot_n = tot_h = 0
    reg_n = {r: 0 for r in REGIONS}
    reg_h = {r: 0 for r in REGIONS}
    for e in past:
        for region, o in _entry_outcomes(e).items():
            tot_n += 1
            tot_h += o
            reg_n[region] += 1
            reg_h[region] += o
    pooled = (tot_h + PRIOR_RATE * PRIOR_N) / (tot_n + PRIOR_N)
    return {r: (reg_h[r] + pooled * 10) / (reg_n[r] + 10) for r in REGIONS}


def _formula_probs(base: dict[str, float], activity: dict[str, dict]) -> dict[str, dict]:
    """式の村人2人ぶんの確率（%）。activity は地域別の anomaly_ratio を含む dict。"""
    p_base = {r: round(base[r] * 100, 1) for r in REGIONS}
    p_act = {}
    for r in REGIONS:
        ratio = (activity.get(r) or {}).get("anomaly_ratio", 1.0) or 1.0
        ratio = min(5.0, max(0.5, float(ratio)))
        p_act[r] = round(min(0.5, base[r] * ratio) * 100, 1)
    return {FORMULA_BASE: p_base, FORMULA_ACT: p_act}


def _entry_member_probs(e: dict, model_of: dict[str, str], past: list[dict]) -> dict[str, dict]:
    """
    1エントリ分の {kote: {地域: 確率%}}。
    - いまの村人と同じモデルで答えた記録だけ拾う（モデルを替えたら成績は取り直し）
    - 式の村人は、記録があればそれを、無ければ「その時点までの実績」から復元する
    """
    out: dict[str, dict] = {}
    for mr in e.get("member_results", []):
        kt = mr.get("kote")
        if not (mr.get("ok") and mr.get("probs")):
            continue
        if kt in FORMULA_KOTES:
            out[kt] = mr["probs"]
        elif kt in model_of and mr.get("model") == model_of[kt]:
            out[kt] = mr["probs"]
    if not all(k in out for k in FORMULA_KOTES):
        for kt, probs in _formula_probs(_base_rates(past), e.get("activity_48h") or {}).items():
            out.setdefault(kt, probs)
    return out


def _history(members: list[dict]) -> dict:
    """
    台帳から成績・重み・癖の補正量・現在の基準率をまとめて出す。
    """
    model_of = {m["kote"]: m.get("model", "") for m in members}
    kotes = list(model_of) + list(FORMULA_KOTES)
    resolved = _read_resolved_unique()

    samples = []
    per_entry = []
    for i, e in enumerate(resolved):
        outcomes = _entry_outcomes(e)
        mp = _entry_member_probs(e, model_of, resolved[:i])
        per_entry.append((mp, outcomes))
        for kt, probs in mp.items():
            for region, o in outcomes.items():
                if region in probs:
                    samples.append((kt, min(100.0, max(0.0, probs[region])) / 100.0, o))

    table = yosou_calib.member_table(samples)
    weights = yosou_calib.skill_weights(table, kotes)

    # 癖の補正: いまの重みで過去の集計値を作り直し、実際の発生率とのずれを測る（全地域まとめて1つ）
    pairs = []
    for mp, outcomes in per_entry:
        for region, o in outcomes.items():
            vals = {kt: min(100.0, max(0.0, probs[region])) / 100.0
                    for kt, probs in mp.items() if region in probs}
            agg = yosou_calib.weighted_mean(vals, weights)
            if agg is not None:
                pairs.append((agg, o))
    calib = yosou_calib.fit_blend(pairs)

    return {
        "table": table, "weights": weights, "calib": calib,
        "n_days": len(resolved), "n_samples": len(pairs),
        "base_rates": _base_rates(resolved),
    }


def scoreboard(members: list[dict] | None = None) -> str:
    """村人と式の成績表（AIが式に勝てているかを見る）。"""
    h = _history(members or DEFAULT_MEMBERS)
    return yosou_calib.format_scoreboard(
        f"前震モニタリングの成績（採点済み{h['n_days']}日ぶん）", h["table"], h["weights"])


# ── LA予測 ────────────────────────────────────────────────────

def _build_prompt(anomaly: dict[str, dict],
                  geo: dict | None = None,
                  imf: dict | None = None,
                  xray: dict | None = None,
                  iono: dict | None = None) -> str:
    lines = ["【地域別地震活動（過去48時間）】\n"]
    for region, data in anomaly.items():
        level = data["anomaly_level"]
        lines.append(
            f"■ {region}: M2以上={data['count_all']}件 (通常の{data['anomaly_ratio']}倍, {level})"
            + (f" / M3以上={data['count_m3']}件" if data["count_m3"] > 0 else "")
            + (f" / M4以上={data['count_m4']}件" if data["count_m4"] > 0 else "")
            + (f" / 最大M{data['max_mag']}" if data["max_mag"] > 0 else "")
        )

    # 電磁気・宇宙天気データ
    em_lines = []
    if geo and geo.get("ok"):
        em_lines.append(
            f"  地磁気Kp指数: 3h平均={geo['kp_avg_3h']} / 最大={geo['kp_max_3h']} "
            f"[{geo['level']}]"
        )
    if imf and imf.get("ok"):
        em_lines.append(
            f"  IMF Bz(太陽風磁場): 1h平均={imf['bz_gsm_avg_1h']}nT / "
            f"最小={imf['bz_gsm_min_1h']}nT / Bt={imf['bt_avg_1h']}nT "
            f"[{imf['level']}]"
        )
    if xray and xray.get("ok"):
        em_lines.append(
            f"  太陽X線フラックス: 最大={xray['flux_max_1h']:.2e} "
            f"(フレアクラス:{xray['flare_class']}) [{xray['level']}]"
        )
    if iono and iono.get("ok"):
        em_lines.append(
            f"  電離層擾乱(NOAAスケール): R={iono['R']} S={iono['S']} G={iono['G']} [{iono['level']}]"
        )
    if em_lines:
        lines.append("\n【電磁気・宇宙天気（参考情報）】")
        lines.extend(em_lines)
        lines.append("  ※ 地磁気嵐・太陽フレアは電離層・地殻への影響が一部研究で示唆されている")

    lines.append("\n上記の活動状況をもとに、今後24時間以内に各地域でM5以上の地震が起きる確率を推定してください。")
    return "\n".join(lines)


def _generate(model: str, prompt: str, temp: float, timeout: float) -> tuple[str, str]:
    """Ollama に1回投げる。戻り値: (応答テキスト, エラー文)。"""
    try:
        r = _llm_post(OLLAMA_URL, json={
            "model": model,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": temp, "num_predict": 300},
        }, timeout=timeout)
        data = r.json()
    except Exception as e:
        return "", str(e)
    if data.get("error"):
        return "", str(data["error"])
    return (data.get("response", "") or "").strip(), ""


try:
    from kagura_memory import wake_block as _kagura_block   # 神楽の記録を頭に入れる(無ければ何もしない)
except Exception:
    def _kagura_block(kote):
        return ""


def _ask_member(member: dict, prompt: str, feedback: str = "") -> dict:
    kote  = member["kote"]
    model = member["model"]
    temp  = float(member.get("temp", 0.3))
    lens  = member.get("lens", "")
    lens_line = f"【あなたの見方】{lens}\n他の人の数字を写さず、自分の見方で数字を出すこと。\n\n" if lens else ""
    fb = f"{feedback}\n\n" if feedback else ""
    full = f"{_SYSTEM_PRECURSOR}\n\n{lens_line}{_kagura_block(kote)}{fb}{prompt}"

    used = model
    text, err = _generate(model, full, temp, 180)
    if not text and FALLBACK_MODEL and FALLBACK_MODEL != model:
        print(f"[precursor] {kote} {model} 応答なし（{err or '空'}）→ {FALLBACK_MODEL} でやり直し", flush=True)
        used = FALLBACK_MODEL
        text, err2 = _generate(FALLBACK_MODEL, full, temp, 180)
        err = err if text else (err2 or err)
    if not text:
        return {"kote": kote, "model": used, "ok": False, "probs": {}, "error": err or "応答が空"}

    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    probs = {r: min(100.0, max(0.0, v)) for r, v in _parse_probs(text).items()}
    res = {"kote": kote, "model": used, "ok": bool(probs), "probs": probs, "raw": text}
    if not probs:
        res["error"] = "確率を読み取れなかった"
    return res


def _parse_probs(text: str) -> dict[str, float]:
    """
    "東海: 25%\n関東: 10%" → {"東海": 25.0, "関東": 10.0}
    """
    probs = {}
    for region in REGIONS:
        # "東海: 25%" or "東海：25%" or "東海 25%"
        m = re.search(rf"{region}[：:\s]+(\d+(?:\.\d+)?)\s*%", text)
        if m:
            probs[region] = float(m.group(1))
    return probs


def _aggregate_probs(member_results: list[dict], hist: dict | None = None,
                     calibrated: bool = True) -> dict[str, float | None]:
    """
    地域別に集計する。hist があれば成績で重み付けし、calibrated=True なら癖の補正もかける。
    hist が無ければ単純平均（旧動作）。
    """
    weights = (hist or {}).get("weights", {})
    calib = (hist or {}).get("calib") if calibrated else None
    out: dict[str, float | None] = {}
    for region in REGIONS:
        vals = {
            m["kote"]: min(100.0, max(0.0, m["probs"][region])) / 100.0
            for m in member_results
            if m.get("ok") and region in m.get("probs", {})
        }
        agg = yosou_calib.weighted_mean(vals, weights)
        if agg is None:
            out[region] = None
        else:
            out[region] = round(yosou_calib.apply_blend(agg, calib) * 100, 1)
    return out


def _calc_consensus(member_results: list[dict]) -> dict[str, dict]:
    """
    地域ごとにメンバー間の意見一致度を計算する。
    consensus_pct: std=0 → 100%, std=50 → 0% のリニアスケール
    """
    region_vals: dict[str, list[float]] = {r: [] for r in REGIONS}
    for m in member_results:
        for region, prob in m.get("probs", {}).items():
            if region in region_vals:
                region_vals[region].append(prob)
    result: dict[str, dict] = {}
    for region, vals in region_vals.items():
        if not vals:
            result[region] = {"n": 0, "avg": None, "std": None, "consensus_pct": None}
            continue
        avg = round(statistics.mean(vals), 1)
        std = round(statistics.stdev(vals), 1) if len(vals) >= 2 else 0.0
        consensus = round(max(0.0, 100.0 - std * 2), 1)
        result[region] = {"n": len(vals), "avg": avg, "std": std, "consensus_pct": consensus}
    return result


# ── メインエントリ ─────────────────────────────────────────────

def run_precursor_monitor(members: list[dict] | None = None) -> dict:
    """
    前震モニタリングを実行して台帳に記録する。
    """
    if members is None:
        members = DEFAULT_MEMBERS

    now = datetime.datetime.now(datetime.timezone.utc)
    today = datetime.date.today().isoformat()

    print("[precursor] 気象庁APIから地震データ取得中...", flush=True)
    quakes = fetch_recent_quakes(500)
    if not quakes:
        return {"ok": False, "error": "地震データ取得失敗"}

    print(f"[precursor] {len(quakes)}件取得。活動集計中...", flush=True)
    activity = aggregate_activity(quakes, hours_back=48)
    baseline = load_baseline(days=30)
    anomaly  = compute_anomaly(activity, baseline)

    # 電磁気・宇宙天気データ取得
    print("[precursor] 電磁気・宇宙天気データ取得中...", flush=True)
    geo_data   = fetch_geomagnetic()
    imf_data   = fetch_imf()
    xray_data  = fetch_xray()
    iono_data  = fetch_ionosphere_r()
    if geo_data.get("ok"):
        print(f"[precursor] 地磁気Kp: avg={geo_data['kp_avg_3h']} max={geo_data['kp_max_3h']} [{geo_data['level']}]", flush=True)
    if imf_data.get("ok"):
        print(f"[precursor] IMF Bz: avg={imf_data['bz_gsm_avg_1h']}nT min={imf_data['bz_gsm_min_1h']}nT [{imf_data['level']}]", flush=True)
    if xray_data.get("ok"):
        print(f"[precursor] X線フラックス: {xray_data['flare_class']}クラス [{xray_data['level']}]", flush=True)
    if iono_data.get("ok"):
        print(f"[precursor] 電離層Rスケール: R={iono_data['R']} S={iono_data['S']} G={iono_data['G']} [{iono_data['level']}]", flush=True)

    # HIGH/MEDIUM の地域をログ表示
    alert_regions = [r for r, d in anomaly.items() if d["anomaly_level"] in ("HIGH", "MEDIUM")]
    if alert_regions:
        print(f"[precursor] 活動活発な地域: {', '.join(alert_regions)}", flush=True)
    else:
        print("[precursor] 全地域で活動は平常レベル", flush=True)

    prompt = _build_prompt(anomaly, geo=geo_data, imf=imf_data, xray=xray_data, iono=iono_data)
    print("[precursor] LA予測開始...", flush=True)

    hist = _history(members)

    # モデルが違うので1人ずつ聞く（並べて投げるとGPUの取り合いで時間切れになる）
    member_results = []
    for m in members:
        res = _ask_member(m, prompt, yosou_calib.feedback_text(m["kote"], hist["table"]))
        member_results.append(res)
        print(f"[precursor] {res['kote']} {'OK' if res.get('ok') else 'NG ' + str(res.get('error', ''))}", flush=True)

    # 式も村人として並べる（AIが式に勝てているかを台帳で比べるため）
    for kt, probs in _formula_probs(hist["base_rates"], anomaly).items():
        member_results.append({"kote": kt, "model": "formula", "formula": True, "ok": True, "probs": probs})

    aggregated_raw = _aggregate_probs(member_results, hist, calibrated=False)   # 成績で重み付け
    aggregated     = _aggregate_probs(member_results, hist, calibrated=True)    # さらに癖を補正（最終値）
    consensus  = _calc_consensus([m for m in member_results if not m.get("formula")])
    print(yosou_calib.format_scoreboard(
        f"前震モニタリングの成績（採点済み{hist['n_days']}日ぶん）", hist["table"], hist["weights"]), flush=True)

    # 活動量サマリ（quakesリストは省いてコンパクトに）
    activity_summary = {
        region: {k: v for k, v in data.items() if k != "quakes"}
        for region, data in anomaly.items()
    }

    entry = {
        "id":           f"p_{now.strftime('%Y%m%d%H%M%S')}",
        "date":         today,
        "at":           now.isoformat(timespec="seconds"),
        "n_quakes_fetched": len(quakes),
        "activity_48h": activity_summary,
        "alert_regions": alert_regions,
        "geomagnetic":  geo_data,
        "imf":          imf_data,
        "xray":         xray_data,
        "ionosphere":   iono_data,
        "member_results": member_results,
        "aggregated_probs": aggregated,      # 最終値（重み付け＋癖補正）。答え合わせはこれを使う
        "aggregated_raw":   aggregated_raw,  # 癖補正の前
        "weights": {m["kote"]: hist["weights"].get(m["kote"], 1.0) for m in member_results if m.get("ok")},
        "calib":   hist["calib"],
        "consensus_scores": consensus,
        "resolved": None,
    }

    path = Path(LEDGER_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print(f"[precursor] 台帳に記録: {path}", flush=True)

    return {"ok": True, "entry": entry, "alert_regions": alert_regions, "aggregated": aggregated}


def format_summary(result: dict) -> str:
    """run_precursor_monitor の結果を人間が読める形に整形。"""
    if not result.get("ok"):
        return f"[precursor] エラー: {result.get('error')}"

    entry = result["entry"]
    lines = [f"=== 前震モニタリング {entry['date']} ==="]

    alert = result["alert_regions"]
    if alert:
        lines.append(f"⚠️  活動活発: {', '.join(alert)}")
    else:
        lines.append("✅ 全地域で活動は平常レベル")

    # 電磁気情報
    geo  = entry.get("geomagnetic", {})
    imf  = entry.get("imf", {})
    xray = entry.get("xray", {})
    iono = entry.get("ionosphere", {})
    em_parts = []
    if geo.get("ok"):
        em_parts.append(f"地磁気Kp={geo['kp_max_3h']}({geo['level']})")
    if imf.get("ok"):
        em_parts.append(f"IMF Bz={imf['bz_gsm_min_1h']}nT({imf['level']})")
    if xray.get("ok"):
        em_parts.append(f"太陽X線={xray['flare_class']}クラス({xray['level']})")
    if iono.get("ok"):
        em_parts.append(f"電離層R={iono['R']}({iono['level']})")
    if em_parts:
        lines.append("🌐 " + " / ".join(em_parts))

    lines.append("")
    lines.append("【今後24h M5以上の確率（LA集計）】")
    for region, prob in result["aggregated"].items():
        if prob is None:
            continue
        bar = "🔴" if prob >= 30 else "🟡" if prob >= 15 else "⬜"
        lines.append(f"  {bar} {region}: {prob}%")

    return "\n".join(lines)


if __name__ == "__main__":
    result = run_precursor_monitor()
    print(format_summary(result))
