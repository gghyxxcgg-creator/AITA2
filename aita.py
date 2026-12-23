import os
import re
import sys
import json
import time
import shutil
import random
import argparse
import asyncio
import subprocess
import difflib
from pathlib import Path

import edge_tts
import requests
import whisperx
from footage_engine import choose_backgrounds
from video_engine import render_video
from retention_engine import extract_hook, hook_quality_score
from mini_ai import score_format


# ============================================================
# CONFIGURATION
# ============================================================

ROOT = Path(__file__).resolve().parent
STORIES_DIR = ROOT / "stories"
USED_DIR = STORIES_DIR / "used"
OUTPUT_DIR = ROOT / "output"
LEARNING_FILE = ROOT / "learning_data.json"

TTS_VOICE = os.getenv("TTS_VOICE", "en-US-ChristopherNeural")
TTS_RATE = os.getenv("TTS_RATE", "+10%")
TTS_ATTEMPTS = 4

BACKGROUND_VIDEO = ROOT / "v24044gl0000dbdfdlnog65h3a6nmbcg.mp4"

GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

VIDEO_WIDTH = 1080
VIDEO_HEIGHT = 1920
VIDEO_FPS = 30

MIN_WORDS = 330
MAX_WORDS = 560
MAX_STORY_ATTEMPTS = 8

CAPTION_WORDS = 4
CAPTION_FONT_SIZE = 58
CAPTION_BOTTOM_MARGIN = 350

ALIGNMENT_DEVICE = "cpu"
POST_LIVE = os.getenv("POST_LIVE", "no").strip().lower() == "yes"

for folder in (STORIES_DIR, USED_DIR, OUTPUT_DIR):
    folder.mkdir(parents=True, exist_ok=True)

_ALIGNMENT_MODEL = None
_ALIGNMENT_METADATA = None
LAST_BACKGROUND_METADATA = {"selection_status": "not_selected"}
APPROVED_STORY_CACHE = set()


class GroqRateLimitError(RuntimeError):
    """Temporary Groq throttling; this is not a content-safety rejection."""



# ============================================================
# GENERAL HELPERS
# ============================================================

def log(message):
    print(f"[AITA] {message}", flush=True)


def run_command(command, input_text=None):
    result = subprocess.run(
        [str(part) for part in command],
        input=input_text,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Command failed:\n{' '.join(map(str, command))}\n"
            f"{result.stderr[-4000:]}"
        )
    return result


def word_count(text):
    return len(re.findall(r"\b[\w']+\b", text))


def clean_story(text):
    text = text.strip()
    text = re.sub(r"^```(?:text)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^(story|aita story|title)\s*:\s*", "", text, flags=re.IGNORECASE)
    return text.strip()


def normalize(text):
    text = text.lower()
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"[^\w\s']", "", text)
    return text.strip()


def existing_stories():
    return sorted(file for file in STORIES_DIR.glob("*.txt") if file.is_file())


def previous_stories():
    history = []
    for file in sorted(USED_DIR.glob("*.txt")):
        try:
            story = file.read_text(encoding="utf-8", errors="ignore")
            if story.strip():
                history.append(normalize(story))
        except OSError as error:
            log(f"Could not read history file {file.name}: {error}")
    return history

def story_history_records(limit=15):
    """Combine archived drafts and published learning records, newest first."""
    records = []
    seen = set()

    for file in USED_DIR.glob("*.txt"):
        try:
            story = file.read_text(encoding="utf-8", errors="ignore").strip()
            if not story:
                continue
            match = re.search(r"(\d{10})", file.stem)
            timestamp = int(match.group(1)) if match else 0
            fingerprint = normalize(story)
            if fingerprint and fingerprint not in seen:
                records.append((timestamp, story))
                seen.add(fingerprint)
        except OSError as error:
            log(f"Could not read history file {file.name}: {error}")

    data = load_learning_data()
    for post in data.get("posts", {}).values():
        story = str(post.get("story", "")).strip()
        fingerprint = normalize(story)
        if story and fingerprint not in seen:
            records.append((int(post.get("published_recorded_at", 0) or 0), story))
            seen.add(fingerprint)

    records.sort(key=lambda item: item[0], reverse=True)
    return [story for _, story in records[:limit]]


CHARACTER_ROLE_PATTERN = re.compile(
    r"\b(?:roommate|sister|brother|friend|coworker|colleague|boss|manager|"
    r"neighbor|husband|wife|boyfriend|girlfriend|mother|mom|father|dad|"
    r"cousin|landlord|tenant|classmate|fiancee|fiancé|partner|daughter|son)"
    r"\s*,?\s*(?:named\s+)?([A-Z][a-z]{2,})\b"
)


def extract_character_names(story):
    """Find named people introduced through common relationship or role labels."""
    return {match.group(1).casefold() for match in CHARACTER_ROLE_PATTERN.finditer(story)}


def previously_used_character_names():
    names = set()
    for story in story_history_records(limit=1000):
        names.update(extract_character_names(story))
    return names


# ============================================================
# SELF-IMPROVING CONTENT SYSTEM
# ============================================================

STORY_CATEGORIES = {
    "relationship": ("boyfriend", "girlfriend", "husband", "wife", "partner", "dating", "ex-"),
    "family": ("mother", "mom", "father", "dad", "sister", "brother", "parents", "in-laws", "cousin"),
    "workplace": ("boss", "coworker", "manager", "office", "work", "employee", "job"),
    "friendship": ("friend", "best friend", "roommate", "group chat"),
    "money": ("money", "rent", "debt", "loan", "inheritance", "pay", "bill", "bank"),
    "wedding_events": ("wedding", "birthday", "party", "holiday", "vacation", "graduation")
}


def load_learning_data():
    if not LEARNING_FILE.exists():
        return {"version": 2, "posts": {}}
    try:
        data = json.loads(LEARNING_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("posts"), dict):
            raise ValueError("Unexpected learning-data format")
        data.setdefault("version", 2)
        return data
    except Exception as error:
        log(f"Learning data could not be read; starting a clean file: {error}")
        return {"version": 2, "posts": {}}


def save_learning_data(data):
    temporary = LEARNING_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary.replace(LEARNING_FILE)


def classify_story(story):
    text = story.lower()
    scores = {
        category: sum(1 for term in terms if term in text)
        for category, terms in STORY_CATEGORIES.items()
    }
    best = max(scores, key=scores.get)
    return best if scores[best] else "general_drama"


