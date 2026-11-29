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


# ============================================================
# CONFIGURATION
# ============================================================

ROOT = Path(__file__).resolve().parent
STORIES_DIR = ROOT / "stories"
USED_DIR = STORIES_DIR / "used"
OUTPUT_DIR = ROOT / "output"

TTS_VOICE = os.getenv("TTS_VOICE", "en-US-ChristopherNeural")
TTS_RATE = os.getenv("TTS_RATE", "+10%")
TTS_ATTEMPTS = 4

BACKGROUND_VIDEO = ROOT / "v24044gl0000dbdfdlnog65h3a6nmbcg.mp4"

GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

VIDEO_WIDTH = 1080
VIDEO_HEIGHT = 1920
VIDEO_FPS = 30

MIN_WORDS = 180
MAX_WORDS = 260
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
    response = requests.post(
        GROQ_URL,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
            "User-Agent": "AITAStoryGenerator/1.0"
        },
        json=body,
        timeout=120
    )

    if response.status_code != 200:
        raise RuntimeError(
            f"Groq error {response.status_code}: {response.text[:2000]}"
        )

    data = response.json()
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise RuntimeError(f"Unexpected Groq response: {data}")

    if not content or not content.strip():
        raise RuntimeError(f"Groq returned empty content: {data}")
    return content.strip()


# ============================================================
# STORY GENERATION
# ============================================================

def new_story():
    old_stories = previous_stories()
    recent_history = old_stories[-10:]

    prompt = f"""
Write one original Reddit-style AITA story.

REQUIREMENTS:
- Write in first person.
- Start exactly with: Am I the jerk
- Sound like a believable Reddit user.
- Include realistic dialogue and specific details.
- Include a conflict where both sides have understandable feelings.
- Build toward a difficult decision or confrontation.
- End by asking whether the narrator was wrong.
- Be between {MIN_WORDS} and {MAX_WORDS} words.
- Be suitable for a general audience.
- Avoid graphic violence, sexual content, slurs, hate,
  self-harm, dangerous instructions, and cruelty toward
  children or animals.
- Do not claim to copy a real Reddit user.
- Do not include a title, explanation, or commentary.
- Do not say that the story is fictional.

ORIGINALITY:
Create a genuinely different situation. Vary relationships,
locations, family situations, workplace situations, money disputes,
social situations, conflicts, decisions, and endings.
Do not reuse the same plot with different names.

Previously used stories (for originality reference):
{json.dumps(recent_history, ensure_ascii=False)}

Return only the story.
"""

    for attempt in range(1, MAX_STORY_ATTEMPTS + 1):
        log(f"Generating story (attempt {attempt}/{MAX_STORY_ATTEMPTS})...")
        story = clean_story(ask_groq(prompt))
        words = word_count(story)

        if not story.lower().startswith("am i the jerk"):
            log("Rejected: incorrect opening.")
            continue
        if not MIN_WORDS <= words <= MAX_WORDS:
            log(f"Rejected: story has {words} words.")
            continue
        if "this is a fictional story" in story.lower():
            log("Rejected: unwanted fictional-story phrase.")
            continue
        if is_duplicate_story(story, old_stories):
            log("Rejected: duplicate or overly similar story.")
            continue

        log("Originality check passed.")
        return story

    raise RuntimeError("Could not generate a sufficiently original story after all attempts.")


# ============================================================
# SAFETY FILTER
# ============================================================

def approved(story):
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

    for attempt in range(1, 4):
        try:
            result = ask_groq(prompt, temperature=0, max_tokens=500).strip().upper()
            log(f"Safety check response: {result!r}")
            if result == "OK":
                return True
            if result == "REJECT":
                return False
            log(f"Invalid safety response. Retrying ({attempt}/3).")
        except Exception as error:
            log(f"Safety check error: {error}")

    log("Safety check failed. Rejecting story.")
    return False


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
    log("Preparing video and synchronized captions...")
    word_segments, duration = align_story_to_audio(story, audio_file)

    subtitle_file = output_file.with_suffix(".ass")
    create_ass_from_alignment(word_segments, duration, subtitle_file)

    subtitle_path = str(subtitle_file.resolve()).replace("\\", "/")
    subtitle_path = subtitle_path.replace(":", r"\:")
    # Escape apostrophes for FFmpeg's subtitles filter argument.
    subtitle_path = subtitle_path.replace("'", r"\'")

    if BACKGROUND_VIDEO.exists():
        video_input = ["-stream_loop", "-1", "-i", BACKGROUND_VIDEO]
        video_filter = (
            f"scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={VIDEO_WIDTH}:{VIDEO_HEIGHT},"
            "eq=brightness=-0.20:saturation=0.85,"
            f"subtitles='{subtitle_path}'"
        )
    else:
        log("Background video not found. Using dark background.")
        video_input = [
            "-f", "lavfi", "-i",
            f"color=c=0x111111:s={VIDEO_WIDTH}x{VIDEO_HEIGHT}:r={VIDEO_FPS}"
        ]
        video_filter = f"subtitles='{subtitle_path}'"

    command = [
        "ffmpeg", "-y",
        *video_input,
        "-i", audio_file,
        "-vf", video_filter,
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-t", str(duration),
        "-r", str(VIDEO_FPS),
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", "22",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "192k",
        "-movflags", "+faststart",
        output_file
    ]

    log("Rendering vertical video...")
    run_command(command)

    if not output_file.exists() or output_file.stat().st_size == 0:
        raise RuntimeError("FFmpeg did not create the video.")
    log(f"Video created: {output_file.name}")
    return output_file


