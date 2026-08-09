from __future__ import annotations

import random
from pathlib import Path
from typing import Any

from ignition.config import IgnitionSettings
from ignition.data import CachedMarketData
from ignition.indicators import causal_bb_points
from market.models import Candle


def render_episode_chart(
    episode: dict[str, Any], signals: list[dict[str, Any]], cache: CachedMarketData,
    settings: IgnitionSettings, output: str | Path,
) -> Path:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    path = Path(output); path.parent.mkdir(parents=True, exist_ok=True)
    source = f"{episode['exchange']}-last-price"; symbol = episode["symbol"]
    start = int(episode["episode_start_time"]); end = int(episode.get("closed_at") or (start + 7 * 86_400_000))
    four = cache.store.get(source, symbol, "4h", start - 40 * 14_400_000, end)
    fifteen = cache.store.get(source, symbol, "15m", start - 12 * 3_600_000, end)
    points = causal_bb_points(four, settings.bollinger)
    fig, axes = plt.subplots(3, 1, figsize=(14, 11), constrained_layout=True)
    _price_panel(axes[0], four, episode, signals, "4H — squeeze и Bollinger Bands", points)
    _price_panel(axes[1], fifteen, episode, signals, "15M — frozen range и выход", None)
    valid = [(item.time_ms, item.width * 100, item.percentile * 100) for item in points if item is not None]
    if valid:
        xs = list(range(len(valid))); axes[2].plot(xs, [v[1] for v in valid], color="#2274a5", label="BB Width %")
        percentile_axis = axes[2].twinx(); percentile_axis.plot(xs, [v[2] for v in valid], color="#f75c03", alpha=.7, label="Percentile")
        for level in (5, 10, 20): percentile_axis.axhline(level, linestyle="--", linewidth=.8, alpha=.5)
        percentile_axis.set_ylim(0, 100); percentile_axis.set_ylabel("Percentile")
        minimum = int(episode["minimum_bb_width_time"])
        nearest = min(range(len(valid)), key=lambda idx: abs(valid[idx][0] - minimum)); axes[2].axvline(nearest, color="purple", linestyle=":", label="minimum")
    axes[2].set_title("BB Width / causal percentile"); axes[2].set_ylabel("Width %"); axes[2].grid(alpha=.2); axes[2].legend(loc="upper left")
    fig.suptitle(f"{episode['exchange'].upper()}:{symbol}  {episode.get('state')}  {episode.get('episode_id')}")
    fig.savefig(path, dpi=130); plt.close(fig)
    return path


def build_visual_report(
    episodes: list[dict[str, Any]], signals: list[dict[str, Any]], cache: CachedMarketData,
    settings: IgnitionSettings, destination: str | Path, outcomes: list[dict[str, Any]] | None = None,
) -> list[Path]:
    root = Path(destination); rng = random.Random(settings.replay.random_seed)
    signal_by_episode: dict[str, list[dict[str, Any]]] = {}
    for signal in signals: signal_by_episode.setdefault(signal["episode_id"], []).append(signal)
    categories: list[tuple[str, list[dict[str, Any]], int]] = [
        ("random_extreme", [e for e in episodes if e["minimum_percentile"] <= .05], 30),
        ("random_strong", [e for e in episodes if .05 < e["minimum_percentile"] <= .10], 30),
    ]
    for direction in ("UP", "DOWN"):
        ids = {s["episode_id"] for s in signals if s["signal_type"] == f"IGNITION_{direction}"}
        categories.append((f"random_ignition_{direction.lower()}", [e for e in episodes if e["episode_id"] in ids], 30))
    false_ids = {s["episode_id"] for s in signals if s["signal_type"].startswith("FALSE_BREAKOUT")}
    categories.append(("largest_false_breakouts", sorted(
        [e for e in episodes if e["episode_id"] in false_ids], key=lambda e: max((s["breakout_pct"] for s in signal_by_episode.get(e["episode_id"], [])), default=0), reverse=True,
    ), 20))
    if outcomes:
        signal_by_id={signal["signal_id"]:signal for signal in signals}
        ranked=sorted(outcomes,key=lambda row: float(row.get("mfe_72h") or -1e99),reverse=True)
        largest_ids=[]
        for outcome in ranked:
            signal=signal_by_id.get(outcome["signal_id"])
            if signal and signal["episode_id"] not in largest_ids: largest_ids.append(signal["episode_id"])
            if len(largest_ids)>=20: break
        rank={episode_id:index for index,episode_id in enumerate(largest_ids)}
        categories.append(("largest_moves",sorted([e for e in episodes if e["episode_id"] in rank],key=lambda e:rank[e["episode_id"]]),20))
    created: list[Path] = []; seen: set[tuple[str, str]] = set()
    for label, pool, limit in categories:
        chosen = rng.sample(pool, min(limit, len(pool))) if label.startswith("random") else pool[:limit]
        for index, episode in enumerate(chosen, 1):
            key = (label, episode["episode_id"])
            if key in seen: continue
            seen.add(key)
            safe = episode["episode_id"].replace(":", "_")
            created.append(render_episode_chart(episode, signal_by_episode.get(episode["episode_id"], []), cache, settings, root / label / f"{index:02d}_{safe}.png"))
    return created


def _price_panel(axis: Any, candles: list[Candle], episode: dict[str, Any], signals: list[dict[str, Any]], title: str, points: list[Any] | None) -> None:
    if not candles:
        axis.set_title(title + " (нет данных)"); return
    xs = list(range(len(candles))); closes = [c.close for c in candles]
    axis.plot(xs, closes, color="#263238", linewidth=1, label="close")
    if points is not None:
        period = 20; upper=[]; lower=[]; indices=[]
        for index in range(period - 1, len(candles)):
            window = closes[index-period+1:index+1]; mid=sum(window)/period
            std=(sum((v-mid)**2 for v in window)/period)**.5
            indices.append(index); upper.append(mid+2*std); lower.append(mid-2*std)
        axis.plot(indices, upper, color="#42a5f5", linewidth=.8); axis.plot(indices, lower, color="#42a5f5", linewidth=.8)
    for value, color, name in ((episode.get("frozen_high"), "green", "Frozen High"), (episode.get("frozen_low"), "red", "Frozen Low")):
        if value is not None: axis.axhline(value, color=color, linestyle="--", linewidth=1, label=name)
    for signal in signals:
        nearest = min(range(len(candles)), key=lambda idx: abs(candles[idx].start_ms - int(signal["signal_time"])))
        axis.scatter([nearest], [signal["signal_price"]], marker="^" if signal["direction"] == "UP" else "v", s=55, label=signal["signal_type"])
    axis.set_title(title); axis.grid(alpha=.2); axis.legend(loc="best", fontsize=8)