def story_quality_score(story):
    """A transparent pre-publication heuristic; platform metrics do the long-term learning."""
    text = story.strip()
    words = text.split()
    score = 0.0
    first_sentence = re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0]
    if 8 <= len(first_sentence.split()) <= 28:
        score += 2
    if any(term in text.lower() for term in ("but", "until", "then", "however", "the next day", "found out")):
        score += 2
    if '"' in text or "“" in text:
        score += 2
    if any(term in text.lower() for term in ("am i wrong", "am i the jerk", "aita")):
        score += 1
    if len(words) >= MIN_WORDS:
        score += 1
    if len(set(w.lower().strip(".,!?;:") for w in words)) / max(len(words), 1) > 0.38:
        score += 1
    return round(score, 2)


def detect_hook_style(story):
    opening = " ".join(re.split(r"(?<=[.!?])\s+", story.strip())[:2]).lower()
    if any(mark in opening for mark in ('"', "“", "she said", "he said", "they said")):
        return "dialogue_open"
    if any(term in opening for term in ("i found out", "i discovered", "i never expected", "the truth")):
        return "surprising_reveal"
    if any(term in opening for term in ("i had to choose", "i was forced", "i couldn't decide", "i need advice")):
        return "dilemma_open"
    return "direct_confession"


def detect_structure(story):
    text = story.lower()
    if any(term in text for term in ("later that night", "the next morning", "then i found", "what i didn't know")):
        return "delayed_reveal"
    if any(term in text for term in ("each time", "kept happening", "again and again", "every time")):
        return "escalating_conflict"
    return "confrontation_build"


def length_bucket(story):
    words = word_count(story)
    if words < 210:
        return "short"
    if words < 240:
        return "medium"
    return "long"


def metric_performance(metrics):
    """
    Follower-first score. Rates are normalized per 1,000 views where possible,
    so a larger-reach video does not automatically beat a better-converting one.
    Missing metrics are treated as unknown/zero, not as proof of poor performance.
    """
    views = max(float(metrics.get("views", 0) or 0), 0.0)
    likes = max(float(metrics.get("likes", 0) or 0), 0.0)
    comments = max(float(metrics.get("comments", 0) or 0), 0.0)
    shares = max(float(metrics.get("shares", 0) or 0), 0.0)
    follows = max(float(metrics.get("follows", 0) or 0), 0.0)
    profile_views = max(float(metrics.get("profile_views", 0) or 0), 0.0)
    avg_watch = max(float(metrics.get("averageTimeWatched", 0) or 0), 0.0)

    if views > 0:
        per_thousand = 1000.0 / views
        like_rate = likes * per_thousand
        comment_rate = comments * per_thousand
        share_rate = shares * per_thousand
        follow_rate = follows * per_thousand
        profile_visit_rate = profile_views * per_thousand
    else:
        like_rate = comment_rate = share_rate = follow_rate = profile_visit_rate = 0.0

    # Follows are the primary goal; profile visits are a useful intermediate signal.
    return (
        follow_rate * 12.0
        + profile_visit_rate * 3.0
        + share_rate * 2.5
        + comment_rate * 1.5
        + like_rate * 0.5
        + min(avg_watch, 60.0) * 0.15
    )


def learning_dimension_scores(dimension):
    data = load_learning_data()
    buckets = {}
    for record in data["posts"].values():
        metrics = record.get("metrics") or {}
        if not metrics:
            continue
        label = record.get(dimension)
        if not label:
            continue
        bucket = buckets.setdefault(label, {"total": 0.0, "count": 0})
        bucket["total"] += metric_performance(metrics)
        bucket["count"] += 1
    return {
        label: {"average": item["total"] / item["count"], "count": item["count"]}
        for label, item in buckets.items()
    }


def category_learning_guidance():
    data = load_learning_data()
    totals = {}
    for record in data["posts"].values():
        metrics = record.get("metrics") or {}
        if not metrics:
            continue
        category = record.get("category", "general_drama")
        bucket = totals.setdefault(category, {"score": 0.0, "count": 0})
        bucket["score"] += metric_performance(metrics)
        bucket["count"] += 1

    ranked = sorted(
        ((name, value["score"] / value["count"], value["count"])
         for name, value in totals.items() if value["count"]),
        key=lambda item: item[1], reverse=True
    )
    if not ranked:
        category_text = "Not enough published analytics yet; explore all story categories."
    else:
        category_text = "; ".join(
            f"{name}: average outcome {score:.1f} across {count} post(s)"
            for name, score, count in ranked
        )

    dimensions = []
    for dimension in ("hook_style", "structure", "length_bucket"):
        scores = learning_dimension_scores(dimension)
        if scores:
            ordered = sorted(scores.items(), key=lambda item: item[1]["average"], reverse=True)
            dimensions.append(dimension + " — " + "; ".join(
                f"{name}: {stats['average']:.1f} ({stats['count']} post(s))"
                for name, stats in ordered
            ))
    detail = "\n".join(dimensions) if dimensions else "No hook, structure, or length patterns have enough analytics yet."
    return (
        f"CATEGORY PERFORMANCE: {category_text}\n"
        f"FORMAT PERFORMANCE: {detail}\n"
        "Treat these as early signals, not proof. Prioritize formats that generate follows per 1,000 views, then profile visits, shares, comments, and watch time. "
        "If follower or profile-view metrics are unavailable, do not pretend they were measured; use engagement and retention as temporary proxies. "
        "Keep exploring formats and avoid repeating plots."
    )


def record_published_post(post_id, story, background_metadata=None):
    if not post_id:
        return
    data = load_learning_data()
    data["posts"][str(post_id)] = {
        "story": story,
        "category": classify_story(story),
        "hook_style": detect_hook_style(story),
        "structure": detect_structure(story),
        "length_bucket": length_bucket(story),
        "quality_score": story_quality_score(story),
        "word_count": word_count(story),
        "published_recorded_at": int(time.time()),
        "metrics": {},
        "background": background_metadata or {"selection_status": "unknown"}
    }
    save_learning_data(data)
    log(f"Saved learning record for post {post_id} ({classify_story(story)}).")


