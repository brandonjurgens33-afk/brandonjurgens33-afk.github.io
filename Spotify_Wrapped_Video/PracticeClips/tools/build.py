"""Build the Spotify Wrapped vertical explainer.

Reads edit/edl.json + transcripts/*.json, then:
  1. cuts and normalizes every segment with ffmpeg (1080x1920, 30 fps, SDR, loudness-matched)
  2. concatenates them into motion/assets/base.mp4
  3. writes the HyperFrames compositions (captions + graphics) from word timestamps

Usage:  uv run --python 3.12 tools/build.py [--skip-video]
"""
import hashlib
import html
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "work" / "segments"
MOTION = ROOT / "motion"
FPS = 30
W, H = 1080, 1920
TARGET_LUFS = -16.0


def run(cmd, capture=False):
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print(r.stderr[-3000:])
        raise SystemExit(f"command failed: {cmd[:6]}")
    return r.stderr if capture else None


def probe(src):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(src)],
        capture_output=True, text=True, encoding="utf-8").stdout
    j = json.loads(out)
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    has_audio = any(s["codec_type"] == "audio" for s in j["streams"])
    return {"hdr": v.get("color_transfer") in ("arib-std-b67", "smpte2084"),
            "audio": has_audio, "duration": float(j["format"]["duration"])}


_loud_cache = {}


def loudness(src):
    if src in _loud_cache:
        return _loud_cache[src]
    cache = ROOT / "work" / "loudness.json"
    data = json.loads(cache.read_text()) if cache.exists() else {}
    if src.name not in data:
        err = run(["ffmpeg", "-hide_banner", "-i", str(src), "-vn", "-af",
                   "highpass=f=80,loudnorm=print_format=json", "-f", "null", "-"], capture=True)
        m = re.search(r'"input_i"\s*:\s*"([-\d.inf]+)"', err)
        data[src.name] = float(m.group(1)) if m and "inf" not in m.group(1) else -23.0
        cache.write_text(json.dumps(data, indent=1))
    _loud_cache[src] = data[src.name]
    return data[src.name]


def seg_frames(seg):
    return round((seg["out"] - seg["in"] + seg.get("hold", 0)) * FPS)


def cut_segment(i, seg):
    src = ROOT / seg["file"]
    info = probe(src)
    n_frames = seg_frames(seg)
    dur = n_frames / FPS
    hold = seg.get("hold", 0)
    zoom = seg.get("zoom", 1.0)
    fy = seg.get("focus_y", 0.4)  # where to keep when zooming (0 top .. 1 bottom)
    fx = seg.get("focus_x", 0.5)
    key = json.dumps([seg["file"], seg["in"], n_frames, zoom, fy, fx, hold, 3]).encode()
    out = WORK / f"seg_{i:02d}_{hashlib.md5(key).hexdigest()[:8]}.mkv"
    if out.exists():
        return out, dur
    vf = []
    if info["hdr"]:
        vf.append("zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,"
                  "tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv")
    zw, zh = round(W * zoom / 2) * 2, round(H * zoom / 2) * 2
    vf += [f"scale={zw}:{zh}:force_original_aspect_ratio=increase:flags=lanczos",
           f"crop={W}:{H}:(iw-{W})*{fx}:(ih-{H})*{fy}",
           f"fps={FPS}", "setsar=1", "format=yuv420p"]
    if hold:
        vf.append(f"tpad=stop_mode=clone:stop_duration={hold}")
    gain = TARGET_LUFS - loudness(src)
    af = (f"highpass=f=80,volume={gain:.2f}dB,alimiter=limit=0.9:level=false,"
          f"afade=t=in:d=0.02,apad,atrim=0:{dur:.4f},afade=t=out:st={dur - 0.03:.4f}:d=0.03,"
          f"aresample=48000")
    cmd = ["ffmpeg", "-hide_banner", "-v", "error", "-y", "-ss", f"{seg['in']:.3f}", "-i", str(src)]
    if not info["audio"]:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    cmd += ["-map", "0:v:0", "-map", "0:a:0" if info["audio"] else "1:a:0",
            "-vf", ",".join(vf), "-af", af, "-frames:v", str(n_frames),
            "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-g", str(FPS),
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
            "-c:a", "pcm_s16le", "-ac", "2", str(out)]
    print(f"  cutting {i:02d} {seg['file']} {seg['in']:.2f}-{seg['out']:.2f} (hdr={info['hdr']})")
    run(cmd)
    return out, dur


