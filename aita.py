
import os
import re
import sys
import json
import time
import shutil
import random
import argparse
import subprocess
from pathlib import Path

import requests


# ============================================================
# CONFIGURATION
# ============================================================

ROOT = Path(__file__).resolve().parent

STORIES_DIR = ROOT / "stories"
USED_DIR = STORIES_DIR / "used"
OUTPUT_DIR = ROOT / "output"
VOICES_DIR = ROOT / "voices"

VOICE_MODEL = VOICES_DIR / "en_US-ryan-high.onnx"

BACKGROUND_VIDEO = ROOT / "v24044gl0000dbdfdlnog65h3a6nmbcg.mp4"

GROQ_MODEL = os.getenv(
    "GROQ_MODEL",
    "openai/gpt-oss-120b"
)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

VIDEO_WIDTH = 1080
VIDEO_HEIGHT = 1920
VIDEO_FPS = 30

MIN_WORDS = 180
MAX_WORDS = 260

POST_LIVE = os.getenv("POST_LIVE", "no").strip().lower() == "yes"

for folder in (STORIES_DIR, USED_DIR, OUTPUT_DIR, VOICES_DIR):
    folder.mkdir(parents=True, exist_ok=True)


# ============================================================
# GENERAL HELPERS
# ============================================================

def log(message):
    print(f"[AITA] {message}", flush=True)


def run_command(command, input_text=None):
    result = subprocess.run(
        command,
        input=input_text,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE
    )

    if result.returncode != 0:
        raise RuntimeError(
            f"Command failed:\n{' '.join(map(str, command))}\n"
            f"{result.stderr[-3000:]}"
        )

    return result


def word_count(text):
    return len(re.findall(r"\b[\w']+\b", text))


def clean_story(text):
    text = text.strip()

    text = re.sub(
        r"^```(?:text)?\s*|\s*```$",
        "",
        text,
        flags=re.IGNORECASE
    )

    text = re.sub(
        r"^(story|aita story|title)\s*:\s*",
        "",
        text,
        flags=re.IGNORECASE
    )

    return text.strip()


def normalize(text):
    return re.sub(r"\s+", " ", text.lower()).strip()


def existing_stories():
    return sorted(
        file for file in STORIES_DIR.glob("*.txt")
        if file.is_file()
    )


def previous_stories():
    return [
        normalize(file.read_text(encoding="utf-8", errors="ignore"))
        for file in USED_DIR.glob("*.txt")
    ]


# ============================================================
# GROQ AI CONNECTION
# ============================================================

def ask_groq(prompt, temperature=0.8, max_tokens=1200):
    key = os.getenv("GROQ_API_KEY")

    if not key:
        raise RuntimeError("GROQ_API_KEY is missing.")

    body = {
        "model": GROQ_MODEL,
        "messages": [
            {
                "role": "user",
                "content": prompt
            }
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "reasoning_effort": "low",
        "include_reasoning": False
    }

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "User-Agent": "AITAStoryGenerator/1.0"
    }

    response = requests.post(
        GROQ_URL,
        headers=headers,
        json=body,
        timeout=120
    )

    if response.status_code != 200:
        raise RuntimeError(
            f"Groq error {response.status_code}: "
            f"{response.text[:2000]}"
        )

    data = response.json()

    try:
        content = data["choices"][0]["message"]["content"]

        if not content or not content.strip():
            raise RuntimeError(
                f"Groq returned empty content. Response: {data}"
            )

        return content.strip()

    except (KeyError, IndexError, TypeError):
        raise RuntimeError(
            f"Unexpected Groq response: {data}"
        )


# ============================================================
# STORY GENERATION
# ============================================================

def new_story():
    old_stories = previous_stories()

    prompt = f"""
Write one original Reddit-style AITA story.

The story must:
- Be written in first person.
- Start with exactly: Am I the jerk
- Sound like a believable person posting on Reddit.
- Have realistic dialogue and specific details.
- Include a conflict where both sides have understandable feelings.
- Build toward a difficult decision or confrontation.
- End with a question asking whether the narrator was wrong.
- Be between {MIN_WORDS} and {MAX_WORDS} words.
- Be suitable for a general audience.
- Avoid graphic violence, sexual content, slurs, hate, self-harm,
  dangerous instructions, or cruelty toward children or animals.
- Not claim to be copied from a real Reddit user.
- Do not include a title, explanation, or commentary.
- Do not say that the story is fictional.

Create a fresh and different situation.

Previously used story summaries:
{json.dumps(old_stories[-30:], ensure_ascii=False)}

Return only the story.
"""

    for attempt in range(5):
        log(f"Generating story (attempt {attempt + 1}/5)...")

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

        normalized = normalize(story)

        if any(
            normalized == old or normalized[:180] == old[:180]
            for old in old_stories
        ):
            log("Rejected: duplicate story.")
            continue

        return story

    raise RuntimeError("Could not generate an acceptable story after 5 attempts.")