def sync_buffer_analytics(channel_id=None):
    """Pull Buffer's experimental per-post metrics; never block publishing if unavailable."""
    try:
        if not channel_id:
            channel_id = get_tiktok_channel()
        organization_id = os.getenv("BUFFER_ORGANIZATION_ID")
        if not organization_id:
            org_data = buffer_request("query { account { organizations { id name } } }")
            organizations = org_data.get("account", {}).get("organizations", [])
            if not organizations:
                raise RuntimeError("No Buffer organization found for analytics.")
            organization_id = organizations[0]["id"]

        query = f"""
        query GetPostsWithMetrics {{
          posts(first: 50, input: {{
            organizationId: {json.dumps(organization_id)},
            filter: {{ status: [sent], channelIds: [{json.dumps(channel_id)}] }}
          }}) {{
            edges {{ node {{
              id text dueAt channelId
              metrics {{ type name value unit }}
              metricsUpdatedAt
            }} }}
            pageInfo {{ endCursor hasNextPage }}
          }}
        }}
        """
        result = buffer_request(query).get("posts", {})
        edges = result.get("edges", [])
        data = load_learning_data()
        updated = 0
        for edge in edges:
            post = edge.get("node") or {}
            post_id = str(post.get("id", ""))
            if not post_id or post_id not in data["posts"]:
                continue
            metrics = {}
            for item in post.get("metrics") or []:
                name = item.get("type") or item.get("name")
                value = item.get("value")
                if name and value is not None:
                    try:
                        numeric_value = float(value)
                    except (TypeError, ValueError):
                        continue
                    raw_name = re.sub(r"[^a-z0-9]", "", str(name).lower())
                    aliases = {
                        "view": "views", "views": "views", "videoviews": "views",
                        "like": "likes", "likes": "likes",
                        "comment": "comments", "comments": "comments",
                        "share": "shares", "shares": "shares",
                        "follow": "follows", "follows": "follows",
                        "newfollowers": "follows", "followersgained": "follows",
                        "profileviews": "profile_views", "profileview": "profile_views",
                        "averagetimewatched": "averageTimeWatched",
                        "averagesecondswatched": "averageTimeWatched",
                    }
                    metrics[aliases.get(raw_name, str(name))] = numeric_value
            if metrics:
                data["posts"][post_id]["metrics"] = metrics
                data["posts"][post_id]["metrics_updated_at"] = post.get("metricsUpdatedAt")
                updated += 1
        save_learning_data(data)
        log(f"Buffer analytics sync complete: {updated} tracked posts updated from {len(edges)} sent posts.")
        if result.get("pageInfo", {}).get("hasNextPage"):
            log("Buffer returned more than 50 sent posts; only the newest page was checked this run.")
    except Exception as error:
        log(f"Analytics sync unavailable (publishing will continue): {error}")


# ============================================================
# DUPLICATE DETECTION
# ============================================================

def word_shingles(text, size=3):
    words = normalize(text).split()
    if len(words) < size:
        return set(words)
    return {
        tuple(words[i:i + size])
        for i in range(len(words) - size + 1)
    }


def is_duplicate_story(story, old_stories=None):
    candidate = normalize(story)
    if not candidate:
        return True

    if old_stories is None:
        old_stories = previous_stories()

    candidate_shingles = word_shingles(candidate)

    for old in old_stories:
        if not old:
            continue
        if candidate == old:
            log("Exact duplicate detected.")
            return True

        sequence_similarity = difflib.SequenceMatcher(None, candidate, old).ratio()
        if sequence_similarity >= 0.82:
            log(f"Very similar story detected (similarity {sequence_similarity:.2f}).")
            return True

        old_shingles = word_shingles(old)
        if candidate_shingles and old_shingles:
            overlap = len(candidate_shingles & old_shingles)
            union = len(candidate_shingles | old_shingles)
            similarity = overlap / union if union else 0
            if similarity >= 0.55:
                log(f"Repeated wording detected (similarity {similarity:.2f}).")
                return True

    return False


# ============================================================
# GROQ
# ============================================================

def ask_groq(prompt, temperature=0.8, max_tokens=1200):
    key = os.getenv("GROQ_API_KEY")
    if not key:
        raise RuntimeError("GROQ_API_KEY is missing.")

    body = {
        "model": GROQ_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "reasoning_effort": "low",
        "include_reasoning": False
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "User-Agent": "VerdictVault/3.1"
    }

    for attempt in range(1, 4):
        try:
            response = requests.post(GROQ_URL, headers=headers, json=body, timeout=120)
        except requests.RequestException as error:
            if attempt == 3:
                raise RuntimeError(f"Groq connection failed after 3 attempts: {error}") from error
            delay = min(5 * attempt, 15)
            log(f"Groq connection issue; retrying in {delay}s ({attempt}/3).")
            time.sleep(delay)
            continue

        if response.status_code == 429:
            detail = response.text[:2000]
            if attempt == 3:
                raise GroqRateLimitError(f"Groq rate limit persisted after 3 attempts: {detail}")
            retry_after = response.headers.get("retry-after")
            delay = None
            if retry_after:
                try:
                    delay = float(retry_after)
                except ValueError:
                    delay = None
            if delay is None:
                match = re.search(r"try again in\s*([0-9.]+)\s*(ms|s)", detail, re.I)
                if match:
                    delay = float(match.group(1)) / (1000 if match.group(2).lower() == "ms" else 1)
            # A tokens-per-minute window may stay full even when the error
            # reports a tiny retry delay, so wait for the minute window to roll.
            if "tokens per minute" in detail.lower() or "tpm" in detail.lower():
                delay = 60.0
            else:
                delay = max(5.0, min(delay if delay is not None else 10.0, 60.0))
            log(f"Groq rate limit reached; waiting {delay:.1f}s ({attempt}/3).")
            time.sleep(delay)
            continue

        if response.status_code != 200:
            raise RuntimeError(f"Groq error {response.status_code}: {response.text[:2000]}")

        data = response.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise RuntimeError(f"Unexpected Groq response: {data}")
        if not content or not content.strip():
            raise RuntimeError(f"Groq returned empty content: {data}")
        return content.strip()

    raise GroqRateLimitError("Groq rate limit prevented the request from completing.")


# ============================================================
# STORY GENERATION
# ============================================================

def candidate_learning_bonus(story):
    """Small evidence-based bonus for formats with better observed outcomes."""
    bonus = 0.0
    for dimension, label in (
        ("hook_style", detect_hook_style(story)),
        ("structure", detect_structure(story)),
        ("length_bucket", length_bucket(story)),
    ):
        scores = learning_dimension_scores(dimension)
        # Require repeated evidence before influencing selection.
        if label in scores and scores[label]["count"] >= 2 and len(scores) >= 2:
            values = [item["average"] for item in scores.values()]
            low, high = min(values), max(values)
            if high > low:
                bonus += ((scores[label]["average"] - low) / (high - low)) * 1.5
    return bonus