def build_video(edl):
    WORK.mkdir(parents=True, exist_ok=True)
    parts = [cut_segment(i, s) for i, s in enumerate(edl["segments"])]
    lst = WORK / "concat.txt"
    lst.write_text("".join(f"file '{p.as_posix()}'\n" for p, _ in parts), encoding="utf-8")
    (MOTION / "assets").mkdir(parents=True, exist_ok=True)
    run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
         "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
         str(MOTION / "assets" / "base.mp4")])


# ---------------------------------------------------------------- captions

def load_words(seg):
    stem = Path(seg["file"]).stem
    p = ROOT / "transcripts" / "turbo" / f"{stem}.json"
    if not p.exists():
        p = ROOT / "transcripts" / f"{stem}.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    words = []
    for s in data["segments"]:
        for w in s.get("words", []):
            words.append({"text": w["word"].strip(), "start": w["start"], "end": w["end"]})
    return words


def norm(t):
    return re.sub(r"[^\w%$#'.]", "", t.lower())


def segment_words(seg, t0):
    fixes = {k.lower(): v for k, v in seg.get("fix", {}).items()}
    out = []
    for w in load_words(seg):
        mid = (w["start"] + w["end"]) / 2
        if mid < seg["in"] or mid > seg["out"]:
            continue
        text = w["text"]
        key = re.sub(r"[^\w']", "", text.lower())
        if key in fixes:
            text = re.sub(re.escape(re.sub(r"[^\w']", "", text)), fixes[key], text, count=1) if fixes[key] else ""
        if not text:
            continue
        s = t0 + max(w["start"], seg["in"]) - seg["in"]
        e = t0 + min(w["end"], seg["out"] - 0.02) - seg["in"]
        # whisper splits numbers: "0" ".7", "35" ",000", "10" "%" -> glue them back together
        if out and re.match(r"^[.,%]", text) and re.search(r"\d$", out[-1]["text"]):
            out[-1]["text"] += text
            out[-1]["end"] = round(max(e, out[-1]["end"]), 3)
            continue
        out.append({"text": text, "start": round(s, 3), "end": round(max(e, s + 0.08), 3)})
    return out


def group_words(words, seg_start, seg_end, max_words=4):
    groups, cur = [], []
    for i, w in enumerate(words):
        if cur:
            gap = w["start"] - cur[-1]["end"]
            sentence_end = re.search(r"[.?!]$", cur[-1]["text"])
            if len(cur) >= max_words or gap > 0.3 or sentence_end or (len(cur) >= 2 and cur[-1]["text"].endswith(",")):
                groups.append(cur)
                cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    res = []
    for gi, g in enumerate(groups):
        start = max(g[0]["start"] - 0.05, seg_start + 0.02)
        nxt = groups[gi + 1][0]["start"] - 0.05 if gi + 1 < len(groups) else seg_end - 0.02
        end = min(max(g[-1]["end"] + 0.25, start + 0.5), nxt, seg_end)
        res.append({"start": round(start, 3), "end": round(end, 3), "words": g})
    return res


def esc(s):
    return html.escape(s, quote=True)


EMPH = re.compile(r"(\d|%|\btop\b|minutes|#1|number one|wrapped)", re.I)