# ============================================================
# CLOUDINARY
# ============================================================

def upload_cloudinary(video_file):
    cloud_name = os.getenv("CLOUDINARY_CLOUD_NAME")
    upload_preset = os.getenv("CLOUDINARY_UPLOAD_PRESET")
    if not cloud_name or not upload_preset:
        raise RuntimeError("CLOUDINARY_CLOUD_NAME or CLOUDINARY_UPLOAD_PRESET is missing.")

    log("Uploading video to Cloudinary...")
    url = f"https://api.cloudinary.com/v1_1/{cloud_name}/video/upload"

    with open(video_file, "rb") as file:
        response = requests.post(
            url,
            data={"upload_preset": upload_preset},
            files={"file": (video_file.name, file, "video/mp4")},
            timeout=300
        )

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


def get_tiktok_channel():
    log("Finding TikTok channel in Buffer...")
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

    organization_id = os.getenv("BUFFER_ORGANIZATION_ID") or organizations[0]["id"]

    # JSON encoding safely quotes the organization ID for GraphQL.
    organization_literal = json.dumps(organization_id)
    channel_query = f"""
    query {{
      channels(input: {{ organizationId: {organization_literal} }}) {{
        id
        name
        service
      }}
    }}
    """
    data = buffer_request(channel_query)
    channels = data.get("channels", [])
    requested_id = os.getenv("BUFFER_CHANNEL_ID")

    if requested_id:
        for channel in channels:
            if channel.get("id") == requested_id:
                return channel["id"]
        raise RuntimeError("BUFFER_CHANNEL_ID was not found in this organization.")

    for channel in channels:
        if str(channel.get("service", "")).lower() == "tiktok":
            log(f"Found TikTok channel: {channel.get('name')}")
            return channel["id"]

    raise RuntimeError(
        "No TikTok channel found in Buffer. Connect TikTok to Buffer "
        "or set BUFFER_CHANNEL_ID."
    )


def post_to_buffer(video_url, story):
    channel_id = get_tiktok_channel()

    # No AI disclaimer is inserted here. Add your disclosure in the
    # TikTok description yourself, as you already do.
    caption = (
        "Am I the jerk? Let me know what you think. "
        "#aita #redditstories #storytime #reddit"
    )

    if POST_LIVE:
        log("POST_LIVE is yes. Adding post to Buffer queue.")
        save_to_draft = "false"
    else:
        log("POST_LIVE is no. Creating a Buffer draft.")
        save_to_draft = "true"

    mutation = f"""
    mutation {{
      createPost(
        input: {{
          text: {json.dumps(caption)}
          channelId: {json.dumps(channel_id)}
          schedulingType: automatic
          mode: addToQueue
          saveToDraft: {save_to_draft}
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

    log("Sending video to Buffer...")
    data = buffer_request(mutation)
    result = data.get("createPost", {})

    if result.get("message"):
        raise RuntimeError(f"Buffer could not create post: {result['message']}")

    post = result.get("post")
    if not post:
        raise RuntimeError(f"Unexpected Buffer response: {data}")

    log(f"Buffer accepted post: {post.get('id')}")
    log(f"Buffer status: {post.get('status')}")
    return post


# ============================================================
# VIDEO PIPELINE
# ============================================================

def create_one_video(index, args):
    log("=" * 50)
    log(f"Starting video {index}")
    log("=" * 50)

    story, source_file = get_story()
    log(f"Story length: {word_count(story)} words")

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
        video_url = upload_cloudinary(video_file)
        post = post_to_buffer(video_url, story)
        log(f"Post created successfully: {post.get('id')}")
        video_file.unlink(missing_ok=True)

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