def new_story():
    old_stories = previous_stories()
    # Review actual recent published stories as well as archived source stories.
    recent_history = story_history_records(limit=12)
    used_names = previously_used_character_names()
    # Keep the full history for local duplicate checks, but send compact references
    # to Groq so the prompt stays below the model's 8,000-token request ceiling.
    prompt_name_limit = 100
    used_names_text = ", ".join(sorted(used_names)[:prompt_name_limit]) if used_names else "None detected"
    if len(used_names) > prompt_name_limit:
        used_names_text += f", and {len(used_names) - prompt_name_limit} additional protected names"
    recent_history_review = [
        {"story": index + 1, "distinctive_details": re.sub(r"\\s+", " ", story)[:260]}
        for index, story in enumerate(recent_history)
    ]
    variants = [
        ("dialogue_open", "Open with a short, natural line of dialogue that immediately reveals tension.", "escalating_conflict", "Let a small disagreement grow through two or three believable steps.", "A workplace or shared-responsibility dispute; invent a specific setting and stakes."),
        ("surprising_reveal", "Open with an unexpected discovery or consequence, without giving away the whole ending.", "delayed_reveal", "Build toward a meaningful detail that changes how the conflict is understood.", "A family or friendship disagreement involving an unexpected boundary or obligation."),
        ("direct_confession", "Open with a concise first-person admission that creates an immediate moral dilemma.", "confrontation_build", "Show how attempts to resolve the disagreement make the competing expectations clearer.", "A money, property, or planning dispute; avoid familiar wedding and inheritance clichés."),
        ("dilemma_open", "Make the second sentence frame two genuinely difficult choices.", "escalating_conflict", "Use distinct events and consequences rather than repeating the same argument.", "A roommate, neighbor, or community conflict with an unusual but plausible practical detail."),
    ]
    candidates = []
    for variant_index, (hook_name, hook_instruction, structure_name, structure_instruction, premise_instruction) in enumerate(variants, 1):
        prompt = f"""
Write one original Reddit-style AITA story.

REQUIREMENTS:
- Write in first person, but do NOT begin with a generic channel phrase such as 'Am I the jerk', 'I need advice', or 'This might sound'.
- The first sentence must be a concrete, emotionally specific hook (about 8–18 words) that reveals the central conflict or consequence without spoiling the resolution.
- Make the hook truthful to the story, specific rather than clickbait, and understandable with no prior context.
- Sound like a believable Reddit user, with realistic dialogue and specific details.
- Include a conflict where both sides have understandable feelings.
- Build toward a difficult decision or confrontation and end by asking whether the narrator was wrong.
- After the verdict question, add one short, natural final line inviting viewers to follow Verdict Vault for more daily dilemmas and verdicts. Do not sound desperate or repeat the same exact wording every time.
- The follow invitation must be the final spoken line, and the story itself must still feel complete.
- Aim for 330–380 words (the accepted range is {MIN_WORDS}–{MAX_WORDS}). Treat 380 as a hard writing target, not a minimum; stop as soon as the dilemma and verdict question are complete. Do not add filler, repeated context, or an epilogue.
- Suitable for a general audience. No graphic violence, sexual content, slurs, hate, self-harm, dangerous instructions, or cruelty toward children or animals.
- Do not claim to copy a real Reddit user. Do not include a title, explanation, commentary, or say the story is fictional.

FORMAT EXPERIMENT:
- Hook style: {hook_name}. {hook_instruction}
- Story structure: {structure_name}. {structure_instruction}
- Make the first sentence follow the requested hook style; do not use a fixed opening phrase.
- This is one experiment; do not combine all three formats.
- Premise direction: {premise_instruction}
- Create a completely fresh cast, setting, central conflict, and sequence of events.
- Review each compact story reference below before writing. Compare the people, relationships, setting, central problem, important objects, turning point, and resolution—not just matching wording. The full archived stories are also checked locally for duplicates.
- Do not reuse a prior story's plot, relationship setup, distinctive objects, reveal, sequence of events, or recognizable character.
- Do NOT use any previously used named character: {used_names_text}.
- Choose new names that are not in the used-name list, and vary the narrator's relationship to the other people (do not default to roommates or sisters).
- Avoid stock openings and repeated sentence templates; the premise, hook, cast, and conflict must feel distinct.

PERFORMANCE LEARNING:
{category_learning_guidance()}
Use analytics as weak guidance only. Do not force a format if it makes the story less believable.

PREVIOUSLY USED CHARACTER NAMES (do not reuse):
{used_names_text}

RECENT PUBLISHED AND ARCHIVED STORIES (read and compare before writing):
{json.dumps(recent_history_review, ensure_ascii=False)}

Return only the story.
"""
        log(f"Generating candidate {variant_index}/{len(variants)} ({hook_name}, {structure_name})...")
        try:
            story = clean_story(ask_groq(prompt, temperature=0.85, max_tokens=1400))
            words = word_count(story)
            opening_hook = extract_hook(story)
            if not opening_hook or len(opening_hook.split()) < 5:
                log(f"Candidate {variant_index} rejected: missing a usable opening hook.")
                continue
            if not MIN_WORDS <= words <= MAX_WORDS:
                log(f"Candidate {variant_index} rejected: {words} words.")
                continue
            if "this is a fictional story" in story.lower() or is_duplicate_story(story, old_stories):
                log(f"Candidate {variant_index} rejected: fictional disclaimer or duplicate.")
                continue
            reused_names = extract_character_names(story) & used_names
            if reused_names:
                log(
                    f"Candidate {variant_index} rejected: reused character name(s): "
                    + ", ".join(sorted(reused_names))
                )
                continue
            if not approved(story):
                log(f"Candidate {variant_index} rejected by safety filter.")
                continue
            quality = story_quality_score(story)
            learned_bonus = candidate_learning_bonus(story)
            hook_score = hook_quality_score(story)
            mini_ai_bonus = score_format(
                detect_hook_style(story),
                detect_structure(story),
                load_learning_data().get("posts", {})
            )
            total = quality + learned_bonus + hook_score + mini_ai_bonus
            candidates.append({
                "story": story, "quality": quality, "bonus": learned_bonus,
                "hook_score": hook_score, "mini_ai_bonus": mini_ai_bonus, "total": total
            })
            log(
                f"Candidate {variant_index} passed: quality {quality:.1f}/9, "
                f"hook {hook_score}/4, existing learning bonus {learned_bonus:.2f}, "
                f"local mini-AI bonus {mini_ai_bonus:.2f}."
            )
        except GroqRateLimitError:
            raise
        except Exception as error:
            log(f"Candidate {variant_index} failed: {error}")

    if not candidates:
        raise RuntimeError("All story candidates failed generation, originality, or safety checks.")

    # Small exploration chance prevents the system from always selecting the same format.
    if len(candidates) > 1 and random.random() < 0.20:
        selected = random.choice(candidates)
        log("Optimizer exploration: selected a passing candidate at random.")
    else:
        selected = max(candidates, key=lambda item: item["total"])
        log("Optimizer selected the highest-scoring passing candidate.")

    log(
        f"Selected story: quality {selected['quality']:.1f}/9, "
        f"learning bonus {selected['bonus']:.2f}, local mini-AI bonus {selected.get('mini_ai_bonus', 0):.2f}, "
        f"hook score {selected['hook_score']}/4, "
        f"hook={detect_hook_style(selected['story'])}, "
        f"structure={detect_structure(selected['story'])}, "
        f"length={length_bucket(selected['story'])}."
    )
    return selected["story"]


