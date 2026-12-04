"""
yosou_calib.py — 予想屋の「成績で重み付け」と「癖の補正」の共通部品

jishin.py（余震）と jishin_precursor.py（前震）の両方から使う。
モデル自体は学習しないので、精度を上げるのはここ（集計側）の仕事。

用語:
  確率 p   : 0.0〜1.0
  結果 o   : 起きた=1 / 起きなかった=0
  Brier    : (p - o)^2 の平均。小さいほど良い。0.25 は「常に50%」と同じ成績
  bias     : 平均(p) - 平均(o)。プラスなら高すぎ、マイナスなら低すぎ

サンプル: (kote, p, o) のタプル
"""
from __future__ import annotations

import math

EPS = 1e-4


def clamp01(p: float) -> float:
    return min(1.0 - EPS, max(EPS, float(p)))


def logit(p: float) -> float:
    p = clamp01(p)
    return math.log(p / (1.0 - p))


def sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


# ── 村人ごとの成績 ─────────────────────────────────────────────

def member_table(samples: list[tuple[str, float, int]]) -> dict[str, dict]:
    """
    samples から村人ごとの成績を出す。
    戻り値: {kote: {"n": 件数, "brier": 平均Brier, "bias": 平均(p)-平均(o)}}
    """
    acc: dict[str, list[float]] = {}
    for kote, p, o in samples:
        a = acc.setdefault(kote, [0, 0.0, 0.0, 0.0])
        a[0] += 1
        a[1] += (p - o) ** 2
        a[2] += p
        a[3] += o
    return {
        kote: {
            "n":     int(a[0]),
            "brier": round(a[1] / a[0], 4),
            "bias":  round((a[2] - a[3]) / a[0], 4),
        }
        for kote, a in acc.items() if a[0] > 0
    }


def skill_weights(table: dict[str, dict], kotes: list[str], k: int = 20) -> dict[str, float]:
    """
    成績の良い村人ほど重くする。

    素の重み = 1 / (Brier + 0.01)。これを「実績のある村人の平均」で割って 1.0 前後に揃える。
    実績が少ないうちは 1.0（平等）に寄せる: w = n/(n+k) * 素の重み + k/(n+k) * 1.0
    実績ゼロの村人は 1.0。
    """
    raw = {kt: 1.0 / (table[kt]["brier"] + 0.01) for kt in kotes if kt in table}
    mean_raw = (sum(raw.values()) / len(raw)) if raw else 1.0
    weights = {}
    for kt in kotes:
        if kt in raw and mean_raw > 0:
            n = table[kt]["n"]
            rel = raw[kt] / mean_raw
            weights[kt] = round(n / (n + k) * rel + k / (n + k) * 1.0, 3)
        else:
            weights[kt] = 1.0
    return weights


def weighted_mean(values: dict[str, float], weights: dict[str, float]) -> float | None:
    """values: {kote: p}。重み付き平均。誰も答えていなければ None。"""
    num = den = 0.0
    for kt, p in values.items():
        w = weights.get(kt, 1.0)
        num += w * p
        den += w
    return (num / den) if den > 0 else None


# ── 癖（高すぎ・低すぎ）の補正 ─────────────────────────────────

def fit_blend(pairs: list[tuple[float, int]], prior_n: int = 10) -> dict:
    """
    集計値の癖を直すための補正を求める。補正後 = (1-lam)*p + lam*rate。

      rate : 実際の発生率。 (起きた回数 + 平均予測×prior_n) / (件数 + prior_n) でならす
             → 実績ゼロなら平均予測のまま、1回も起きていなくても 0% に張り付かない
      lam  : 発生率へどれだけ寄せるか（0〜1）。過去データで Brier が最小になる値を探し、
             実績が少ないうちは n/(n+prior_n) を掛けて弱める
             → 予測が発生率より当てにならないほど lam が大きくなる

    足し算の補正なので、0% や 100% に張り付いた予測があっても暴れない。
    戻り値: {"lam": float, "rate": float, "n": int}
    """
    n = len(pairs)
    if n == 0:
        return {"lam": 0.0, "rate": 0.0, "n": 0}
    mean_p = sum(p for p, _ in pairs) / n
    hits = sum(o for _, o in pairs)
    rate = (hits + mean_p * prior_n) / (n + prior_n)

    best_lam, best_score = 0.0, None
    for i in range(0, 101):
        lam = i / 100
        score = sum(((1 - lam) * p + lam * rate - o) ** 2 for p, o in pairs)
        if best_score is None or score < best_score - 1e-12:
            best_lam, best_score = lam, score
    lam = best_lam * n / (n + prior_n)
    return {"lam": round(lam, 3), "rate": round(rate, 4), "n": n}


def apply_blend(p: float, calib: dict | None) -> float:
    if not calib or not calib.get("n"):
        return p
    lam = calib.get("lam", 0.0)
    return min(1.0, max(0.0, (1 - lam) * p + lam * calib.get("rate", p)))


def brier_of(pairs: list[tuple[float, int]]) -> float | None:
    if not pairs:
        return None
    return round(sum((p - o) ** 2 for p, o in pairs) / len(pairs), 4)


# ── 村人に返す反省文 ───────────────────────────────────────────

def feedback_text(kote: str, table: dict[str, dict]) -> str:
    """村人自身の過去成績を、次の予測のプロンプトに入れる文にする。"""
    row = table.get(kote)
    if not row:
        return "【あなたの過去成績】まだ実績なし。"
    bias_pt = row["bias"] * 100
    if bias_pt > 3:
        habit = f"あなたの確率は平均で {bias_pt:.0f} ポイント高すぎた。下げる方向に直すこと。"
    elif bias_pt < -3:
        habit = f"あなたの確率は平均で {-bias_pt:.0f} ポイント低すぎた。上げる方向に直すこと。"
    else:
        habit = "あなたの確率の高低の癖は小さい。"
    lines = [
        f"【あなたの過去成績（{row['n']}件）】",
        f"Brierスコア: {row['brier']:.3f}（小さいほど良い。0.25は常に50%と答えるのと同じ）",
        habit,
    ]
    if row["n"] < 10:
        lines.append("※ 実績がまだ少ないので参考程度に。")
    return "\n".join(lines)


def format_scoreboard(title: str, table: dict[str, dict], weights: dict[str, float] | None = None) -> str:
    """成績表（Brierの良い順）。[式] で始まる村人が計算式。"""
    lines = [f"【{title}】 Brierの良い順（小さいほど良い）"]
    for kt, row in sorted(table.items(), key=lambda x: x[1]["brier"]):
        w = f" 重み={weights[kt]:.2f}" if weights and kt in weights else ""
        lines.append(f"  {kt:<10} Brier={row['brier']:.4f} 癖={row['bias']*100:+.1f}pt n={row['n']}{w}")
    if not table:
        lines.append("  （採点済みの実績なし）")
    return "\n".join(lines)
