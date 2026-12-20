#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nzpe_classify_industry.py — 산업(industry) 분류 백테스트·정규화 도구
=====================================================================

nzpe_taxonomy.py 의 일반 규칙으로 모든 행사 산업을 다시 검사한다.
- 백테스트(기본): 현재 데이터에서 오분류로 보이는 행사와 비정규 라벨을 보고만 한다.
- --apply: index.html(EVENTS) 또는 events JSON 배열 파일의 industry 값을 고친다.

사용법
------
  python3 scripts/nzpe_classify_industry.py nz-pro-events-repo/index.html
  python3 scripts/nzpe_classify_industry.py nz-pro-events-repo/index.html --apply
  python3 scripts/nzpe_classify_industry.py /path/events.json --report /tmp/cat-report.json
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from typing import Any, Dict, List, Tuple

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from nzpe_taxonomy import (  # noqa: E402
    TAXONOMY_VERSION,
    INDUSTRY_LABELS,
    alias_problems,
    classify_events,
    normalize_industry,
)

EVENTS_RE = re.compile(r"(var EVENTS = )(\[.*?\])(;\nvar INDUSTRIES)", re.S)


def load_events(path: pathlib.Path) -> Tuple[List[Dict[str, Any]], str]:
    """index.html 이면 ('html', 원문) 을, JSON 배열 파일이면 ('json', '') 을 함께 돌려준다."""
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in (".html", ".htm") or text.lstrip().startswith("<!doctype") or "var EVENTS" in text:
        m = EVENTS_RE.search(text)
        if not m:
            raise SystemExit(f"EVENTS 배열을 찾지 못했습니다: {path}")
        return json.loads(m.group(2)), "html"
    return json.loads(text), "json"


def save_events(path: pathlib.Path, events: List[Dict[str, Any]], kind: str) -> None:
    payload = json.dumps(events, ensure_ascii=False, separators=(",", ":"))
    if kind == "html":
        text = path.read_text(encoding="utf-8")
        new_text, n = EVENTS_RE.subn(lambda m: m.group(1) + payload + m.group(3), text, count=1)
        if n != 1:
            raise SystemExit("EVENTS 배열 치환 실패")
        path.write_text(new_text, encoding="utf-8")
    else:
        path.write_text(payload + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="NZ Pro Events industry classification backtest")
    ap.add_argument("path", help="index.html 또는 행사 JSON 배열 파일")
    ap.add_argument("--apply", action="store_true", help="발견된 분류 오류·비정규 라벨을 파일에 반영")
    ap.add_argument("--report", help="결과 JSON을 저장할 경로")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    path = pathlib.Path(args.path)
    events, kind = load_events(path)
    suggestions = classify_events(events)
    aliases = alias_problems(events)

    print(f"[nzpe_classify_industry taxonomy {TAXONOMY_VERSION}] {path}")
    print(f"  events {len(events)} · industry {len({e.get('industry') for e in events})} · "
          f"mismatch {len(suggestions)} · non-canonical {len(aliases)}")
    if not args.quiet:
        for s in suggestions:
            print(f"  [{s['code']}] {s['from']} -> {s['to']} | {s['date']} | {s['org']} | {s['title']}")
            print(f"      {s['reason']}")
        for a in aliases:
            print(f"  [IND-ALIAS] {a['value']!r} -> {a['suggested']!r} | {a['org']} | {a['title']}")

    report = {
        "taxonomy_version": TAXONOMY_VERSION,
        "path": str(path),
        "total": len(events),
        "labels": {k: sum(1 for e in events if e.get("industry") == k) for k in INDUSTRY_LABELS},
        "suggestions": suggestions,
        "aliases": aliases,
    }
    if args.report:
        pathlib.Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.apply and (suggestions or aliases):
        for s in suggestions:
            events[s["index"]]["industry"] = s["to"]
        # 별칭으로 표기된 값도 정규 슬러그로 바꾼다(별칭이 아닌 미지의 값은 건드리지 않는다).
        for a in aliases:
            if a["suggested"]:
                events[a["index"]]["industry"] = a["suggested"]
        save_events(path, events, kind)
        print(f"  applied: mismatch {len(suggestions)} · alias {sum(1 for a in aliases if a['suggested'])}")
        # 반영 뒤 다시 검사해 남은 문제가 없을 때만 0으로 끝난다.
        return 1 if (classify_events(events) or any(a["suggested"] for a in alias_problems(events))) else 0
    elif args.apply:
        print("  applied: nothing to change")
        return 0

    # --apply 없이 실행했을 때 남은 오류가 있으면 종료 코드 1 (CI·일일 점검용)
    return 1 if (suggestions or any(a["suggested"] for a in aliases)) else 0


if __name__ == "__main__":
    raise SystemExit(main())