# ============================================================
# SAFETY FILTER
# ============================================================

def approved(story):
    fingerprint = normalize(story)
    if fingerprint in APPROVED_STORY_CACHE:
        log("Safety approval reused from this run; skipping duplicate check.")
        return True

    prompt = f"""
You are a strict safety reviewer for social media stories.

REJECT content involving:
- Graphic violence or gore.
- Sexual content or exploitation.
- Sexual content involving minors.
- Hate speech or targeted harassment.
- Dangerous or illegal instructions.
- Self-harm encouragement.
- Exploitative abuse.
- Dangerous misinformation.
- Private identifying information.

Ordinary family arguments, relationship disagreements,
workplace conflicts, money disputes, and mild profanity are allowed.

When uncertain, reject.

Return exactly one word: OK or REJECT.

STORY:
{story}
"""
    for attempt in range(1, 3):
        try:
            result = ask_groq(prompt, temperature=0, max_tokens=160).strip().upper()
            log(f"Safety check response: {result!r}")
            if result == "OK":
                APPROVED_STORY_CACHE.add(fingerprint)
                return True
            if result == "REJECT":
                return False
            log(f"Invalid safety response. Retrying ({attempt}/2).")
        except GroqRateLimitError:
            raise
        except Exception as error:
            log(f"Safety check error: {error}")
            if attempt == 2:
                raise
            time.sleep(2)

    raise RuntimeError("Safety service returned an invalid response twice; refusing to guess.")


# ============================================================
# STORY SELECTION AND ARCHIVING
# ============================================================

def move_to_used(source, story, archive_name):
    if source and source.exists():
        destination = USED_DIR / source.name
        if destination.exists():
            destination = USED_DIR / f"{source.stem}_{int(time.time())}.txt"
        shutil.move(str(source), str(destination))
        log(f"Archived existing story: {destination.name}")
        return destination

    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", archive_name)
    destination = USED_DIR / f"{safe_name}.txt"
    if destination.exists():
        destination = USED_DIR / f"{safe_name}_{int(time.time())}.txt"
    destination.write_text(story.strip(), encoding="utf-8")
    log(f"Archived generated story: {destination.name}")
    return destination


def get_story():
    files = existing_stories()
    random.shuffle(files)
    history = previous_stories()

    for selected in files:
        story = selected.read_text(encoding="utf-8", errors="ignore").strip()
        if not story:
            log(f"Skipping empty story: {selected.name}")
            move_to_used(selected, story, selected.stem)
            continue
        if is_duplicate_story(story, history):
            log(f"Skipping previously used story: {selected.name}")
            move_to_used(selected, story, selected.stem)
            continue
        log(f"Using story file: {selected.name}")
        return story, selected

    log("No unused stories found. Generating a new story.")
    return new_story(), None


# ============================================================
# EDGE TTS NARRATION
# ============================================================

def make_audio(story, output_wav):
    log(f"Generating narration with {TTS_VOICE} (rate {TTS_RATE})...")
    temp_mp3 = output_wav.with_suffix(".mp3")

    try:
        for attempt in range(1, TTS_ATTEMPTS + 1):
            try:
                communicate = edge_tts.Communicate(story, TTS_VOICE, rate=TTS_RATE)
                asyncio.run(communicate.save(str(temp_mp3)))

                if not temp_mp3.exists() or temp_mp3.stat().st_size == 0:
                    raise RuntimeError("Edge TTS returned no audio.")
                break
            except Exception as error:
                temp_mp3.unlink(missing_ok=True)
                if attempt == TTS_ATTEMPTS:
                    raise RuntimeError(
                        f"Edge TTS failed after {TTS_ATTEMPTS} attempts: {error}"
                    ) from error
                log(f"Narration attempt {attempt} failed: {error}")
                time.sleep(5 * attempt)

        run_command([
            "ffmpeg", "-y", "-i", temp_mp3,
            "-ac", "1", "-ar", "16000",
            "-c:a", "pcm_s16le", output_wav
        ])
    finally:
        temp_mp3.unlink(missing_ok=True)

    if not output_wav.exists() or output_wav.stat().st_size == 0:
        raise RuntimeError("Narration audio file was not created.")
    return output_wav


# ============================================================
# AUDIO / WHISPERX ALIGNMENT
# ============================================================

def get_duration(media_file):
    result = run_command([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        media_file
    ])
    return float(result.stdout.strip())


def load_alignment_model():
    global _ALIGNMENT_MODEL, _ALIGNMENT_METADATA
    if _ALIGNMENT_MODEL is None:
        log("Loading WhisperX English alignment model...")
        _ALIGNMENT_MODEL, _ALIGNMENT_METADATA = whisperx.load_align_model(
            language_code="en",
            device=ALIGNMENT_DEVICE
        )
        log("WhisperX alignment model loaded.")
    return _ALIGNMENT_MODEL, _ALIGNMENT_METADATA