# ============================================================
# STORY SAFETY FILTER
# ============================================================


def approved(story):
    prompt = f"""
You are a strict safety reviewer for social media stories.

Reject content involving:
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

Return exactly one word:
OK
or
REJECT

STORY:
{story}
"""

    for attempt in range(3):
        try:
            result = ask_groq(
                prompt,
                temperature=0,
                max_tokens=300
            )

            result = result.strip().upper()

            log(f"Safety check response: {result!r}")

            if result == "OK":
                return True

            if result == "REJECT":
                return False

            log(f"Invalid safety response. Retrying ({attempt + 1}/3).")

        except Exception as error:
            log(f"Safety check error: {error}")

    log("Safety check failed after 3 attempts. Rejecting story.")
    return False


    try:
        result = ask_groq(
            prompt,
            temperature=0,
            max_tokens=20
        )

        result = result.strip().upper()

        if result == "OK":
            return True

        log(f"Safety filter rejected story: {result[:100]}")
        return False

    except Exception as error:
        log(f"Safety check failed: {error}")
        return False


# ============================================================
# STORY SELECTION
# ============================================================

def get_story():
    files = existing_stories()

    if files:
        selected = random.choice(files)
        story = selected.read_text(encoding="utf-8").strip()

        log(f"Using story file: {selected.name}")

        return story, selected

    log("No unused stories found. Generating a new story.")

    story = new_story()

    return story, None


def move_to_used(source):
    if source and source.exists():
        destination = USED_DIR / source.name

        if destination.exists():
            destination = USED_DIR / f"{source.stem}_{int(time.time())}.txt"

        shutil.move(str(source), str(destination))
        log(f"Moved story to used: {destination.name}")


# ============================================================
# TEXT-TO-SPEECH
# ============================================================

def make_audio(story, output_wav):
    if not VOICE_MODEL.exists():
        raise FileNotFoundError(
            f"Piper voice model not found: {VOICE_MODEL}"
        )

    log("Generating narration with Piper...")

    run_command(
        [
            "piper",
            "--model",
            str(VOICE_MODEL),
            "--output_file",
            str(output_wav)
        ],
        input_text=story
    )

    if not output_wav.exists() or output_wav.stat().st_size == 0:
        raise RuntimeError("Piper did not create an audio file.")

    return output_wav


# ============================================================
# AUDIO / VIDEO HELPERS
# ============================================================

def get_duration(media_file):
    result = run_command([
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(media_file)
    ])

    return float(result.stdout.strip())



def make_caption_chunks(story, max_words=4):
    words = story.split()
    chunks = []

    for index in range(0, len(words), max_words):
        chunks.append(words[index:index + max_words])

    return chunks


