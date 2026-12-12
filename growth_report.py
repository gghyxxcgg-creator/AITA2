"""Generate a free, evidence-based Markdown growth report from Verdict Vault data."""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

METRIC_KEYS = ("views", "reach", "reactions", "likes", "comments", "shares", "follows", "profile_views", "averageTimeWatched", "totalTimeWatched", "engagementRate")


def _number(value):
    try:
        return max(0.0, float(value or 0))
    except (TypeError, ValueError):
        return 0.0


def _rates(metrics):
    views = _number(metrics.get("views"))
    if not views:
        return None
    return {
        "reactions_per_1k": _number(metrics.get("likes", metrics.get("reactions"))) * 1000 / views,
        "comments_per_1k": _number(metrics.get("comments")) * 1000 / views,
        "shares_per_1k": _number(metrics.get("shares")) * 1000 / views,
        "follows_per_1k": _number(metrics.get("follows")) * 1000 / views,
        "profile_visits_per_1k": _number(metrics.get("profile_views")) * 1000 / views,
    }


def build_report(data, generated_at=None):
    posts = data.get("posts", {}) if isinstance(data, dict) else {}
    posts = posts if isinstance(posts, dict) else {}
    generated_at = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    measured = []
    totals = defaultdict(float)
    for post_id, record in posts.items():
        if not isinstance(record, dict):
            continue
        metrics = record.get("metrics") or {}
        if not isinstance(metrics, dict) or not any(k in metrics for k in METRIC_KEYS):
            continue
        row = {"id": str(post_id), "record": record, "metrics": metrics, "rates": _rates(metrics)}
        measured.append(row)
        for key in ("views", "reach", "reactions", "likes", "comments", "shares", "follows", "profile_views", "totalTimeWatched"):
            totals[key] += _number(metrics.get(key))

    lines = [
        "# Verdict Vault — Growth report",
        "",
        f"Generated: {generated_at}",
        f"Tracked story records: {len(posts)}",
        f"Records with usable metrics: {len(measured)}",
        "",
        "## Account-level measured totals",
    ]
    if measured:
        labels = (("views", "Views"), ("reach", "Reach"), ("reactions", "Reactions"), ("likes", "Likes"),
                  ("comments", "Comments"), ("shares", "Shares"), ("follows", "Follows"),
                  ("profile_views", "Profile visits"))
        for key, label in labels:
            if key == "likes" and any("reactions" in row["metrics"] for row in measured):
                continue
            if any(key in row["metrics"] for row in measured):
                lines.append(f"- {label}: {totals[key]:,.0f}")
        if any("views" in row["metrics"] for row in measured):
            views = totals["views"]
            rates = (("reactions", "Reaction rate"), ("likes", "Like rate"), ("comments", "Comment rate"),
                     ("shares", "Share rate"), ("follows", "Follow conversion"))
            for key, label in rates:
                if key == "likes" and any("reactions" in row["metrics"] for row in measured):
                    continue
                if any(key in row["metrics"] for row in measured):
                    lines.append(f"- {label}: {(totals[key] / views * 100):.2f}% of views" if views else f"- {label}: unavailable (no views recorded)")
        watch_rows = [(row["metrics"].get("averageTimeWatched"), _number(row["metrics"].get("views"))) for row in measured if row["metrics"].get("averageTimeWatched") is not None]
        if watch_rows:
            denominator = sum(weight for _, weight in watch_rows)
            average_watch = sum(_number(value) * weight for value, weight in watch_rows) / denominator if denominator else sum(_number(value) for value, _ in watch_rows) / len(watch_rows)
            lines.append(f"- View-weighted average watch time: {average_watch:.2f} seconds")
    else:
        lines.extend(["- No usable post metrics have been synced yet.", "- Check Buffer's TikTok analytics connection and metric availability."])

    lines.extend(["", "## Best-performing measured formats"])
    dimensions = (("category", "Story category"), ("hook_style", "Hook style"),
                  ("structure", "Story structure"), ("length_bucket", "Length"))
    has_follow_data = any("follows" in row["metrics"] for row in measured)
    for field, label in dimensions:
        buckets = defaultdict(lambda: {"posts": 0, "views": 0.0, "follows": 0.0, "shares": 0.0, "comments": 0.0})
        for row in measured:
            value = row["record"].get(field) or "unknown"
            bucket = buckets[str(value)]
            bucket["posts"] += 1
            for key in ("views", "follows", "shares", "comments"):
                bucket[key] += _number(row["metrics"].get(key))
        ranked = [(name, stats) for name, stats in buckets.items() if stats["views"] > 0]
        ranked.sort(key=lambda item: (item[1]["follows"] / item[1]["views"] if has_follow_data else 0,
                                      item[1]["shares"] / item[1]["views"],
                                      item[1]["comments"] / item[1]["views"]), reverse=True)
        if ranked:
            lines.append(f"### {label}")
            for name, stats in ranked[:3]:
                follow_rate = stats["follows"] / stats["views"] * 1000
                share_rate = stats["shares"] / stats["views"] * 1000
                comment_rate = stats["comments"] / stats["views"] * 1000
                outcome = (f"{follow_rate:.2f} follows/1k views, {share_rate:.2f} shares/1k views"
                           if has_follow_data else
                           f"{share_rate:.2f} shares/1k views, {comment_rate:.2f} comments/1k views")
                lines.append(f"- {name}: {stats['posts']} post(s), {stats['views']:,.0f} views, {outcome}")

    ranked_posts = [row for row in measured if row["rates"] is not None]
    ranked_posts.sort(key=lambda row: (
        row["rates"]["follows_per_1k"] if has_follow_data else 0,
        row["rates"]["shares_per_1k"],
        row["rates"]["comments_per_1k"],
        _number(row["metrics"].get("averageTimeWatched")),
    ), reverse=True)
    lines.extend(["", "## Notable posts"])
    if ranked_posts:
        for row in ranked_posts[:5]:
            rec, metrics = row["record"], row["metrics"]
            label = str(rec.get("category") or "uncategorized")
            follow_text = f"{row['rates']['follows_per_1k']:.2f} follows/1k" if has_follow_data else "follower attribution unavailable"
            watch_text = f"; {_number(metrics.get('averageTimeWatched')):.2f}s average watch" if metrics.get("averageTimeWatched") is not None else ""
            lines.append(f"- {row['id']} ({label}): {_number(metrics.get('views')):,.0f} views; {follow_text}; {row['rates']['shares_per_1k']:.2f} shares/1k{watch_text}.")
    else:
        lines.append("- No posts can be ranked until view metrics are available.")

    lines.extend(["", "## Recommended next actions"])
    if len(measured) < 5:
        lines.append(f"- Collect more data before making strong format decisions ({len(measured)} measured post(s); aim for at least 5–10).")
    if measured and not has_follow_data:
        lines.append("- Follower attribution is not present in the synced metrics. Do not treat likes or views as follower growth; check TikTok's native analytics for follower gains.")
    if measured and not any("averageTimeWatched" in row["metrics"] for row in measured):
        lines.append("- Average watch time is not present. Use TikTok's native analytics for retention/completion until that metric is available through the connected source.")
    if len(measured) >= 5:
        lines.append("- Run one controlled creative test at a time (for example, hook style) and compare follows per 1,000 views when available, shares per 1,000, comments per 1,000, and watch time.")
    if not measured:
        lines.append("- Keep the current content mix exploratory; there is not enough measured evidence to pick a winning category or hook.")
    lines.extend(["", "## Measurement notes",
                  "- Metrics are only those returned by the connected Buffer analytics sync; missing fields are not assumed to be zero performance.",
                  "- Format rankings are descriptive, not causal. Small samples and different distribution windows can distort comparisons.",
                  "- This report does not change content, credentials, Buffer settings, or publishing behavior.", ""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="learning_data.json")
    parser.add_argument("--output", default="reports/latest.md")
    args = parser.parse_args()
    source = Path(args.input)
    if source.exists():
        data = json.loads(source.read_text(encoding="utf-8"))
    else:
        data = {"version": 2, "posts": {}}
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(build_report(data), encoding="utf-8")
    print(f"Growth report written to {output}")


if __name__ == "__main__":
    main()
