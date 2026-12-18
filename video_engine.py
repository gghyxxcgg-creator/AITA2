"""Verdict Vault 4.0 multi-clip vertical renderer."""
from __future__ import annotations
import math
import re
import subprocess
import textwrap
from pathlib import Path

from retention_engine import extract_hook

WIDTH, HEIGHT, FPS = 1080, 1920, 30

def _run(args):
    result = subprocess.run([str(x) for x in args], text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError("FFmpeg failed: " + result.stderr[-5000:])
    return result

def render_video(story, audio_file, subtitle_file, output_file, clips):
    """Render 9:16 video with rotating licensed footage and a Reddit-style story card."""
    audio_file, subtitle_file, output_file = map(Path, (audio_file, subtitle_file, output_file))
    clips = [Path(p) for p in clips if p and Path(p).is_file()]
    if not clips:
        raise RuntimeError("No approved background clips are available. Add licensed clips to footage_library.json.")

    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(audio_file)],
        text=True, capture_output=True
    )
    if probe.returncode or not probe.stdout.strip():
        raise RuntimeError("Could not determine narration duration.")
    duration = float(probe.stdout.strip())
    if duration <= 0:
        raise RuntimeError("Narration has invalid duration.")

    # Rotate clips through the full narration; each segment is independently cropped.
    segment = max(7.0, duration / max(1, len(clips)))
    inputs = []
    filters = []
    labels = []
    remaining = duration
    for i, clip in enumerate(clips):
        part = min(segment, remaining)
        if part <= 0:
            break
        inputs += ["-stream_loop", "-1", "-i", str(clip)]
        label = f"v{i}"
        filters.append(
            f"[{i}:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={WIDTH}:{HEIGHT},setsar=1,fps={FPS},trim=duration={part:.3f},"
            f"setpts=PTS-STARTPTS[{label}]"
        )
        labels.append(f"[{label}]")
        remaining -= part
    if remaining > 0.05:
        # Loop the final approved clip to cover the exact audio duration.
        i = len(labels)
        inputs += ["-stream_loop", "-1", "-i", str(clips[-1])]
        filters.append(
            f"[{i}:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={WIDTH}:{HEIGHT},setsar=1,fps={FPS},trim=duration={remaining:.3f},"
            f"setpts=PTS-STARTPTS[v{i}]"
        )
        labels.append(f"[v{i}]")
    filters.append("".join(labels) + f"concat=n={len(labels)}:v=1:a=0[base]")
    # Keep the opening hook in a compact, manually wrapped card.
    # FFmpeg drawtext does not reliably wrap long text by itself.
    # Show a concise, story-specific hook only during the opening beat.
    hook = extract_hook(story, max_words=14)
    card_lines = textwrap.wrap(hook, width=34, break_long_words=True, break_on_hyphens=False)[:3]
    card = "\n".join(card_lines)
    card = card.replace("\\", "").replace(":", "\\:").replace("'", "\\'").replace("%", "\\%")
    card_file = output_file.with_suffix(".card.txt")
    card_file.write_text(card, encoding="utf-8")
    card_path = str(card_file.resolve()).replace("\\", "/").replace(":", r"\:")
    sub_path = str(subtitle_file.resolve()).replace("\\", "/").replace(":", r"\:")
    card_height = 120 + len(card_lines) * 58
    filters.append(
        f"[base]drawbox=x=48:y=70:w=984:h={card_height}:color=black@0.78:t=fill:enable='between(t,0,4.5)',"
        f"drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf:"
        f"textfile='{card_path}':fontcolor=white:fontsize=42:line_spacing=14:"
        f"x=82:y=112:box=0:enable='between(t,0,4.5)',"
        f"subtitles='{sub_path}'[outv]"
    )
    filter_complex = ";".join(filters)
    # Each background clip contributes one FFmpeg input and one video label.
    # The narration WAV is appended after those clips, so its input index is
    # the number of labels (not len(inputs) divided by the argument count).
    narration_input_index = len(labels)
    cmd = ["ffmpeg", "-y", *inputs, "-i", str(audio_file),
           "-filter_complex", filter_complex,
           "-map", "[outv]", "-map", f"{narration_input_index}:a:0",
           "-t", f"{duration:.3f}", "-r", str(FPS),
           "-c:v", "libx264", "-preset", "medium", "-crf", "22",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart", str(output_file)]
    _run(cmd)
    if not output_file.is_file() or output_file.stat().st_size == 0:
        raise RuntimeError("Renderer did not create a video.")
    return output_file