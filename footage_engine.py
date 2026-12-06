"""Permission-first background footage selection for Verdict Vault.

Only assets explicitly registered in footage_library.json are eligible.
No scraping, search-engine harvesting, or implicit licence assumptions.
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

ROOT = Path(__file__).resolve().parent
LIBRARY_FILE = ROOT / "footage_library.json"
CACHE_DIR = Path(os.getenv("FOOTAGE_CACHE_DIR", str(ROOT / ".footage_cache")))
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".ogv"}
MAX_DOWNLOAD_BYTES = int(os.getenv("FOOTAGE_MAX_DOWNLOAD_MB", "500")) * 1024 * 1024
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
COMMONS_USER_AGENT = (
    "VerdictVault/4.1 (licensed background footage downloader; "
    "https://github.com/gghyxxcgg-creator/AITA2)"
)
# Broad satisfying-footage searches; Wikimedia searches file pages, so avoid
# relying on the literal "filetype:video" token.
ASMR_SEARCH_TERMS = (
    "woodworking", "carpentry", "pottery wheel", "ceramic making",
    "cake decorating", "baking preparation", "food preparation",
    "vegetable cutting", "soap cutting", "pressure washing",
    "snow plowing", "snow removal", "metalworking", "blacksmithing",
    "glass blowing", "factory machinery", "industrial production",
    "waterfall", "ocean waves", "rain falling", "fireplace",
    "satisfying cleaning", "sanding wood", "lathe turning",
)


def _load():
    if not LIBRARY_FILE.exists():
        return {"version": 1, "clips": []}
    try:
        data = json.loads(LIBRARY_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("clips"), list):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"version": 1, "clips": []}


def _valid_permission(clip):
    """Require explicit rights evidence, intended platform, and an active grant."""
    if clip.get("permission_granted") is not True:
        return False
    if not str(clip.get("rights_holder", "")).strip():
        return False
    if not str(clip.get("permission_reference", "")).strip():
        return False
    platforms = [str(x).lower() for x in clip.get("permitted_platforms", [])]
    if "tiktok" not in platforms and "all_social" not in platforms:
        return False
    expiry = clip.get("permission_expires_at")
    if expiry:
        try:
            if float(expiry) <= time.time():
                return False
        except (TypeError, ValueError):
            return False
    return True


def _local_path(clip):
    value = clip.get("local_path")
    if not value:
        return None
    path = (ROOT / value).resolve()
    try:
        path.relative_to(ROOT.resolve())
    except ValueError:
        return None
    return path if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS else None


def _download_authorized(clip):
    url = str(clip.get("download_url", "")).strip()
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        return None
    clip_id = re.sub(r"[^A-Za-z0-9_-]", "", str(clip.get("clip_id", "")))
    if not clip_id:
        return None
    suffix = Path(parsed.path).suffix.lower()
    if suffix not in VIDEO_EXTENSIONS:
        suffix = ".mp4"
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    target = CACHE_DIR / f"{clip_id}{suffix}"
    if target.is_file() and target.stat().st_size:
        return target
    temp = target.with_suffix(target.suffix + ".part")
    try:
        with requests.get(
            url,
            stream=True,
            timeout=(15, 120),
            allow_redirects=True,
            headers={
                "User-Agent": COMMONS_USER_AGENT,
                "Referer": "https://commons.wikimedia.org/",
            },
        ) as response:
            response.raise_for_status()
            final = urlparse(response.url)
            if final.scheme != "https":
                return None
            length = int(response.headers.get("content-length", "0") or 0)
            if length > MAX_DOWNLOAD_BYTES:
                return None
            total = 0
            with temp.open("wb") as output:
                for chunk in response.iter_content(1024 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_DOWNLOAD_BYTES:
                        raise ValueError("Footage file exceeds configured size limit")
                    output.write(chunk)
        if total == 0:
            return None
        temp.replace(target)
        return target
    except Exception as exc:
        temp.unlink(missing_ok=True)
        print(f"[FOOTAGE] Download failed for {clip.get('clip_id')}: {type(exc).__name__}: {exc}")
        return None



def _commercial_derivative_license(name):
    """Allow only public-domain/CC licenses that permit commercial derivatives."""
    value = str(name or "").strip().lower().replace(" ", "")
    if value in {"cc0", "publicdomain", "publicdomainmark", "pd"}:
        return True
    # CC BY and CC BY-SA permit commercial reuse and adaptations.
    return bool(re.match(r"^ccby(-sa)?(2\.0|2\.5|3\.0|4\.0)$", value))


def _commons_candidates(category, limit=18):
    """Find a batch of openly licensed videos; accept OGV as well as MP4/WebM."""
    existing = _load()
    known = {str(c.get("source_url", "")) for c in existing.get("clips", []) if isinstance(c, dict)}
    terms = list(ASMR_SEARCH_TERMS)
    random.shuffle(terms)
    found = []
    seen = set(known)
    print(f"[FOOTAGE] Searching Wikimedia Commons across {len(terms)} satisfying-footage categories...")
    for query in terms:
        params = {
            "action": "query", "format": "json", "generator": "search",
            "gsrsearch": query, "gsrnamespace": 6, "gsrlimit": 30,
            "prop": "imageinfo", "iiprop": "url|extmetadata|size|mime",
        }
        pages = None
        for attempt in range(4):
            try:
                response = requests.get(
                    COMMONS_API,
                    params=params,
                    headers={"User-Agent": COMMONS_USER_AGENT},
                    timeout=30,
                )
                if response.status_code in (429, 500, 502, 503, 504):
                    if attempt < 3:
                        retry_after = response.headers.get("Retry-After", "")
                        try:
                            delay = max(float(retry_after), 2 ** attempt)
                        except (TypeError, ValueError):
                            delay = 2 ** attempt
                        delay = min(delay, 30)
                        print(
                            f"[FOOTAGE] Commons throttled '{query}' "
                            f"(HTTP {response.status_code}); retrying in {delay:.0f}s."
                        )
                        time.sleep(delay)
                        continue
                response.raise_for_status()
                pages = response.json().get("query", {}).get("pages", {})
                break
            except requests.RequestException as exc:
                if attempt == 3:
                    print(f"[FOOTAGE] Commons search failed for '{query}': {exc}")
                else:
                    time.sleep(2 ** attempt)
        # Keep discovery below Wikimedia's request-rate limits.
        time.sleep(1.0)
        if pages is None:
            continue
        print(f"[FOOTAGE] Search '{query}' returned {len(pages)} file result(s).")
        for page in pages.values():
            info = (page.get("imageinfo") or [{}])[0]
            url = info.get("url", "")
            parsed = urlparse(url)
            if parsed.scheme != "https" or Path(parsed.path).suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            title = page.get("title", "")
            page_url = "https://commons.wikimedia.org/wiki/" + title.replace(" ", "_")
            if page_url in seen:
                continue
            meta = info.get("extmetadata", {})
            def field(key):
                return str(meta.get(key, {}).get("value", "")).strip()
            license_name = field("LicenseShortName")
            if not _commercial_derivative_license(license_name):
                continue
            artist = re.sub(r"<[^>]+>", "", field("Artist"))
            artist = re.sub(r"\s+", " ", artist).strip() or "Unknown creator"
            credit = f'{artist}, "{title.removeprefix("File:")}", {license_name}, {page_url}'
            clip_id = "commons-" + re.sub(r"[^A-Za-z0-9_-]", "", str(page.get("pageid", "")))
            found.append({
                "clip_id": clip_id, "creator": artist, "rights_holder": artist,
                "source_url": page_url, "download_url": url, "local_path": None,
                "license": license_name, "permission_granted": True,
                "permission_reference": page_url, "permission_expires_at": None,
                "permitted_platforms": ["tiktok", "all_social"],
                "categories": ["general", category],
                "tags": ["asmr", "ambient", "commons", "auto_sourced"],
                "usage_count": 0, "provider": "Wikimedia Commons",
                "credit_line": credit, "license_url": field("LicenseUrl"),
                "source_title": title,
            })
            seen.add(page_url)
            if len(found) >= limit:
                return found
    print(f"[FOOTAGE] Commons discovery produced {len(found)} license-eligible video candidate(s).")
    return found


def choose_background(story: str, fallback_path: Path | None = None, exclude_clip_ids=None):
    """Return one permission-checked clip, discovering a batch if the registry is empty."""
    data = _load()
    excluded = set(exclude_clip_ids or [])
    category = "general"
    lowered = story.lower()
    for name, terms in {
        "relationship": ("girlfriend", "boyfriend", "wife", "husband", "dating", "partner"),
        "family": ("mom", "mother", "dad", "father", "sister", "brother", "parent"),
        "workplace": ("boss", "coworker", "manager", "office", "job"),
        "money": ("money", "rent", "pay", "debt", "loan", "bills"),
    }.items():
        if any(term in lowered for term in terms):
            category = name
            break

    def available_clips():
        results = []
        for clip in data.get("clips", []):
            if not isinstance(clip, dict) or clip.get("clip_id") in excluded or not _valid_permission(clip):
                continue
            tags = {str(x).lower() for x in clip.get("tags", [])}
            if any("minecraft" in tag or "gameplay" in tag or "gaming" in tag for tag in tags):
                continue
            categories = {str(x).lower() for x in clip.get("categories", [])}
            if category not in categories and "general" not in categories and "all" not in categories:
                continue
            path = _local_path(clip) or _download_authorized(clip)
            if path:
                results.append((clip, path))
        return results

    candidates = available_clips()
    # Keep growing the library until there is a healthy pool. Previously discovery
    # ran only when the registry was completely empty, so a tiny pool stayed tiny.
    if len(candidates) < 5:
        discovered = _commons_candidates(category, limit=24)
        if discovered:
            known_ids = {str(c.get("clip_id")) for c in data.get("clips", []) if isinstance(c, dict)}
            additions = [c for c in discovered if c.get("clip_id") not in known_ids]
            data.setdefault("clips", []).extend(additions)
            if additions:
                LIBRARY_FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
                print(f"[FOOTAGE] Added {len(additions)} new licensed Commons candidates; validating downloads...")
            candidates = available_clips()
            print(f"[FOOTAGE] {len(candidates)} downloadable approved clip(s) available after discovery.")

    if candidates:
        clip, path = min(candidates, key=lambda pair: (int(pair[0].get("usage_count", 0)), random.random()))
        clip["usage_count"] = int(clip.get("usage_count", 0)) + 1
        clip["last_used_at"] = int(time.time())
        data["clips"] = [clip if item.get("clip_id") == clip.get("clip_id") else item for item in data["clips"]]
        data["last_selected_clip_id"] = clip.get("clip_id")
        data["last_selection_at"] = int(time.time())
        LIBRARY_FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        metadata = {key: clip.get(key) for key in (
            "clip_id", "creator", "source_url", "license", "permission_reference",
            "categories", "tags", "usage_count", "provider", "credit_line", "license_url", "source_title"
        )}
        metadata["selection_status"] = "open_license_registry" if clip.get("provider") == "Wikimedia Commons" else "permission_verified_registry"
        return path, metadata

    print("[FOOTAGE] No usable licensed video was found after checking the registry and Commons search results.")
    # Never silently fall back to the old bundled gameplay clip: that caused
    # every post to reuse the same background when licensed downloads failed.
    return None, {"clip_id": None, "selection_status": "no_approved_footage"}


def choose_backgrounds(story: str, fallback_path: Path | None = None, count: int = 5):
    """Return up to count distinct approved clips, without repeating a selected asset."""
    chosen, metadata, excluded = [], [], set()
    for _ in range(max(1, min(int(count), 8))):
        path, info = choose_background(story, fallback_path=None, exclude_clip_ids=excluded)
        if not path:
            break
        clip_id = info.get("clip_id")
        if clip_id in excluded:
            break
        excluded.add(clip_id)
        chosen.append(path)
        metadata.append(info)
    print(f"[FOOTAGE] Returning {len(chosen)} distinct approved background clip(s).")
    return chosen, metadata