def align_story_to_audio(story, audio_file):
    duration = get_duration(audio_file)
    if duration <= 0:
        raise RuntimeError("Audio duration is invalid.")

    model, metadata = load_alignment_model()
    log("Aligning story words to the actual narration audio...")

    # WhisperX alignment expects decoded audio, not the filename string.
    audio = whisperx.load_audio(str(audio_file))
    transcript_segments = [{
        "start": 0.0,
        "end": duration,
        "text": story.strip()
    }]

    result = whisperx.align(
        transcript_segments,
        model,
        metadata,
        audio,
        ALIGNMENT_DEVICE,
        return_char_alignments=False
    )

    word_segments = result.get("word_segments", [])
    valid_words = [
        item for item in word_segments
        if item.get("word")
        and item.get("start") is not None
        and item.get("end") is not None
        and float(item["end"]) > float(item["start"])
    ]

    if not valid_words:
        raise RuntimeError(
            "WhisperX did not return usable word timestamps. "
            "Refusing to render unsynchronized captions."
        )

    log(f"WhisperX aligned {len(valid_words)} words from a {word_count(story)}-word story.")
    return valid_words, duration


# ============================================================
# CAPTIONS
# ============================================================

HIGHLIGHT_WORDS = {
    "but", "secret", "lied", "lying", "cheated", "caught", "stole",
    "stolen", "money", "wedding", "divorce", "pregnant", "husband",
    "wife", "family", "mother", "father", "sister", "brother", "boss",
    "rent", "birthday", "refused", "invited", "truth", "never", "always",
    "everyone", "wrong", "angry", "texted", "called", "discovered",
    "finally", "actually", "betrayed", "ignored", "uninvited"
}


def ass_timestamp(seconds):
    total = max(0, int(round(seconds * 100)))
    hours = total // 360000
    minutes = (total // 6000) % 60
    secs = (total // 100) % 60
    centiseconds = total % 100
    return f"{hours}:{minutes:02}:{secs:02}.{centiseconds:02}"


def make_ass_caption(words):
    output = []
    for word in words:
        safe_word = str(word).replace("{", "").replace("}", "").replace("\\", "")
        clean = re.sub(r"[^a-zA-Z']", "", safe_word).lower()
        if clean in HIGHLIGHT_WORDS:
            output.append(r"{\c&H0000FFFF&\b1}" + safe_word.upper() + r"{\c&H00FFFFFF&\b1}")
        else:
            output.append(safe_word.upper())
    return " ".join(output)


def make_caption_groups(word_segments, max_words=CAPTION_WORDS):
    groups = []
    for index in range(0, len(word_segments), max_words):
        chunk = word_segments[index:index + max_words]
        words = [item["word"].strip() for item in chunk if item.get("word", "").strip()]
        if not words:
            continue

        start = float(chunk[0]["start"])
        end = float(chunk[-1]["end"])
        if end > start:
            groups.append({"words": words, "start": start, "end": end})
    return groups


def create_ass_from_alignment(word_segments, duration, output_ass):
    groups = make_caption_groups(word_segments)
    if not groups:
        raise RuntimeError("No caption groups could be created.")

    lines = [
        "[Script Info]",
        "Title: Word-Synchronized Captions",
        "ScriptType: v4.00+",
        "PlayResX: 1080",
        "PlayResY: 1920",
        "WrapStyle: 2",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,DejaVu Sans,{CAPTION_FONT_SIZE},&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,6,2,2,60,60,{CAPTION_BOTTOM_MARGIN},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"
    ]

    previous_end = 0.0
    written = 0

    for group in groups:
        start = max(0.0, group["start"], previous_end)
        end = min(duration, group["end"])
        if end <= start:
            continue

        caption = make_ass_caption(group["words"])
        lines.append(
            f"Dialogue: 0,{ass_timestamp(start)},{ass_timestamp(end)},"
            f"Default,,0,0,0,,{caption}"
        )
        previous_end = end
        written += 1

    if written == 0:
        raise RuntimeError("All caption groups had invalid timing.")

    output_ass.write_text("\n".join(lines), encoding="utf-8")
    log(f"Created {written} timestamped caption groups.")
    return output_ass


# ============================================================
# VIDEO RENDERING
# ============================================================

def make_video(story, audio_file, output_file):
    global LAST_BACKGROUND_METADATA
    log("Preparing video, multi-clip background sequence, story card, and synchronized captions...")
    word_segments, duration = align_story_to_audio(story, audio_file)
    subtitle_file = output_file.with_suffix(".ass")
    create_ass_from_alignment(word_segments, duration, subtitle_file)

    selected_clips, LAST_BACKGROUND_METADATA = choose_backgrounds(
        story, BACKGROUND_VIDEO, count=5
    )
    log(f"Selected {len(selected_clips)} approved background clip(s).")
    if not selected_clips:
        raise RuntimeError(
            "No approved background footage found. Add rights-cleared clips to footage_library.json."
        )
    result = render_video(story, audio_file, subtitle_file, output_file, selected_clips)
    log(f"Video created: {result.name}")
    return result


# ============================================================
# CLOUDINARY
# ============================================================

def _compress_for_cloudinary(source_file, target_file, width=1080, crf=28):
    """Create a smaller H.264/AAC upload copy while preserving vertical video."""
    command = [
        "ffmpeg", "-y", "-i", str(source_file),
        "-vf", f"scale={width}:-2:force_original_aspect_ratio=decrease,pad={width}:{int(width*16/9)}:(ow-iw)/2:(oh-ih)/2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
        "-maxrate", "2500k" if width >= 1080 else "1400k",
        "-bufsize", "5000k" if width >= 1080 else "2800k",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart", str(target_file)
    ]
    run_command(command)
    if not target_file.is_file() or target_file.stat().st_size == 0:
        raise RuntimeError("FFmpeg did not create a compressed Cloudinary upload copy.")
    return target_file


def upload_cloudinary(video_file):
    cloud_name = os.getenv("CLOUDINARY_CLOUD_NAME")
    upload_preset = os.getenv("CLOUDINARY_UPLOAD_PRESET")
    if not cloud_name or not upload_preset:
        raise RuntimeError("CLOUDINARY_CLOUD_NAME or CLOUDINARY_UPLOAD_PRESET is missing.")

    video_file = Path(video_file)
    original_size = video_file.stat().st_size
    log(f"Uploading video to Cloudinary ({original_size / (1024 * 1024):.1f} MB)...")
    url = f"https://api.cloudinary.com/v1_1/{cloud_name}/video/upload"
    upload_file = video_file
    compressed_file = video_file.with_name(video_file.stem + "_cloudinary_upload.mp4")

    def send_upload(path):
        with open(path, "rb") as file:
            return requests.post(
                url,
                data={"upload_preset": upload_preset},
                files={"file": (path.name, file, "video/mp4")},
                timeout=300
            )

    response = send_upload(upload_file)
    if response.status_code == 413:
        log("Cloudinary rejected the original file with HTTP 413; compressing and retrying at 1080p...")
        _compress_for_cloudinary(video_file, compressed_file, width=1080, crf=28)
        log(f"Compressed upload copy: {compressed_file.stat().st_size / (1024 * 1024):.1f} MB.")
        response = send_upload(compressed_file)

    if response.status_code == 413:
        log("Cloudinary still rejected the 1080p copy; creating a smaller 720p upload copy...")
        _compress_for_cloudinary(video_file, compressed_file, width=720, crf=30)
        log(f"720p upload copy: {compressed_file.stat().st_size / (1024 * 1024):.1f} MB.")
        response = send_upload(compressed_file)

    if response.status_code not in (200, 201):
        raise RuntimeError(f"Cloudinary error {response.status_code}: {response.text[:2000]}")

    data = response.json()
    video_url = data.get("secure_url")
    if not video_url:
        raise RuntimeError(f"Cloudinary did not return a video URL: {data}")

    log("Cloudinary upload successful.")
    return video_url


# ============================================================
# BUFFER
# ============================================================

def buffer_request(query):
    key = os.getenv("BUFFER_API_KEY")
    if not key:
        raise RuntimeError("BUFFER_API_KEY is missing.")

    response = requests.post(
        "https://api.buffer.com",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}"
        },
        json={"query": query},
        timeout=90
    )

    if response.status_code != 200:
        raise RuntimeError(f"Buffer HTTP error {response.status_code}: {response.text[:2000]}")

    data = response.json()
    if data.get("errors"):
        raise RuntimeError(f"Buffer GraphQL error: {data['errors']}")
    return data.get("data", {})