def captions_html(groups, total):
    divs, js = [], []
    for gi, g in enumerate(groups):
        spans = []
        for wi, w in enumerate(g["words"]):
            t = w["text"].upper().rstrip(",.")
            cls = "w hot" if EMPH.search(w["text"]) else "w"
            spans.append(f'<span id="cw{gi}_{wi}" class="{cls}">{esc(t)}</span>')
        style = f' style="top:{g["y"]}px"' if g.get("y") else ""
        divs.append(f'    <div id="cg{gi}" class="cg"{style}>{" ".join(spans)}</div>')
        js.append(f"  grp({gi},{g['start']},{g['end']},{json.dumps([[w['start'], w['end'], 1 if EMPH.search(w['text']) else 0] for w in g['words']])});")
    return f"""<template>
  <style>
    #root {{ position: absolute; inset: 0; pointer-events: none; }}
    .cg {{ position: absolute; left: 0; width: 1080px; top: 1100px; padding: 0 150px;
      text-align: center; opacity: 0; visibility: hidden; overflow: visible;
      font-family: "Montserrat", sans-serif; font-weight: 900; font-size: 66px; line-height: 1.08;
      letter-spacing: -0.01em; color: #fff;
      text-shadow: 0 0 2px #000, 0 4px 0 #000, 0 0 18px rgba(0,0,0,.65); }}
    .w {{ display: inline-block; margin: 0 9px; transform-origin: 50% 70%; }}
    .w.hot {{ color: #1ed760; }}
  </style>
  <div id="root" data-composition-id="captions" data-width="1080" data-height="1920">
{chr(10).join(divs)}
  </div>
  <script>
  const tl = gsap.timeline({{ paused: true }});
  function grp(i, s, e, ws) {{
    const g = "#cg" + i;
    tl.set(g, {{ visibility: "visible" }}, s);
    tl.fromTo(g, {{ opacity: 0, y: 14, scale: 0.94 }}, {{ opacity: 1, y: 0, scale: 1, duration: 0.12, ease: "power2.out" }}, s);
    ws.forEach((t, j) => {{
      const el = "#cw" + i + "_" + j;
      const base = t[2] ? "#1ed760" : "#ffffff";
      tl.fromTo(el, {{ scale: 1, color: base }}, {{ scale: 1.12, color: t[2] ? "#1ed760" : "#ffe14d", duration: 0.08, ease: "power2.out" }}, Math.max(s, t[0]));
      tl.to(el, {{ scale: 1, color: base, duration: 0.12, ease: "power2.in" }}, Math.max(s + 0.08, t[1]));
    }});
    tl.to(g, {{ opacity: 0, duration: 0.08, ease: "power2.in" }}, e - 0.08);
    tl.set(g, {{ opacity: 0, visibility: "hidden" }}, e);
  }}
{chr(10).join(js)}
  tl.set({{}}, {{}}, {total});
  window.__timelines["captions"] = tl;
  </script>
</template>
"""


# ---------------------------------------------------------------- graphics

