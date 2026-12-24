#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nzpe_redirect_audit.py — 옛 이벤트 URL 301 누락 감사

git 이력에 한 번이라도 배포된 events/<slug> 폴더를 모두 모아, 지금은 사라진 slug 가
vercel.json 의 301 리다이렉트로 살아 있는지(또는 의도적 삭제 목록에 있는지) 확인한다.
slug 가 바뀌거나 행사가 빠질 때 옛 URL 이 404 로 남아 Google Search Console 의
404 · '중복 페이지, Google에서 사용자와 다른 표준을 선택함' 알림이 생기는 것을 막는다.

  python3 scripts/nzpe_redirect_audit.py [repo_root]

종료 코드: 0 누락 없음 / 1 누락 또는 잘못된 리다이렉트 있음
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

# 의도적으로 삭제한 이벤트(기관 요청으로 내린 비공개 이사회 일정 등) — 301 대신 404 유지
ALLOW_REMOVED = {
    "internetnz-board-meeting-2027-03-05",
    "internetnz-board-meeting-2027-06-11",
    "internetnz-board-meeting-2027-09-03",
    "internetnz-board-meeting-2027-11-26",
    # 2026-12-16 데이터 정리 때 현재 행사 목록에서 제외된 행사(후속 이벤트 없음)
    "axis-awards-show-2027-2027-04-07",
    "bccm-new-zealand-agricultural-study-tour-2027-2027-03-15",
    "deadline-grow-your-business-and-leadership-skills-central-otago-newcom-2027-02-01",
    "recon-retail-conference-2027-2027-10-27",
    "trucking-industry-show-2027-03-05",
    "waikato-business-awards-gala-dinner-2027-11-12",
}


def git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True).stdout


LAUNCH_SINCE = "2026-12-15T00:00:00Z"  # 커스텀 도메인 공개 이후 커밋만 감사


def historical_slugs(repo: str) -> set:
    commits = git(repo, "rev-list", "--first-parent", f"--since={LAUNCH_SINCE}", "HEAD").split()
    seen: set = set()
    for c in commits:
        out = git(repo, "ls-tree", "-d", "--name-only", c, "events/")
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("events/") and line.count("/") == 1:
                seen.add(line.split("/", 1)[1])
    return seen


def main() -> int:
    repo = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
    root = pathlib.Path(repo)
    events_dir = root / "events"
    if not events_dir.is_dir():
        print("events/ 폴더가 없음:", repo)
        return 2
    current = {p.name for p in events_dir.iterdir() if p.is_dir()}
    cfg = json.loads((root / "vercel.json").read_text(encoding="utf-8"))
    redirects = cfg.get("redirects") or []

    # 리다이렉트 source → destination 검증
    bad_targets = []
    redirected_old: set = set()
    for r in redirects:
        src = str(r.get("source") or "")
        dst = str(r.get("destination") or "")
        parts = src.strip("/").split("/")
        if len(parts) == 2 and parts[0] == "events":
            redirected_old.add(parts[1])
        if dst.startswith("/"):
            clean = dst.split("#", 1)[0].split("?", 1)[0]
            tgt = root / clean.lstrip("/")
            if clean.endswith("/"):
                tgt = tgt / "index.html"
            if not tgt.is_file():
                bad_targets.append(f"{src} -> {dst}")

    gone = historical_slugs(repo) - current
    missing = sorted(s for s in gone if s not in redirected_old and s not in ALLOW_REMOVED)
    shadow = []
    for r in redirects:
        src = str(r.get("source") or "")
        s = src.strip("/")
        if s and (root / s).exists():
            shadow.append(src)

    print(f"[nzpe_redirect_audit] 이벤트 {len(current)} · 과거 slug {len(gone)} · "
          f"리다이렉트 {len(redirects)} · 의도적 삭제 {len(ALLOW_REMOVED)}")
    if missing:
        print(f"  [E] 301 리다이렉트도 의도적 삭제 목록도 없는 옛 slug {len(missing)}건:")
        for s in missing:
            print(f"      /events/{s}/")
    if bad_targets:
        print(f"  [E] 목적지가 없는 리다이렉트 {len(bad_targets)}건:")
        for b in bad_targets:
            print("      " + b)
    if shadow:
        print(f"  [W] 현재 존재하는 페이지와 겹치는 리다이렉트 {len(shadow)}건:")
        for s in shadow:
            print("      " + s)
    ok = not missing and not bad_targets and not shadow
    print("  => " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