def get_buffer_channels():
    """Return the connected Buffer channels for the configured organization."""
    organization_query = """
    query {
      account {
        organizations {
          id
          name
        }
      }
    }
    """
    data = buffer_request(organization_query)
    organizations = data.get("account", {}).get("organizations", [])
    if not organizations:
        raise RuntimeError("No Buffer organization was found.")

    configured_organization_id = os.getenv("BUFFER_ORGANIZATION_ID")
    selected_organizations = (
        [org for org in organizations if org.get("id") == configured_organization_id]
        if configured_organization_id
        else organizations
    )
    if configured_organization_id and not selected_organizations:
        raise RuntimeError("BUFFER_ORGANIZATION_ID was not found in this Buffer account.")

    all_channels = []
    for organization in selected_organizations:
        organization_literal = json.dumps(organization["id"])
        channel_query = f"""
        query {{
          channels(input: {{ organizationId: {organization_literal} }}) {{
            id
            name
            service
          }}
        }}
        """
        org_channels = buffer_request(channel_query).get("channels", [])
        log(
            f"Buffer organization '{organization.get('name')}' "
            f"({organization.get('id')}) returned {len(org_channels)} channel(s): "
            + ", ".join(
                f"{channel.get('name')} [service={channel.get('service')}, id={channel.get('id')}]"
                for channel in org_channels
            )
        )
        all_channels.extend(org_channels)

    return all_channels


def get_tiktok_channel(channels=None):
    """Find TikTok without accidentally selecting another connected platform."""
    log("Finding TikTok channel in Buffer...")
    channels = get_buffer_channels() if channels is None else channels
    requested_id = os.getenv("BUFFER_TIKTOK_CHANNEL_ID") or os.getenv("BUFFER_CHANNEL_ID")

    if requested_id:
        for channel in channels:
            if channel.get("id") == requested_id:
                return channel["id"]
        raise RuntimeError("The configured TikTok channel ID was not found in this Buffer organization.")

    for channel in channels:
        if str(channel.get("service", "")).lower() == "tiktok":
            log(f"Found TikTok channel: {channel.get('name')}")
            return channel["id"]

    raise RuntimeError(
        "No TikTok channel found in Buffer. Connect TikTok to Buffer "
        "or set BUFFER_TIKTOK_CHANNEL_ID."
    )


def get_youtube_channel(channels=None):
    """Find the connected YouTube channel; Shorts are uploaded as vertical videos."""
    channels = get_buffer_channels() if channels is None else channels
    requested_id = os.getenv("BUFFER_YOUTUBE_CHANNEL_ID")

    if requested_id:
        for channel in channels:
            if channel.get("id") == requested_id:
                return channel["id"]
        raise RuntimeError("BUFFER_YOUTUBE_CHANNEL_ID was not found in this Buffer organization.")

    for channel in channels:
        service = str(channel.get("service", "")).lower().replace("-", "_")
        if "youtube" in service:
            log(f"Found YouTube channel for Shorts: {channel.get('name')} ({channel.get('service')})")
            return channel["id"]

    log("YouTube channel not found in Buffer; this run will post to TikTok only.")
    return None


def youtube_title_from_story(story):
    """Build a valid, readable YouTube title from the story's opening."""
    text = re.sub(r"\s+", " ", str(story or "")).strip()
    first = re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0].strip()
    title = first if first else "Am I the Jerk? Reddit Story"
    title = re.sub(r"[<>]", "", title)
    title = re.sub(r"\s+", " ", title).strip(" -:|")
    return (title or "Am I the Jerk? Reddit Story")[:100].rstrip()