def graphics_html(edl, seg_times, total):
    g = edl["graphics"]
    parts, js = [], []

    # hook headline (frame 0 onward)
    hook = g["hook"]
    parts.append(f"""    <div id="hook" class="hook">
      <div id="hook-kicker" class="kicker"><span class="dot"></span>{esc(hook['kicker'])}</div>
      <div id="hook-l1" class="hook-line"><span>{esc(hook['line1'])}</span></div>
      <div id="hook-l2" class="hook-line green"><span>{esc(hook['line2'])}</span></div>
    </div>""")
    he = hook["end"]
    # on screen from frame 0 (it is the thumbnail), with a settle-in pop
    js.append(f"""  tl.fromTo("#hook-kicker", {{opacity:1, y:-12}}, {{opacity:1, y:0, duration:0.3, ease:"power3.out"}}, 0);
  tl.fromTo("#hook-l1", {{opacity:1, scale:1.1}}, {{opacity:1, scale:1, duration:0.35, ease:"back.out(2)"}}, 0);
  tl.fromTo("#hook-l2", {{opacity:1, scale:1.1}}, {{opacity:1, scale:1, duration:0.35, ease:"back.out(2)"}}, 0.08);
  tl.to("#hook", {{opacity:0, y:-30, duration:0.25, ease:"power2.in"}}, {he - 0.25});
  tl.set("#hook", {{visibility:"hidden"}}, {he});""")

    def at(spec):
        si = spec["seg"]
        return round(seg_times[si][0] + spec.get("offset", 0), 3)

    outro_start = at(g["outro"])
    chapters = [(at(ch), ch.get("dur", 2.4), ch) for ch in g.get("chapters", [])]

    # persistent top tag after hook; steps aside while a chapter card holds that spot
    parts.append(f"""    <div id="tag" class="tag"><span class="dot"></span>{esc(g['tag'])}</div>""")
    js.append(f"""  tl.fromTo("#tag", {{opacity:0, x:-40}}, {{opacity:1, x:0, duration:0.35, ease:"power3.out"}}, {he});""")
    for t, d, _ in chapters:
        js.append(f"""  tl.to("#tag", {{opacity:0, duration:0.15}}, {t - 0.15:.3f});
  tl.to("#tag", {{opacity:1, duration:0.25}}, {t + d:.3f});""")
    js.append(f"""  tl.to("#tag", {{opacity:0, duration:0.2}}, {outro_start - 0.2:.3f});""")

    # progress bar
    parts.append('    <div id="prog" class="prog"></div>')
    js.append(f'  tl.fromTo("#prog", {{scaleX:0}}, {{scaleX:1, duration:{total}, ease:"none"}}, 0);')

    # chapter cards
    for ci, (t, d, ch) in enumerate(chapters):
        sub = f'<div class="ch-sub">{esc(ch["sub"])}</div>' if ch.get("sub") else ""
        parts.append(f"""    <div id="ch{ci}" class="chapter"><div class="ch-num">{esc(ch['num'])}</div><div class="ch-title">{esc(ch['title'])}</div>{sub}</div>""")
        js.append(f"""  tl.set("#ch{ci}", {{visibility:"visible"}}, {t});
  tl.fromTo("#ch{ci} .ch-num", {{opacity:0, x:-60}}, {{opacity:1, x:0, duration:0.25, ease:"power3.out"}}, {t});
  tl.fromTo("#ch{ci} .ch-title", {{opacity:0, x:-60}}, {{opacity:1, x:0, duration:0.3, ease:"power3.out"}}, {t + 0.06:.3f});
  tl.fromTo("#ch{ci} .ch-sub", {{opacity:0, y:12}}, {{opacity:1, y:0, duration:0.3, ease:"power3.out"}}, {t + 0.3:.3f});
  tl.to("#ch{ci}", {{opacity:0, x:40, duration:0.25, ease:"power2.in"}}, {t + d - 0.25:.3f});
  tl.set("#ch{ci}", {{visibility:"hidden"}}, {t + d:.3f});""")

    # lower thirds + stat cards, keyed to segment indices
    for si, seg in enumerate(edl["segments"]):
        t0, t1 = seg_times[si]
        if seg.get("name"):
            nid = f"lt{si}"
            sub = f'<div class="lt-sub">{esc(seg["sub"])}</div>' if seg.get("sub") else ""
            parts.append(f"""    <div id="{nid}" class="lt" style="top:{seg.get('name_y', 900)}px"><div class="lt-bar"></div><div class="lt-body"><div class="lt-name">{esc(seg['name'])}</div>{sub}</div></div>""")
            s = t0 + seg.get("name_delay", 0.25)
            e = s + seg.get("name_dur", 3.2)  # may run into the same person's next segment
            js.append(f"""  tl.set("#{nid}", {{visibility:"visible"}}, {s:.3f});
  tl.fromTo("#{nid} .lt-bar", {{scaleY:0}}, {{scaleY:1, duration:0.25, ease:"power3.out"}}, {s:.3f});
  tl.fromTo("#{nid} .lt-body", {{opacity:0, x:-30}}, {{opacity:1, x:0, duration:0.35, ease:"power3.out"}}, {s + 0.08:.3f});
  tl.to("#{nid}", {{opacity:0, duration:0.25, ease:"power2.in"}}, {e - 0.25:.3f});
  tl.set("#{nid}", {{visibility:"hidden"}}, {e:.3f});""")
        for ki, card in enumerate(seg.get("cards", [])):
            cid = f"st{si}_{ki}"
            s = t0 + card["at"] - seg["in"]
            e = s + card.get("dur", 2.6)
            if not card.get("cross"):
                e = min(t1 - 0.05, e)
            label = f'<div class="st-label">{esc(card["label"])}</div>' if card.get("label") else ""
            y = card.get("y", seg.get("stat_y", 700))
            parts.append(f"""    <div id="{cid}" class="stat" style="top:{y}px"><div class="st-inner">{label}<div class="st-big">{esc(card['big'])}</div></div></div>""")
            js.append(f"""  tl.set("#{cid}", {{visibility:"visible"}}, {s:.3f});
  tl.fromTo("#{cid} .st-inner", {{opacity:0, scale:0.6, rotation:-6}}, {{opacity:1, scale:1, rotation:-2, duration:0.35, ease:"back.out(2.2)"}}, {s:.3f});
  tl.to("#{cid} .st-inner", {{opacity:0, scale:0.9, duration:0.2, ease:"power2.in"}}, {e - 0.2:.3f});
  tl.set("#{cid}", {{visibility:"hidden"}}, {e:.3f});""")

    # outro
    o = g["outro"]
    parts.append(f"""    <div id="outro" class="outro">
      <div id="outro-l1" class="outro-l1">{esc(o['line1'])}</div>
      <div id="outro-l2" class="outro-l2">{esc(o['line2'])}</div>
      <div id="outro-l3" class="outro-l3"><span>{esc(o['line3'])}</span></div>
    </div>""")
    os_ = outro_start
    js.append(f"""  tl.set("#outro", {{visibility:"visible"}}, {os_});
  tl.fromTo("#outro", {{opacity:0}}, {{opacity:1, duration:0.3}}, {os_});
  tl.fromTo("#outro-l1", {{opacity:0, y:30}}, {{opacity:1, y:0, duration:0.35, ease:"power3.out"}}, {os_ + 0.1});
  tl.fromTo("#outro-l2", {{opacity:0, y:30, scale:0.9}}, {{opacity:1, y:0, scale:1, duration:0.4, ease:"back.out(2)"}}, {os_ + 0.35});
  tl.fromTo("#outro-l3", {{opacity:0, y:20}}, {{opacity:1, y:0, duration:0.35, ease:"power3.out"}}, {os_ + 0.8});""")

    return f"""<template>
  <style>
    #root {{ position: absolute; inset: 0; pointer-events: none; font-family: "Montserrat", sans-serif; }}
    .dot {{ display:inline-block; width:18px; height:18px; border-radius:50%; background:#1ed760; margin-right:14px; vertical-align:middle; }}
    .hook {{ position:absolute; left:0; width:1080px; top:300px; text-align:center; }}
    .kicker {{ display:inline-block; background:#000; color:#fff; font-weight:800; font-size:34px; letter-spacing:.08em;
      padding:12px 26px; border-radius:40px; margin-bottom:22px; text-transform:uppercase; }}
    .hook-line {{ margin:6px 0; }}
    .hook-line span {{ display:inline-block; background:#fff; color:#000; font-weight:900; font-size:76px; line-height:1.05;
      padding:10px 26px 14px; letter-spacing:-0.02em; text-transform:uppercase; box-shadow: 0 10px 30px rgba(0,0,0,.35); }}
    .hook-line.green span {{ background:#1ed760; color:#000; }}
    .tag {{ position:absolute; left:120px; top:300px; background:rgba(0,0,0,.82); color:#fff; font-weight:800; font-size:30px;
      letter-spacing:.06em; padding:12px 24px; border-radius:36px; text-transform:uppercase; opacity:0; }}
    .prog {{ position:absolute; left:0; top:0; width:1080px; height:10px; background:#1ed760; transform-origin:0 50%; }}
    .chapter {{ position:absolute; left:120px; top:290px; visibility:hidden; }}
    .ch-sub {{ display:inline-block; margin-top:10px; background:rgba(0,0,0,.82); color:#fff; font-weight:700; font-size:34px;
      padding:10px 20px; max-width:780px; line-height:1.2; }}
    .ch-num {{ display:inline-block; background:#1ed760; color:#000; font-weight:900; font-size:34px; padding:8px 18px; }}
    .ch-title {{ background:#fff; color:#000; font-weight:900; font-size:58px; padding:10px 22px 14px; text-transform:uppercase;
      letter-spacing:-0.01em; box-shadow:0 10px 30px rgba(0,0,0,.35); max-width:780px; }}
    .lt {{ position:absolute; left:120px; top:880px; display:flex; align-items:stretch; visibility:hidden; }}
    .lt-bar {{ width:14px; background:#1ed760; transform-origin:50% 100%; }}
    .lt-body {{ background:rgba(0,0,0,.86); padding:16px 28px 18px; }}
    .lt-name {{ color:#fff; font-weight:900; font-size:52px; letter-spacing:-0.01em; text-transform:uppercase; }}
    .lt-sub {{ color:#1ed760; font-weight:700; font-size:32px; margin-top:4px; }}
    .stat {{ position:absolute; left:0; width:1080px; top:700px; text-align:center; visibility:hidden; }}
    .st-inner {{ display:inline-block; background:#1ed760; color:#000; padding:18px 36px 22px; border-radius:22px;
      box-shadow:0 16px 40px rgba(0,0,0,.45); max-width:760px; }}
    .st-label {{ font-weight:800; font-size:32px; text-transform:uppercase; letter-spacing:.05em; }}
    .st-big {{ font-weight:900; font-size:76px; line-height:1; letter-spacing:-0.02em; text-transform:uppercase; }}
    .outro {{ position:absolute; inset:0; background:rgba(10,10,10,.88); visibility:hidden; text-align:center; }}
    .outro-l1 {{ position:absolute; left:0; width:1080px; top:520px; color:#1ed760; font-weight:800; font-size:40px; letter-spacing:.08em; text-transform:uppercase; }}
    .outro-l2 {{ position:absolute; left:120px; width:840px; top:600px; color:#fff; font-weight:900; font-size:88px; line-height:1.02; text-transform:uppercase; letter-spacing:-0.02em; }}
    .outro-l3 {{ position:absolute; left:0; width:1080px; top:840px; text-align:center; }}
    .outro-l3 span {{ display:inline-block; background:#1ed760; color:#000; font-weight:800; font-size:38px; padding:16px 30px; border-radius:40px; }}
  </style>
  <div id="root" data-composition-id="graphics" data-width="1080" data-height="1920">
{chr(10).join(parts)}
  </div>
  <script>
  const tl = gsap.timeline({{ paused: true }});
{chr(10).join(js)}
  tl.set({{}}, {{}}, {total});
  window.__timelines["graphics"] = tl;
  </script>
</template>
"""


