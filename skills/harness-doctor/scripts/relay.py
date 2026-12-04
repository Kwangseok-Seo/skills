"""Relay rate of a warning hook — did the warning a hook injected show up in the next user-facing reply. Read-only, survey-type (always exit 0).

    python -X utf8 relay.py --marker "<unique string in the injected text>" --reply-regex "<trace of relay in the reply>" [--claude-home DIR] [--timeline]

Verdict (rules fixed twice while building this):
  - injection = records with attachment.type == 'hook_success' only. api-request-blob is a copy of the same injection, a user record is a quote
    (the first version counted both, so one injection counted two or three times)
  - reply = the first main-thread end_turn assistant message after it **that has text** (end_turn with no text is common)
  - relayed = the reply matches --reply-regex. Keep the regex narrow — a common word like 'README' counts unrelated replies
    (all 3 'relayed' of one warning in the first version were such false hits)
The relay rate is a keyword proxy. With a small sample, report the direction only.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--marker", required=True)
ap.add_argument("--reply-regex", required=True)
ap.add_argument("--claude-home", default=str(Path.home() / ".claude"))
ap.add_argument("--timeline", action="store_true", help="also print injection time · cwd · session")
ap.add_argument("--hook", default="", help="hookName prefix (e.g. SessionStart). Without it, a marker that appears in another hook's "
                "output counts as an injection too — on the first run a command-rewriting hook's PreToolUse:Bash output did")
a = ap.parse_args()
rx = re.compile(a.reply_regex, re.I)

rows = []
for f in (Path(a.claude_home) / "projects").glob("*/*.jsonl"):
    if a.marker not in f.read_text(encoding="utf-8", errors="replace"):
        continue
    recs = []
    with f.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                recs.append(json.loads(line))
            except Exception:
                pass
    for i, r in enumerate(recs):
        att = r.get("attachment") if isinstance(r.get("attachment"), dict) else {}
        if att.get("type") != "hook_success" or r.get("isSidechain"):
            continue
        if a.marker not in json.dumps(att, ensure_ascii=False):
            continue
        if a.hook and not (att.get("hookName") or "").startswith(a.hook):
            continue
        reply = None
        for r2 in recs[i + 1:]:
            m = r2.get("message") or {}
            if r2.get("type") == "assistant" and not r2.get("isSidechain") and m.get("stop_reason") == "end_turn":
                t = " ".join(b.get("text", "") for b in m.get("content") or [] if isinstance(b, dict) and b.get("type") == "text")
                if t.strip():
                    reply = t
                    break
        verdict = "no reply" if reply is None else ("relayed" if rx.search(reply) else "not relayed")
        cwd = (r.get("cwd") or "?").replace("\\", "/").rstrip("/").split("/")[-1]
        rows.append(((r.get("timestamp") or "")[:16], cwd, f.stem[:8], att.get("hookName"), verdict, (reply or "")[:80].replace("\n", " ")))

c = Counter(r[4] for r in rows)
judged = c["relayed"] + c["not relayed"]
print(f"marker={a.marker!r}  injections {len(rows)}  " + " · ".join(f"{k} {v}" for k, v in c.most_common())
      + (f"  → relay rate {c['relayed']}/{judged} ({100 * c['relayed'] // judged}%)" if judged else ""))
if a.timeline:
    for r in sorted(rows):
        print("  " + "  ".join(str(x) for x in r))
sys.exit(0)
