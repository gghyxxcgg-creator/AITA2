"""Local, zero-API learning engine for Verdict Vault.

This module does not generate text or call Groq. It learns which hook/structure
pairs correlate with stronger post outcomes and produces transparent guidance.
"""
from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timezone
from pathlib import Path


def _number(value):
    try:
        return max(0.0, float(value or 0))
    except (TypeError, ValueError):
        return 0.0


def performance_score(metrics, has_follow_data=True):
    """Score normalized outcomes; never mistake raw reach for conversion."""
    views = _number(metrics.get("views"))
    if views <= 0 or (has_follow_data and "follows" not in metrics):
        return None
    per_1k = 1000.0 / views
    likes = _number(metrics.get("likes", metrics.get("reactions"))) * per_1k
    comments = _number(metrics.get("comments")) * per_1k
    shares = _number(metrics.get("shares")) * per_1k
    follows = _number(metrics.get("follows")) * per_1k
    watch = min(_number(metrics.get("averageTimeWatched")), 60.0)
    if has_follow_data:
        return follows * 12.0 + shares * 2.5 + comments * 1.5 + likes * 0.5 + watch * 0.15
    return shares * 3.0 + comments * 2.0 + likes * 0.5 + watch * 0.15


def _valid_records(posts):
    records = []
    has_follow_data = any(
        isinstance((record or {}).get("metrics"), dict)
        and "follows" in (record or {}).get("metrics", {})
        for record in posts.values()
        if isinstance(record, dict)
    )
    for record in posts.values():
        if not isinstance(record, dict):
            continue
        metrics = record.get("metrics") or {}
        if not isinstance(metrics, dict):
            continue
        score = performance_score(metrics, has_follow_data)
        if score is not None:
            records.append((record, score))
    return records, has_follow_data


def score_format(hook_style, structure, posts, prior_strength=3.0, exploration=1.25):
    """Smoothed upper-confidence score for one hook/structure pair."""
    records, has_follow_data = _valid_records(posts if isinstance(posts, dict) else {})
    if not records:
        return 0.0
    global_mean = sum(score for _, score in records) / len(records)
    matching = [
        score for record, score in records
        if record.get("hook_style") == hook_style and record.get("structure") == structure
    ]
    count = len(matching)
    observed = sum(matching) / count if count else global_mean
    # Shrink tiny samples toward the account baseline, then allow measured
    # but under-tested formats a small exploration bonus.
    smoothed = (observed * count + global_mean * prior_strength) / (count + prior_strength)
    confidence_bonus = exploration / math.sqrt(count + 1)
    return round(smoothed + confidence_bonus, 4)


def build_report(data, generated_at=None):
    posts = data.get("posts", {}) if isinstance(data, dict) else {}
    posts = posts if isinstance(posts, dict) else {}
    records, has_follow_data = _valid_records(posts)
    generated_at = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    groups = {}
    for record, score in records:
        key = (record.get("hook_style") or "unknown", record.get("structure") or "unknown")
        bucket = groups.setdefault(key, {"scores": [], "views": 0.0})
        bucket["scores"].append(score)
        bucket["views"] += _number((record.get("metrics") or {}).get("views"))

    ranked = sorted(
        groups.items(),
        key=lambda item: score_format(item[0][0], item[0][1], posts),
        reverse=True,
    )
    lines = [
        "# Verdict Vault — Mini AI learning report",
        "",
        f"Generated: {generated_at}",
        "Engine: local Python scoring; no Groq or paid AI API used by this report.",
        f"Posts with usable view metrics: {len(records)}",
        f"Optimization target: {'follows per 1,000 views' if has_follow_data else 'shares/comments/likes and watch-time proxies (follower data unavailable)'}",
        "",
        "## Learned format patterns",
    ]
    if not ranked:
        lines.append("- Not enough post analytics yet. The engine will keep the existing format mix and gather evidence.")
    else:
        for (hook, structure), bucket in ranked[:8]:
            avg = sum(bucket["scores"]) / len(bucket["scores"])
            lines.append(
                f"- **{hook} + {structure}** — {len(bucket['scores'])} measured post(s), "
                f"{bucket['views']:,.0f} views, average outcome score {avg:.2f}, "
                f"smoothed decision score {score_format(hook, structure, posts):.2f}."
            )
        lines.extend([
            "",
            "## How it changes generation",
            "- Candidate stories receive a small, smoothed bonus when their hook/structure pair has performed well.",
            "- Low-sample formats are not treated as proven winners; an exploration bonus prevents premature lock-in.",
            "- The existing quality, originality, and safety checks still decide which stories are eligible.",
        ])
    lines.extend([
        "",
        "## Guardrails",
        "- This engine does not rewrite source code, alter credentials, bypass platform limits, or publish by itself.",
        "- Missing metrics are treated as unknown, not as zero performance.",
        "- Rankings are correlations, not proof that a format caused better results.",
        "- More reliable decisions generally require several measured posts per format.",
        "",
    ])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="learning_data.json")
    parser.add_argument("--output", default="reports/mini_ai.md")
    args = parser.parse_args()
    source = Path(args.input)
    data = json.loads(source.read_text(encoding="utf-8")) if source.exists() else {"posts": {}}
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(build_report(data), encoding="utf-8")
    print(f"Mini AI report written to {output}")


if __name__ == "__main__":
    main()