def index_html(total):
    return f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=1080, height=1920" />
    <script src="https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"></script>
    <style>
      * {{ margin: 0; padding: 0; box-sizing: border-box; }}
      html, body {{ margin: 0; width: 1080px; height: 1920px; overflow: hidden; background: #000; }}
      #root {{ position: relative; width: 100%; height: 100%; }}
      #base {{ position: absolute; left: 0; top: 0; width: 1080px; height: 1920px; object-fit: cover; }}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{total}" data-width="1080" data-height="1920">
      <video id="base" class="clip" src="assets/base.mp4" data-start="0" data-duration="{total}" data-track-index="0" playsinline data-has-audio="true"></video>
      <div id="graphics" data-composition-id="graphics" data-composition-src="compositions/graphics.html"
        data-start="0" data-duration="{total}" data-track-index="1" data-track-kind="graphics" data-width="1080" data-height="1920"></div>
      <div id="captions" data-composition-id="captions" data-composition-src="compositions/captions.html"
        data-start="0" data-duration="{total}" data-track-index="2" data-track-kind="captions" data-width="1080" data-height="1920"></div>
    </div>
    <script>
      window.__timelines = window.__timelines || {{}};
      const tl = gsap.timeline({{ paused: true }});
      window.__timelines["main"] = tl;
    </script>
  </body>
</html>
"""


def main():
    edl = json.loads((ROOT / "edit" / "edl.json").read_text(encoding="utf-8"))
    if "--skip-video" not in sys.argv:
        build_video(edl)
    t, seg_times, words = 0.0, [], []
    for seg in edl["segments"]:
        d = seg_frames(seg) / FPS
        seg_times.append((round(t, 3), round(t + d, 3)))
        t += d
    total = round(t, 3)
    groups = []
    for seg, (t0, t1) in zip(edl["segments"], seg_times):
        if seg.get("captions", True):
            gs = group_words(segment_words(seg, t0), t0, t1, seg.get("max_words", 4))
            for g in gs:
                g["y"] = seg.get("cap_y")
            groups += gs
    # outro sits on the last segment's tail
    (MOTION / "compositions").mkdir(exist_ok=True)
    (MOTION / "compositions" / "captions.html").write_text(captions_html(groups, total), encoding="utf-8")
    (MOTION / "compositions" / "graphics.html").write_text(graphics_html(edl, seg_times, total), encoding="utf-8")
    (MOTION / "index.html").write_text(index_html(total), encoding="utf-8")
    (ROOT / "work" / "timeline.json").write_text(json.dumps(
        [{"seg": i, "file": s["file"], "t0": a, "t1": b} for i, (s, (a, b)) in enumerate(zip(edl["segments"], seg_times))],
        indent=1), encoding="utf-8")
    print(f"total {total:.2f}s, {len(groups)} caption groups")


if __name__ == "__main__":
    main()
