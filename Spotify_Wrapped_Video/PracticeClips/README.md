# Video editing workspace

Raw clips sit in this folder. Working folders:

| Folder | Purpose |
|---|---|
| `downloads/` | Videos pulled with yt-dlp |
| `transcripts/` | Whisper output (.srt, .vtt, .txt, .json) |
| `work/` | Intermediate files (proxies, trimmed clips, extracted audio) |
| `exports/` | Finished renders |
| `motion/` | HyperFrames project for motion graphics (titles, lower thirds, overlays) |

Media and tool output are git-ignored (see `.gitignore`), so nothing large gets pushed to the GitHub Pages site.

## Tools installed

- **ffmpeg / ffprobe** 9.1: cutting, converting, concatenating, burning captions
- **yt-dlp**: downloading videos
- **Whisper** (`whisper-ctranslate2`, the faster-whisper CLI): transcription on CPU
- **HyperFrames** 0.10.10 (via `npx`), plus Node.js 24 LTS: HTML-to-video motion graphics
- **uv** + Python 3.12: installs and updates the Python tools above
- **Git**

## Common commands

```powershell
# Transcribe (models download on first use; "small" ~ 480 MB, good speed/accuracy on this laptop)
.\transcribe.ps1 "Natalie Hill_IMG_0184.MOV"

# Download a video as mp4 (Node is used as the JS runtime for YouTube)
yt-dlp --js-runtimes node -f "bv*+ba/b" --merge-output-format mp4 -o "downloads/%(title)s.%(ext)s" <URL>

# Inspect a clip
ffprobe -hide_banner "Sophie_Farrell_IMG_4625.mov"

# Trim without re-encoding (from 0:05 for 10 s)
ffmpeg -ss 5 -i in.mov -t 10 -c copy work/trim.mov

# Normalize iPhone .MOV (HEVC/variable frame rate) to edit-friendly 1080p30 H.264
ffmpeg -i in.MOV -vf "scale=-2:1920,fps=30" -c:v libx264 -crf 18 -preset medium -c:a aac -b:a 192k work/in_1080.mp4

# Burn subtitles from Whisper
ffmpeg -i work/in_1080.mp4 -vf "subtitles=transcripts/in.srt" -c:a copy exports/in_captioned.mp4

# Motion graphics
cd motion
npm run dev      # live preview in browser
npm run check    # lint the composition
npm run render   # render to MP4
```

## Spotify Wrapped explainer

Final video: `exports/Spotify_Wrapped_Explainer.mp4` (1080×1920, 30 fps).

- `edit/edl.json` is the edit: every cut (source file, in/out seconds, zoom/reframe), name tags, stat cards, chapter cards, hook and outro text, and spelling fixes for captions.
- `transcripts/turbo/` holds the word-level Whisper transcripts (large-v3-turbo) the captions are built from.
- `tools/build.py` cuts and normalizes the clips into `motion/assets/base.mp4` and writes the HyperFrames captions and graphics.

To change something, edit `edl.json`, then:

```powershell
uv run --python 3.12 tools/build.py      # add --skip-video if only text/graphics changed
cd motion
npx hyperframes@0.10.10 preview          # look at it in the browser
npx hyperframes@0.10.10 render -w 2 -o ..\exports\Spotify_Wrapped_Explainer.mp4
```

## Updating

```powershell
uv tool upgrade --all   # yt-dlp + whisper
winget upgrade Gyan.FFmpeg
```
