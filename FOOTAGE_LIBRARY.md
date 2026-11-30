# Verdict Vault background footage

Minecraft and gameplay footage sourcing is disabled. Verdict Vault automatically searches for ambient, satisfying, and ASMR-style visual backgrounds instead.

## Automatic source: Wikimedia Commons

The footage engine searches Wikimedia Commons through its public MediaWiki API. No Pexels key, account, or paid subscription is required. Search results are not automatically trusted: the engine checks each individual file's machine-readable license and accepts only public-domain/CC0, CC BY, or CC BY-SA licenses that permit commercial reuse and adaptations. It rejects non-commercial (NC), no-derivatives (ND), and unknown licenses.

Every accepted clip is recorded in `footage_library.json` with the source page, creator, license, license URL, and a credit line. The media is downloaded into `.footage_cache/`, which is excluded from Git. The workflow commits the metadata registry, not large video files. GitHub-hosted runners are temporary, so the engine may download a selected clip again on a later run.

The search focuses on rain, ocean waves, flowing water, fireplaces, forests, clouds, and satisfying textures. Results are not guaranteed to be traditional ASMR recordings; they are visual background footage suitable for calm/ambient or satisfying-video presentation. Original clip audio is not used by the current renderer; the existing narration remains the audio track.

## Existing creator-permission records

The registry can still contain creator-provided clips if written permission explicitly allows edited TikTok use. A public video is not automatically reusable. Do not add Minecraft/gameplay tags: those clips are intentionally rejected by the selector.

## Fallback behavior

If the Commons API is unavailable, no acceptable license is found, or a download fails, the selector uses an already approved registry clip or the existing bundled legacy background. The legacy file's provenance is not certified by this system. It is retained only as a continuity fallback.