def ass_timestamp(seconds):
    total = max(0, int(seconds * 100))
    hours = total // 360000
    minutes = (total // 6000) % 60
    secs = (total // 100) % 60
    centiseconds = total % 100

    return (
        f"{hours}:{minutes:02}:"
        f"{secs:02}.{centiseconds:02}"
    )


HIGHLIGHT_WORDS = {
    "but", "secret", "lied", "lying", "cheated",
    "caught", "stole", "stolen", "money", "wedding",
    "divorce", "pregnant", "husband", "wife", "family",
    "mother", "father", "sister", "brother", "boss",
    "rent", "birthday", "refused", "invited", "truth",
    "never", "always", "everyone", "wrong", "angry",
    "texted", "called", "discovered", "finally", "actually",
    "betrayed", "ignored", "uninvited"
}


def make_ass_caption(words):
    output = []

    for word in words:
        clean = re.sub(r"[^a-zA-Z']", "", word).lower()

        if clean in HIGHLIGHT_WORDS:
            output.append(
                r"{\c&H0000FFFF&\b1}" +
                word.upper() +
                r"{\c&H00FFFFFF&\b1}"
            )
        else:
            output.append(word.upper())

    return " ".join(output)


def create_ass(story, duration, output_ass):
    chunks = make_caption_chunks(story, max_words=4)

    total_words = max(1, word_count(story))
    elapsed = 0.0

    lines = [
        "[Script Info]",
        "Title: AITA Captions",
        "ScriptType: v4.00+",
        "PlayResX: 1080",
        "PlayResY: 1920",
        "WrapStyle: 2",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Default,DejaVu Sans,76,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,6,2,5,60,60,0,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"
    ]

    for words in chunks:
        chunk_text = " ".join(words)

        chunk_words = len(words)

        start = elapsed
        end = elapsed + duration * (chunk_words / total_words)

        elapsed = end

        caption = make_ass_caption(words)

        lines.append(
            f"Dialogue: 0,"
            f"{ass_timestamp(start)},"
            f"{ass_timestamp(end)},"
            f"Default,,0,0,0,,{caption}"
        )

    output_ass.write_text(
        "\n".join(lines),
        encoding="utf-8"
    )

    return output_ass



def make_video(story, audio_file, output_file):
    log("Preparing video and captions...")

    duration = get_duration(audio_file)

    if duration <= 0:
        raise RuntimeError("Audio duration is invalid.")

    subtitle_file = output_file.with_suffix(".ass")

    create_ass(story, duration, subtitle_file)

    subtitle_path = str(subtitle_file.resolve())
    subtitle_path = subtitle_path.replace("\\", "/")
    subtitle_path = subtitle_path.replace(":", "\\:")

    if BACKGROUND_VIDEO.exists():
        video_input = [
            "-stream_loop", "-1",
            "-i", str(BACKGROUND_VIDEO)
        ]

        video_filter = (
            f"scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}:"
            "force_original_aspect_ratio=increase,"
            f"crop={VIDEO_WIDTH}:{VIDEO_HEIGHT},"
            "eq=brightness=-0.20:saturation=0.85,"
            f"subtitles='{subtitle_path}'"
        )

    else:
        log("Background video not found. Using dark background.")

        video_input = [
            "-f", "lavfi",
            "-i",
            f"color=c=0x111111:s={VIDEO_WIDTH}x{VIDEO_HEIGHT}:r={VIDEO_FPS}"
        ]

        video_filter = f"subtitles='{subtitle_path}'"

    command = [
        "ffmpeg",
        "-y",
        *video_input,
        "-i", str(audio_file),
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
        str(output_file)
    ]

    log("Rendering vertical video...")

    run_command(command)

    if not output_file.exists() or output_file.stat().st_size == 0:
        raise RuntimeError("FFmpeg did not create the video.")

    log(f"Video created: {output_file.name}")

    return output_file


# ============================================================
# CLOUDINARY UPLOAD
# ============================================================

def upload_cloudinary(video_file):
    cloud_name = os.getenv("CLOUDINARY_CLOUD_NAME")
    upload_preset = os.getenv("CLOUDINARY_UPLOAD_PRESET")

    if not cloud_name or not upload_preset:
        raise RuntimeError(
            "CLOUDINARY_CLOUD_NAME or CLOUDINARY_UPLOAD_PRESET is missing."
        )

    log("Uploading video to Cloudinary...")

    url = (
        f"https://api.cloudinary.com/v1_1/"
        f"{cloud_name}/video/upload"
    )

    with open(video_file, "rb") as file:
        response = requests.post(
            url,
            data={
                "upload_preset": upload_preset
            },
            files={
                "file": (
                    video_file.name,
                    file,
                    "video/mp4"
                )
            },
            timeout=300
        )

    if response.status_code not in (200, 201):
        raise RuntimeError(
            f"Cloudinary error {response.status_code}: "
            f"{response.text[:2000]}"
        )

    data = response.json()

    video_url = data.get("secure_url")

    if not video_url:
        raise RuntimeError(
            f"Cloudinary did not return a video URL: {data}"
        )

    log("Cloudinary upload successful.")

    return video_url


# ============================================================
# BUFFER API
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
        json={
            "query": query
        },
        timeout=90
    )

    if response.status_code != 200:
        raise RuntimeError(
            f"Buffer HTTP error {response.status_code}: "
            f"{response.text[:2000]}"
        )

    data = response.json()

    if data.get("errors"):
        raise RuntimeError(
            f"Buffer GraphQL error: {data['errors']}"
        )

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

    organizations = (
        data.get("account", {}).get("organizations", [])
    )

    if not organizations:
        raise RuntimeError("No Buffer organization was found.")

    organization_id = os.getenv("BUFFER_ORGANIZATION_ID")

    if not organization_id:
        organization_id = organizations[0]["id"]

    channel_query = f"""
    query {{
      channels(input: {{ organizationId: "{organization_id}" }}) {{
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
            if channel["id"] == requested_id:
                return channel["id"]

        raise RuntimeError(
            "BUFFER_CHANNEL_ID was not found in this organization."
        )

    for channel in channels:
        if str(channel.get("service", "")).lower() == "tiktok":
            log(f"Found TikTok channel: {channel.get('name')}")
            return channel["id"]

    raise RuntimeError(
        "No TikTok channel found in Buffer. "
        "Connect TikTok to Buffer or set BUFFER_CHANNEL_ID."
    )


def post_to_buffer(video_url, story):
    channel_id = get_tiktok_channel()

    caption = (
        "Am I the jerk? Let me know what you think. "
        "#aita #redditstories #storytime #reddit"
    )

    # Test mode always creates a draft.
    # It cannot intentionally add a live post to the queue.
    if not POST_LIVE:
        log("POST_LIVE is no. Creating a Buffer draft.")

        mode = "addToQueue"
        save_to_draft = "true"

    else:
        log("POST_LIVE is yes. Adding post to Buffer queue.")

        mode = "addToQueue"
        save_to_draft = "false"

    mutation = f"""
    mutation {{
      createPost(
        input: {{
          text: {json.dumps(caption)}
          channelId: {json.dumps(channel_id)}
          schedulingType: automatic
          mode: {mode}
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
        raise RuntimeError(
            f"Buffer could not create post: {result['message']}"
        )

    post = result.get("post")

    if not post:
        raise RuntimeError(
            f"Unexpected Buffer response: {data}"
        )

    log(f"Buffer accepted post: {post.get('id')}")
    log(f"Buffer status: {post.get('status')}")

    return post


# ============================================================
# COMPLETE VIDEO PIPELINE
# ============================================================

def create_one_video(index):
    log("=" * 50)
    log(f"Starting video {index}")
    log("=" * 50)

    story, source_file = get_story()

    log(f"Story length: {word_count(story)} words")

    if not approved(story):
        if source_file:
            log("Moving rejected story out of the unused story folder.")
            move_to_used(source_file)

        raise RuntimeError("Story failed the safety filter.")

    timestamp_id = int(time.time())

    base_name = f"aita_{timestamp_id}_{index}"

    audio_file = OUTPUT_DIR / f"{base_name}.wav"
    video_file = OUTPUT_DIR / f"{base_name}.mp4"
    text_file = OUTPUT_DIR / f"{base_name}.txt"

    text_file.write_text(story, encoding="utf-8")

    make_audio(story, audio_file)

    make_video(
        story,
        audio_file,
        video_file
    )

    # Only upload/post when --post was provided.
    if ARGS.post:
        video_url = upload_cloudinary(video_file)

        post = post_to_buffer(
            video_url,
            story
        )

        log(f"Post created successfully: {post.get('id')}")

        # Keep the local MP4 until Buffer has accepted it.
        video_file.unlink(missing_ok=True)

    move_to_used(source_file)

    log(f"Finished video {index}")

    return video_file


# ============================================================
# MAIN
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="AITA Reddit-style video generator"
    )

    parser.add_argument(
        "--count",
        type=int,
        default=1,
        help="Number of videos to generate"
    )

    parser.add_argument(
        "--post",
        action="store_true",
        help="Upload video and send it to Buffer"
    )

    global ARGS
    ARGS = parser.parse_args()

    if ARGS.count < 1:
        raise RuntimeError("--count must be at least 1.")

    log(f"Using Groq model: {GROQ_MODEL}")
    log(f"Live posting enabled: {POST_LIVE}")
    log(f"Videos requested: {ARGS.count}")

    if ARGS.post:
        required = [
            "GROQ_API_KEY",
            "BUFFER_API_KEY",
            "CLOUDINARY_CLOUD_NAME",
            "CLOUDINARY_UPLOAD_PRESET"
        ]

        missing = [
            name for name in required
            if not os.getenv(name)
        ]

        if missing:
            raise RuntimeError(
                "Missing required environment variables: "
                + ", ".join(missing)
            )

    successes = 0
    failures = 0

    for index in range(1, ARGS.count + 1):
        try:
            create_one_video(index)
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