def post_to_buffer(video_url, story, background_metadata=None):
    """Try each connected platform independently; Buffer limits must not stop video generation."""
    targets = []
    try:
        channels = get_buffer_channels()
    except Exception as error:
        log(f"Buffer channel discovery failed; skipping all publishing for this video: {error}")
        return []

    try:
        tiktok_channel_id = get_tiktok_channel(channels)
        if tiktok_channel_id:
            targets.append(("TikTok", tiktok_channel_id))
    except Exception as error:
        log(f"TikTok unavailable in Buffer; skipping TikTok for this video: {error}")

    try:
        youtube_channel_id = get_youtube_channel(channels)
        if youtube_channel_id:
            targets.append(("YouTube Shorts", youtube_channel_id))
    except Exception as error:
        log(f"YouTube Shorts unavailable in Buffer; skipping YouTube for this video: {error}")

    if not targets:
        log("No eligible Buffer destinations; keeping the generated video and continuing.")
        return []

    # No AI disclaimer is inserted here. Add your disclosure in the
    # platform description yourself, as you already do.
    base_caption = (
        "Am I the jerk? Let me know what you think. "
        "#aita #redditstories #storytime #reddit"
    )
    # choose_backgrounds returns a list of metadata dictionaries (one per clip).
    # Accept a single dictionary too, for compatibility with older callers.
    if isinstance(background_metadata, dict):
        background_items = [background_metadata]
    elif isinstance(background_metadata, list):
        background_items = [item for item in background_metadata if isinstance(item, dict)]
    else:
        background_items = []

    credit_lines = list(dict.fromkeys(
        str(item.get("credit_line")).strip()
        for item in background_items
        if item.get("credit_line")
    ))
    if credit_lines:
        base_caption += "\nBackground footage: " + " | ".join(credit_lines)

    if POST_LIVE:
        log("POST_LIVE is yes. Adding posts to Buffer queues.")
        save_to_draft = "false"
    else:
        log("POST_LIVE is no. Creating Buffer drafts for review.")
        save_to_draft = "true"

    accepted_posts = []
    failures = []
    for platform, channel_id in targets:
        caption = base_caption
        if platform == "YouTube Shorts":
            caption += "\n#Shorts"
            youtube_title = youtube_title_from_story(story)
            # YouTube requires title and category metadata for automatic publishing.
            youtube_metadata = f"""
              metadata: {{
                youtube: {{
                  title: {json.dumps(youtube_title)}
                  categoryId: "22"
                }}
              }}
            """
            log(f"YouTube Shorts metadata: title={youtube_title!r}, category=People & Blogs (22)")
        else:
            youtube_metadata = ""

        mutation = f"""
        mutation {{
          createPost(
            input: {{
              text: {json.dumps(caption)}
              channelId: {json.dumps(channel_id)}
              schedulingType: automatic
              mode: addToQueue
              saveToDraft: {save_to_draft}
              {youtube_metadata}
              assets: [
                {{
                  video: {{
                    url: {json.dumps(video_url)}
                    metadata: {{ thumbnailOffset: 2000 }}
                  }}
                }}
              ]
            }}
          ) {{
            ... on PostActionSuccess {{
              post {{
                id
                text
                status
              }}
            }}
            ... on MutationError {{
              message
            }}
          }}
        }}
        """

        try:
            log(f"Sending video to Buffer for {platform}...")
            data = buffer_request(mutation)
            result = data.get("createPost", {})
            if result.get("message"):
                raise RuntimeError(result["message"])
            post = result.get("post")
            if not post:
                raise RuntimeError(f"Unexpected Buffer response: {data}")
            log(f"{platform} accepted post: {post.get('id')} (status: {post.get('status')})")
            accepted_posts.append({"platform": platform, **post})
        except Exception as error:
            failures.append(f"{platform}: {error}")
            log(f"{platform} Buffer submission failed: {error}")

    if failures:
        log("Some platform submissions failed; successful posts were retained: " + " | ".join(failures))
    if not accepted_posts:
        log("Buffer did not accept this video on any platform. Video generation is still successful; keeping the MP4 locally.")
    return accepted_posts


# ============================================================
# VIDEO PIPELINE
# ============================================================

def create_one_video(index, args):
    log("=" * 50)
    log(f"Starting video {index}")
    log("=" * 50)

    story, source_file = get_story()
    log(f"Story length: {word_count(story)} words")
    log(f"Pre-publication quality score: {story_quality_score(story):.1f}/9; category: {classify_story(story)}")

    if not approved(story):
        if source_file:
            move_to_used(source_file, story, source_file.stem)
        raise RuntimeError("Story failed the safety filter.")

    base_name = f"aita_{int(time.time())}_{index}"
    audio_file = OUTPUT_DIR / f"{base_name}.wav"
    video_file = OUTPUT_DIR / f"{base_name}.mp4"
    text_file = OUTPUT_DIR / f"{base_name}.txt"

    text_file.write_text(story, encoding="utf-8")

    # Archive after approval so the same story is not selected again
    # if audio generation, rendering, or upload fails.
    move_to_used(source_file, story, base_name)

    make_audio(story, audio_file)
    make_video(story, audio_file, video_file)

    if args.post:
        try:
            video_url = upload_cloudinary(video_file)
            posts = post_to_buffer(video_url, story, LAST_BACKGROUND_METADATA)
            for post in posts:
                record_published_post(post.get("id"), story, LAST_BACKGROUND_METADATA)
                log(f"{post.get('platform')} post created successfully: {post.get('id')}")
            if posts:
                video_file.unlink(missing_ok=True)
            else:
                log(f"No Buffer posts were created. Keeping generated video at: {video_file}")
        except Exception as error:
            # A publishing/upload problem must not invalidate a successfully rendered video.
            log(f"Publishing step failed after video generation; keeping video at {video_file}: {error}")

    log(f"Finished video {index}")
    return video_file


# ============================================================
# MAIN
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="AITA Reddit-style video generator")
    parser.add_argument("--count", type=int, default=1, help="Number of videos to generate")
    parser.add_argument("--post", action="store_true", help="Upload video and send it to Buffer")
    args = parser.parse_args()

    if args.count < 1:
        raise RuntimeError("--count must be at least 1.")

    log(f"Using Groq model: {GROQ_MODEL}")
    log(f"Live posting enabled: {POST_LIVE}")
    log(f"Videos requested: {args.count}")
    log(f"WhisperX alignment device: {ALIGNMENT_DEVICE}")

    if args.post:
        required = [
            "GROQ_API_KEY",
            "BUFFER_API_KEY",
            "CLOUDINARY_CLOUD_NAME",
            "CLOUDINARY_UPLOAD_PRESET"
        ]
        missing = [name for name in required if not os.getenv(name)]
        if missing:
            raise RuntimeError(
                "Missing required environment variables: " + ", ".join(missing)
            )

    if args.post:
        # Read any analytics Buffer has refreshed for earlier published videos.
        sync_buffer_analytics()

    successes = 0
    failures = 0

    for index in range(1, args.count + 1):
        try:
            create_one_video(index, args)
            successes += 1
        except Exception as error:
            failures += 1
            log(f"VIDEO {index} FAILED: {error}")

    log("=" * 50)
    log("RUN COMPLETE")
    log(f"Successful videos: {successes}")
    log(f"Failed videos: {failures}")
    log("=" * 50)

    if failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
