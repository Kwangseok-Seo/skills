"""경고형 hook 의 전달률 — hook 이 주입한 경고가 다음 사용자 대상 응답에 나타났나. 읽기 전용, 조사형(늘 exit 0).

    python -X utf8 relay.py --marker "<주입 본문의 고유 문자열>" --reply-regex "<응답에서 전달 흔적>" [--claude-home DIR] [--timeline]

판정 (만들면서 두 번 고친 기준):
  - 주입 = attachment.type == 'hook_success' 인 레코드만. api-request-blob 은 같은 주입의 사본, user 레코드는 인용이다
    (첫 버전은 둘 다 세서 같은 주입을 두세 번 셌다)
  - 응답 = 그 뒤 첫 main-thread end_turn assistant 중 **글이 있는** 것 (글 없는 end_turn 이 흔하다)
  - 전달 = 응답이 --reply-regex 에 맞음. 정규식은 좁게 — 'README' 처럼 흔한 단어는 무관한 응답을 센다
    (첫 버전의 한 경고에서 '전달' 3건이 전부 그런 오탐이었다)
전달률은 키워드 대리값이다. 표본이 작으면 방향만 말한다.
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
ap.add_argument("--timeline", action="store_true", help="주입 시각 · cwd · 세션도 출력")
ap.add_argument("--hook", default="", help="hookName 접두 (예: SessionStart). 다른 hook 출력에 marker 가 섞이면 "
                "그것도 주입으로 센다 — 첫 실행에서 명령 재작성 hook 의 PreToolUse:Bash 출력이 그렇게 섞였다")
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
        verdict = "응답 없음" if reply is None else ("전달" if rx.search(reply) else "미전달")
        cwd = (r.get("cwd") or "?").replace("\\", "/").rstrip("/").split("/")[-1]
        rows.append(((r.get("timestamp") or "")[:16], cwd, f.stem[:8], att.get("hookName"), verdict, (reply or "")[:80].replace("\n", " ")))

c = Counter(r[4] for r in rows)
judged = c["전달"] + c["미전달"]
print(f"marker={a.marker!r}  주입 {len(rows)}  " + " · ".join(f"{k} {v}" for k, v in c.most_common())
      + (f"  → 전달률 {c['전달']}/{judged} ({100 * c['전달'] // judged}%)" if judged else ""))
if a.timeline:
    for r in sorted(rows):
        print("  " + "  ".join(str(x) for x in r))
sys.exit(0)
