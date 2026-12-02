"""Print word-level timings for transcripts (turbo if present) in a compact form for picking cuts."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8")
pat = sys.argv[1] if len(sys.argv) > 1 else "*"
sub = sys.argv[2] if len(sys.argv) > 2 else "turbo"
for p in sorted((ROOT / "transcripts" / sub).glob(f"{pat}.json")):
    print(f"##### {p.stem}")
    data = json.loads(p.read_text(encoding="utf-8"))
    for s in data["segments"]:
        line = " ".join(f"{w['word'].strip()}@{w['start']:.2f}-{w['end']:.2f}" for w in s.get("words", []))
        print(line)
