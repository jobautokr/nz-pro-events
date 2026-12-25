#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nzpe_quality_gate.py — NZ Pro Events 전수 품질 검증 게이트
===========================================================

정적 사이트 빌드(폴더 또는 zip)를 입력받아 7개 범주를 전수 검사하고,
오류(Hard Fail) / 경고(Warning)를 JSON·Markdown으로 출력한다. 종료 코드로 배포 게이트 역할을 한다.

  [1] eligibility  참가 자격/대상 제한 누락 (학생·대학 전용, 회원/초청 전용)
  [2] dates        날짜/연도 모순 (캘린더 연도 이탈, 종료일 역전, 비정상 시간 포맷)
  [3] format       온라인/오프라인 모순 (online 플래그 vs 장소, 도시/베뉴 불일치)
  [4] normalize    정규화·중복·오타 (URL·제목 중복, 마오리 장음, 허용 목록 이탈,
                   산업 트랙(TRACKS) 누락·중복 배정, 산업 의미 분류: 제목·기관명 신호·기관 확정·비정규 라벨)
  [5] claims       하드코딩 수치 & SEO 불일치 (건수 표기, canonical/OG, sitemap lastmod)
                   + 가이드(guides/)·FAQ 페이지의 canonical/OG/sitemap 포함과 em dash 금지·h1 검사
  [6] urls         URL/링크 이상 (빈 URL, 스테이징 도메인, 추적 파라미터, 비-HTTPS, 깨진 링크)
  [7] static       정적 페이지 일관성 (index.html JSON vs events/·카테고리 HTML)

사용법
------
  python3 scripts/nzpe_quality_gate.py nz-pro-events-repo
  python3 scripts/nzpe_quality_gate.py site.zip --json out.json --md out.md
  python3 scripts/nzpe_quality_gate.py site/ --year 2027 --strict
  python3 scripts/nzpe_quality_gate.py site/ --only eligibility,dates --verbose
  python3 scripts/nzpe_quality_gate.py site/ --check-links --link-limit 30

종료 코드
---------
  0  오류 없음 (경고만 있거나 없음)
  1  오류(Hard Fail) 발견 → 배포 중단
  2  입력 오류 (사이트 폴더 아님, index.html 없음, EVENTS 파싱 실패 등)

설계 원칙
---------
- 사이트 안에 이미 존재하는 값(데이터의 industry/city/type, 카테고리 폴더명)을 기준선으로 삼는다.
  별도 허용 목록이 낡아서 생기는 거짓 경보를 줄이기 위해서다.
- 데이터가 실제로 틀렸거나 사용자를 오도하는 항목은 오류, 판단이 갈리거나 미관 문제는 경고로 낸다.
- 외부 네트워크는 --check-links 를 준 경우에만 사용한다.
"""

from __future__ import annotations

import argparse
import base64
import collections
import datetime as dt
import difflib
import html as html_mod
import json
import os
import re
import sys
import tempfile
from pathlib import Path
import traceback
import unicodedata
import zipfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

VERSION = "1.4.0"
GATE_NAME = "nzpe_quality_gate"

# 산업 분류 규칙 단일 원천(nzpe_taxonomy.py). 같은 폴더에 있으면 함께 읽는다.
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from nzpe_taxonomy import (
        INDUSTRY_LABELS as TAXONOMY_INDUSTRY_LABELS,
        TAXONOMY_VERSION,
        ORG_CONFIRMED as TAXONOMY_ORG_CONFIRMED,
        TITLE_SIGNALS as TAXONOMY_TITLE_SIGNALS,
        ORG_NAME_SIGNALS as TAXONOMY_ORG_SIGNALS,
        alias_problems as taxonomy_alias_problems,
        classify_events as taxonomy_classify_events,
    )
except Exception:  # pragma: no cover — 규칙 모듈이 없는 옛 배포본은 구조 검사만 한다
    TAXONOMY_INDUSTRY_LABELS = {}
    TAXONOMY_VERSION = "absent"
    TAXONOMY_ORG_CONFIRMED = []
    TAXONOMY_TITLE_SIGNALS = []
    TAXONOMY_ORG_SIGNALS = []
    taxonomy_alias_problems = None
    taxonomy_classify_events = None

CATEGORY_TITLES = {
    "eligibility": "[1] 참가 자격/대상 제한 누락",
    "dates": "[2] 날짜/연도 모순",
    "format": "[3] 온라인/오프라인 모순",
    "normalize": "[4] 정규화·중복·오타",
    "claims": "[5] 하드코딩 수치 & SEO 불일치",
    "urls": "[6] URL/링크 이상",
    "static": "[7] 정적 페이지 일관성",
}

# ---------------------------------------------------------------------------
# 스키마·분류 상수
# ---------------------------------------------------------------------------

REQUIRED_FIELDS = {
    "title": str,
    "org": str,
    "industry": str,
    "date": str,
    "url": str,
    "online": bool,
    "type": str,
}
NULLABLE_FIELDS = {"time": str, "city": str, "venue": str, "end_date": str}
KNOWN_EXTRA_FIELDS = {
    "eligibility", "eligibility_note", "audience", "access", "restriction",
    "price_status", "price_text", "price_evidence", "evidence",
    "attendance", "id", "start", "end", "note", "notes",
    # CPD credit the organiser states for this event on its own page
    # (drafts/cpd-verified.json). A number in cpd plus the unit it is counted in.
    "cpd", "cpd_unit",
    # Free entry the organiser states on its own page
    # (drafts/nzpe-free-verified.json). price_status=known + price_text=Free
    # requires price_evidence; free/cost are accepted aliases.
    "free", "cost",
}

# attendance — online 플래그가 "참석할 수 있는 방식"을 담게 되면서
# 하이브리드(현장 + 생중계)를 온라인 전용 이벤트와 구분하는 표기.
KNOWN_ATTENDANCE = {"in-person", "online", "hybrid"}
ELIGIBILITY_KEYS = ("eligibility", "eligibility_note", "audience", "access", "restriction")

# 카드 분류기(classifyEvent)가 인식하는 type 값.
# 이 목록에 없으면 카드에 유형 태그가 하나도 붙지 않는다(필터에서도 사라짐).
KNOWN_TYPES = {
    # 카드 유형 값(2026-12-16 영문화). 이 목록에 없으면 카드에 유형 태그가 붙지 않는다.
    # index.html 의 classifyEvent 가 이 값을 태그(conference/cpd/workshop/...)로 옮긴다.
    "Awards",
    "Awards & Networking",
    "Awards Dinner",
    "Book Launch",
    "Branch Meeting",
    "Breakfast Event",
    "Breakfast Meeting",
    "Careers",
    "Careers Expo",
    "Careers Fair",
    "Clubs Expo",
    "Community",
    "Competition",
    "Conference",
    "Conference & Expo",
    "Conference & Trade Show",
    "Course",
    "Dinner Event",
    "Drop-in Session",
    "Event",
    "Expo",
    "Expo & Conference",
    "Festival",
    "Festival & Volunteering",
    "Forum",
    "Gala & Awards",
    "Hackathon",
    "Hui",
    "Launch & Networking",
    "Leadership Exchange",
    "Lunch Meeting",
    "Masterclass",
    "Meeting",
    "Meetup",
    "Mentoring",
    "Networking",
    "Networking & Briefing",
    "Networking & Workshop",
    "Online Course",
    "Online Seminar",
    "Online Training",
    "Online Workshop",
    "Orientation",
    "Parade",
    "Presentation & Networking",
    "Programme",
    "Programme Launch",
    "Regional Meeting",
    "Seminar",
    "Site Tour",
    "Social",
    "Society Meeting",
    "Study Day",
    "Summit",
    "Symposium",
    "Talk",
    "Trade Day",
    "Training",
    "Training & Networking",
    "Volunteering",
    "Webinar",
    "Workshop",
}

ELIGIBILITY_ALLOWED_PATTERNS = [
    r"^(uoa|university of auckland) students? only$",
    r"^(otago|university of otago) students? only$",
    r"^(waikato|university of waikato) students? only$",
    r"^(uc|university of canterbury) students? only$",
    r"^(massey|massey university) students? only$",
    r"^(vuw|victoria university of wellington) students? only$",
    r"^(aut|autsa) students? only$",
    r"^(lincoln|university of lincoln) students? only$",
    r"^(ara|toi ohomai|unitec|weltec|whitireia|mit) students? only$",
    r"^students? only$",
    r"^members? only$",
    r"^members? and guests? only$",
    r"^exclusive / members$",
    r"^exclusive$",
    r"^invitation only$",
    r"^invite only$",
    r"^fellows? only$",
    r"^alumni only$",
    r"^staff only$",
    r"^postgraduate (&|and) research staff only$",
    r"^restricted audience$",
    r"^women only$",
    r"^under ?\d+ only$",
]

STUDENT_ORG_TOKENS = (
    "university of auckland", "uoa", "ausa", "cdes", "career development centre",
    "careers development and employability", "velocity",
    "centre for innovation and entrepreneurship", "university of otago", "ousa",
    "university of waikato", "waikato students", "university of canterbury", "ucsa",
    "massey university", "victoria university of wellington", "vuwsa", "autsa",
    "aut / autsa", "lincoln university", "lusa", "students' union", "students association",
    "students' association", "students union",
)

MEMBER_PATTERNS = [
    r"\bmembers?\b",
    r"\bexclusive\b",
    r"\binvitation[- ]only\b",
    r"\binvite[- ]only\b",
    r"\binvitation only\b",
    r"\bfellows only\b",
    r"\bdistinguished fellows\b",
    r"\bbook club\b",
]

ONLINE_WORDS = re.compile(
    r"\b(online|zoom|teams|webinars?|web ?casts?|virtual|livestreams?|live[- ]streams?|hybrid)\b", re.I
)
STREET_HINT = re.compile(
    r"(\d+\s*[/\-]?\s*\d*\s*(street|st|road|rd|avenue|ave|terrace|drive|lane|place|crescent|"
    r"highway|parade|quay|square|way|rise)\b)|(level \d)|(suite \d)|(shop \d)",
    re.I,
)
VENUE_NAME_EXCEPTIONS = {"virtual eye", "virtual production studio"}

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "utm_id",
    "gclid", "fbclid", "msclkid", "mc_cid", "mc_eid", "_hsenc", "_hsmi",
    "__hstc", "__hssc", "__hsfp", "hsfp", "hstc", "hssc", "hxref", "hsctatracking",
    "mkt_tok", "trk", "trk_contact", "oly_enc_id", "oly_anon_id", "vero_id", "eventorigin",
}

STAGING_HOST_RE = re.compile(
    r"^(localhost|127\.\d+\.\d+\.\d+|0\.0\.0\.0|\[::1\])$|"
    r"(^|\.)(test|testing|staging|stage|dev|sandbox|preprod|uat|preview)\.|"
    r".*\.(test|example|invalid|localhost)$",
    re.I,
)
HOST_ALLOWLIST = {"www.testingmind.com", "testingmind.com"}

LISTING_URL_RE = re.compile(
    r"(/events?/?$|/events?/list|/events?/calendar|/upcoming|/whats-on/?$|/whats-on/calendar|"
    r"/calendar/?$|/event-calendar|/events-and-training(-calendar)?/?$|/all-events/?$|"
    r"/events\?|/list\.aspx|/event\?action=view&event_id=\d+/?$)",
    re.I,
)

MACRON_PAIRS = [
    ("Whangārei", "Whangarei"),
    ("Ngāruawāhia", "Ngaruawahia"),
    ("Tāmaki", "Tamaki"),
    ("Ōtautahi", "Otautahi"),
    ("Manawatū", "Manawatu"),
    ("Whanganui", "Wanganui"),
]

MACRON_FOLD = str.maketrans({
    "ā": "a", "ē": "e", "ī": "i", "ō": "o", "ū": "u",
    "Ā": "A", "Ē": "E", "Ī": "I", "Ō": "O", "Ū": "U",
    "’": "'", "‘": "'", "–": "-", "—": "-", "‐": "-", "‑": "-",
})

MOJIBAKE_HINTS = ("â€™", "â€“", "â€œ", "Ã©", "Ã¢", "Â ", "ï¿½")
KOREAN_RE = re.compile(r"[\uac00-\ud7a3]")
CSS_OR_JS_HREF = re.compile(r"('\s*\+|\+\s*'|\$\{|%\(|%s)")


# ---------------------------------------------------------------------------
# 결과 모델
# ---------------------------------------------------------------------------

@dataclass
class Finding:
    category: str
    severity: str            # "error" | "warning" | "info"
    code: str
    message: str
    subject: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "category": self.category,
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
            "subject": self.subject,
            "evidence": self.evidence,
        }


class Gate:
    def __init__(self, max_examples: int = 5) -> None:
        self.findings: List[Finding] = []
        self.max_examples = max_examples
        self.counters: collections.Counter = collections.Counter()

    def add(self, category: str, severity: str, code: str, message: str,
            subject: str = "", **evidence: Any) -> None:
        self.findings.append(Finding(category, severity, code, message, subject, evidence))
        self.counters[(category, severity, code)] += 1

    def error(self, category: str, code: str, message: str, subject: str = "", **evidence: Any) -> None:
        self.add(category, "error", code, message, subject, **evidence)

    def warn(self, category: str, code: str, message: str, subject: str = "", **evidence: Any) -> None:
        self.add(category, "warning", code, message, subject, **evidence)

    def info(self, category: str, code: str, message: str, subject: str = "", **evidence: Any) -> None:
        self.add(category, "info", code, message, subject, **evidence)

    def errors(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    def warnings(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == "warning"]

    def by_category(self) -> Dict[str, Dict[str, int]]:
        out: Dict[str, Dict[str, int]] = {c: {"error": 0, "warning": 0, "info": 0} for c in CATEGORY_TITLES}
        for f in self.findings:
            out.setdefault(f.category, {"error": 0, "warning": 0, "info": 0})[f.severity] += 1
        return out

    def code_summary(self) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        seen = set()
        for f in self.findings:
            key = (f.category, f.severity, f.code)
            if key in seen:
                continue
            seen.add(key)
            examples = [g.evidence.get("summary") or g.subject
                        for g in self.findings if (g.category, g.severity, g.code) == key]
            rows.append({
                "category": f.category,
                "severity": f.severity,
                "code": f.code,
                "count": self.counters[key],
                "message": f.message,
                "examples": examples[: self.max_examples],
            })
        rows.sort(key=lambda r: (r["category"], r["severity"] != "error", r["code"]))
        return rows


# ---------------------------------------------------------------------------
# 문자열·날짜 유틸
# ---------------------------------------------------------------------------

def fold_text(s: Optional[str]) -> str:
    """장음·따옴표·각종 대시를 접어 비교용 문자열로 만든다."""
    if not s:
        return ""
    s = unicodedata.normalize("NFC", str(s)).translate(MACRON_FOLD)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return s.lower()


def ascii_slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    s = s.lower().replace("'", "").replace("’", "")
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s


def norm_title(s: str) -> str:
    s = fold_text(s)
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def squash(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def strip_tags(s: str) -> str:
    return squash(html_mod.unescape(re.sub(r"<[^>]+>", "", s or "")))


def parse_date(value: Any) -> Optional[dt.date]:
    if not isinstance(value, str):
        return None
    v = value.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return None
    try:
        return dt.date.fromisoformat(v)
    except ValueError:
        return None


def url_key(url: str) -> str:
    """추적 파라미터를 떼고 비교용 URL 키를 만든다."""
    from urllib.parse import urlsplit, parse_qsl, urlencode
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
         if k.lower() not in TRACKING_PARAMS]
    return f"{parts.scheme}://{parts.netloc.lower()}{parts.path}" + (f"?{urlencode(q)}" if q else "")


# ---------------------------------------------------------------------------
# 시간 해석
# ---------------------------------------------------------------------------

_TZ_TAIL = re.compile(r"\s*(nzdt|nzst|nzt|utc[+-]?\d{0,2}|gmt[+-]?\d{0,2})\s*$", re.I)
_TOKEN = r"(?P<{p}h>\d{{1,2}})(?:[:.](?P<{p}m>\d{{2}}))?\s*(?P<{p}ap>[ap]\.?\s?m\.?)?"
_SEP = r"(?:\s*(?:-|–|—|to|until|~)\s*)"
RANGE_RE = re.compile(r"^\s*" + _TOKEN.format(p="a") + _SEP + _TOKEN.format(p="b") + r"\s*$", re.I)
SINGLE_RE = re.compile(r"^\s*" + _TOKEN.format(p="a") + r"\s*$", re.I)
DATEISH_RE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b|\b\d+\s*days?\b|"
    r"(?<![\d:])\d{1,2}(?!:)\s*[-–~/]\s*\d{1,2}(?![\d:])",
    re.I,
)
DOT_TIME_RE = re.compile(r"\d\.\d{2}")
# "Day 1 09:00-17:00" —  여러 날 일정의 날짜별 시간 표기
DAY_PREFIX_RE = re.compile(r"^\s*day\s*\d+\s*[:.,–—-]?\s*", re.I)


def _minutes(h: str, m: Optional[str], ap: Optional[str], inherit_pm: bool = False) -> Optional[int]:
    try:
        hh = int(h)
        mm = int(m) if m else 0
    except (TypeError, ValueError):
        return None
    if mm > 59 or hh > 24 or (hh == 24 and mm):
        return None
    ap = (ap or "").replace(".", "").replace(" ", "").lower()
    if ap:
        if hh > 12 or hh < 1:
            return None
        if ap == "pm" and hh != 12:
            hh += 12
        if ap == "am" and hh == 12:
            hh = 0
    elif inherit_pm and hh < 12:
        hh += 12
    return hh * 60 + mm


def _segment(seg: str) -> Optional[Tuple[str, Optional[int], Optional[int], Optional[str]]]:
    """한 구간("09:00-17:00" 또는 "Day 2 09:00-16:30")을 해석한다."""
    seg = DAY_PREFIX_RE.sub("", seg.strip())
    ap_hint = None
    m = RANGE_RE.match(seg)
    if m:
        a_ap, b_ap = m.group("aap"), m.group("bap")
        a = _minutes(m.group("ah"), m.group("am"), a_ap,
                     inherit_pm=bool(b_ap) and not a_ap and b_ap.lower().startswith("p"))
        b = _minutes(m.group("bh"), m.group("bm"), b_ap)
        if a is not None and b is not None and b <= a and (not a_ap) and b_ap and b_ap.lower().startswith("p"):
            b += 12 * 60
        return ("range", a, b, None)
    m = SINGLE_RE.match(seg)
    if m:
        return ("single", _minutes(m.group("ah"), m.group("am"), m.group("aap")), None, None)
    return None


def _strip_named_years(text: str) -> str:
    """제목·슬러그에서 고유명사로 쓰인 연도를 지운다.

    "Planning Act 2026" 처럼 법령 이름에 붙은 연도, "2027/2028" 처럼 두 해를 묶어
    쓴 표기는 이벤트 일정의 연도 오기가 아니므로 검사 대상에서 뺀다.
    """
    t = re.sub(r"\bact[\s-]+(?:19|20)\d{2}\b", " Act ", text, flags=re.I)
    t = re.sub(r"(?<![\d])(?:19|20)\d{2}\s*[/–—-]\s*(?:19|20)\d{2}(?![\d])", " ", t)
    # Named annual indices/reports (e.g. "Global Pension Index 2026") — the year is
    # part of the publication's name, not the event's schedule year.
    t = re.sub(r"\b(?:index|indices|report|survey|review|outlook)[\s-]+(?:19|20)\d{2}\b", " ", t, flags=re.I)
    return t


def analyse_time(value: Any) -> Dict[str, Any]:
    """time 필드를 해석해 문제 목록과 시작/종료 분을 돌려준다."""
    out: Dict[str, Any] = {"issues": [], "start": None, "end": None, "raw": value, "kind": "empty"}
    if value is None or (isinstance(value, str) and not value.strip()):
        return out
    if not isinstance(value, str):
        out["kind"] = "bad-type"
        out["issues"].append(("TIME-TYPE", "time 값이 문자열이 아님"))
        return out
    raw = value.strip()
    raw = _TZ_TAIL.sub("", raw).strip()          # 뒤에 붙은 시간대 표기 제거
    if DATEISH_RE.search(raw):
        out["issues"].append(("TIME-DATE", "time 필드에 날짜/기간 표기가 들어 있음"))

    # 여러 날 일정의 날짜별 시간("Day 1 09:00-17:00, Day 2 09:00-16:30")
    if "," in raw and not DATEISH_RE.search(raw):
        parts = [_segment(p) for p in raw.split(",") if p.strip()]
        if parts and all(p is not None for p in parts):
            out["kind"] = "multi"
            out["start"] = parts[0][1]
            out["end"] = parts[-1][2] or parts[-1][1]
            if DOT_TIME_RE.search(raw):
                out["issues"].append(("TIME-DOT", "시간 구분자로 콜론 대신 마침표를 씀"))
            bad = [p for p in parts if p[1] is None or (p[2] is not None and p[2] <= p[1])]
            if bad:
                out["issues"].append(("TIME-INVALID", "구간 시각 값을 해석할 수 없음"))
            return out

    m = RANGE_RE.match(raw)
    if m:
        out["kind"] = "range"
        a_ap, b_ap = m.group("aap"), m.group("bap")
        # 종료만 오전/오후 표기면 시작에도 같은 표기를 물려준다("2.00-4.00pm")
        a = _minutes(m.group("ah"), m.group("am"), a_ap, inherit_pm=bool(b_ap) and not a_ap and b_ap.lower().startswith("p"))
        b = _minutes(m.group("bh"), m.group("bm"), b_ap)
        if a is not None and b is not None and b <= a and (not a_ap) and b_ap and b_ap.lower().startswith("p"):
            b += 12 * 60                          # "7.00-8.15pm" 처럼 시작에 표기가 없을 때만 보정
        out["start"], out["end"] = a, b
        if DOT_TIME_RE.search(raw):
            out["issues"].append(("TIME-DOT", "시간 구분자로 콜론 대신 마침표를 씀"))
        if a is None or b is None:
            out["issues"].append(("TIME-INVALID", "시각 값을 해석할 수 없음"))
        else:
            if b == a:
                out["issues"].append(("TIME-ORDER", "시작과 종료 시각이 같음"))
            elif b < a:
                # 자정을 넘기는 일정(18:30-00:30)은 오류가 아니라 참고
                if a >= 12 * 60 and b <= 6 * 60:
                    out["issues"].append(("TIME-OVERNIGHT", "자정을 넘기는 일정으로 보임"))
                else:
                    out["issues"].append(("TIME-ORDER", "종료 시각이 시작 시각보다 빠름"))
            if a_ap and not b_ap and b is not None and b < 12 * 60:
                out["issues"].append(("TIME-MIXED", "시작만 오전/오후 표기이고 종료는 24시간제"))
        return out

    m = SINGLE_RE.match(raw)
    if m:
        out["kind"] = "single"
        out["start"] = _minutes(m.group("ah"), m.group("am"), m.group("aap"))
        if DOT_TIME_RE.search(raw):
            out["issues"].append(("TIME-DOT", "시간 구분자로 콜론 대신 마침표를 씀"))
        if out["start"] is None:
            out["issues"].append(("TIME-INVALID", "시각 값을 해석할 수 없음"))
        return out

    if re.search(r"[-–—]\s*$", raw):
        out["kind"] = "truncated"
        out["issues"].append(("TIME-TRUNCATED", "시간 범위가 끝나지 않고 잘려 있음"))
        return out
    if out["kind"] != "date-in-time":
        pass
    if not any(c == "TIME-DATE" for c, _ in out["issues"]):
        out["issues"].append(("TIME-FORMAT", "인식할 수 없는 시간 형식"))
    out["kind"] = out["kind"] if out["kind"] != "empty" else "unparsed"
    return out


# ---------------------------------------------------------------------------
# 사이트 로더
# ---------------------------------------------------------------------------

@dataclass
class StaticPage:
    path: str
    text: str


@dataclass
class Site:
    root: str
    index_html: str = ""
    events: List[Dict[str, Any]] = field(default_factory=list)
    events_source: str = ""
    event_dirs: Dict[str, str] = field(default_factory=dict)
    category_dirs: Dict[str, str] = field(default_factory=dict)
    pages: Dict[str, StaticPage] = field(default_factory=dict)
    sitemap: List[Tuple[str, Optional[str]]] = field(default_factory=list)
    build_date: Optional[dt.date] = None
    html_files: List[str] = field(default_factory=list)


def read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()


def extract_events_array(html_text: str) -> Optional[List[Dict[str, Any]]]:
    m = re.search(r"(?:var|const|let)\s+EVENTS\s*=", html_text)
    if not m:
        return None
    start = html_text.find("[", m.end())
    if start < 0:
        return None
    depth = 0
    quote: Optional[str] = None
    escaped = False
    for i in range(start, len(html_text)):
        ch = html_text[i]
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                blob = html_text[start:i + 1]
                try:
                    return json.loads(blob)
                except json.JSONDecodeError:
                    fixed = re.sub(r"([{,]\s*)([A-Za-z_][A-Za-z0-9_]*)\s*:", r'\1"\2":', blob)
                    fixed = fixed.replace("'", '"')
                    return json.loads(fixed)
    return None


def load_site(path: str, gate: Gate) -> Optional[Site]:
    root = path
    if path.lower().endswith(".zip"):
        tmp = tempfile.mkdtemp(prefix="nzpe-gate-")
        with zipfile.ZipFile(path) as zf:
            zf.extractall(tmp)
        root = tmp
        entries = [e for e in os.listdir(root) if not e.startswith("__MACOSX")]
        if len(entries) == 1 and os.path.isdir(os.path.join(root, entries[0])):
            root = os.path.join(root, entries[0])
    if not os.path.isdir(root):
        gate.error("static", "INPUT-NOT-DIR", f"사이트 폴더가 아님: {path}", path)
        return None
    index_path = os.path.join(root, "index.html")
    if not os.path.isfile(index_path):
        gate.error("static", "INPUT-NO-INDEX", "index.html 이 없음", root)
        return None

    site = Site(root=root)
    site.index_html = read_text(index_path)

    data = extract_events_array(site.index_html)
    if data is None:
        alt = os.path.join(root, "events.json")
        if os.path.isfile(alt):
            data = json.loads(read_text(alt))
            site.events_source = "events.json"
        else:
            gate.error("static", "INPUT-NO-EVENTS", "index.html 에서 EVENTS 배열을 찾지 못함", index_path)
            return None
    else:
        site.events_source = "index.html:var EVENTS"
    if not isinstance(data, list):
        gate.error("static", "INPUT-EVENTS-TYPE", "EVENTS 가 배열이 아님", site.events_source)
        return None
    site.events = [e for e in data if isinstance(e, dict)]

    html_files: List[str] = []
    newest = 0.0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules", "__MACOSX")]
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                newest = max(newest, os.path.getmtime(full))
            except OSError:
                pass
            if fn.endswith((".html", ".htm")):
                html_files.append(rel)
    html_files.sort()
    site.html_files = html_files
    if newest:
        site.build_date = dt.date.fromtimestamp(newest)

    ev_root = os.path.join(root, "events")
    if os.path.isdir(ev_root):
        for name in sorted(os.listdir(ev_root)):
            full = os.path.join(ev_root, name)
            if not os.path.isdir(full):
                continue
            page = os.path.join(full, "index.html")
            if os.path.isfile(page):
                site.event_dirs[name] = f"events/{name}/index.html"
            else:
                gate.error("static", "STATIC-DIR-NO-INDEX",
                           "events/ 아래 폴더에 index.html 이 없음", f"events/{name}/")

    for name in sorted(os.listdir(root)):
        full = os.path.join(root, name)
        if not os.path.isdir(full) or name in ("events", ".git"):
            continue
        if not name.endswith("-events") or name == "free-events":
            continue
        page = os.path.join(full, "index.html")
        if os.path.isfile(page):
            site.category_dirs[name] = f"{name}/index.html"
        else:
            gate.error("static", "STATIC-DIR-NO-INDEX",
                       "카테고리 폴더에 index.html 이 없음", f"{name}/")

    sm = os.path.join(root, "sitemap.xml")
    if os.path.isfile(sm):
        text = read_text(sm)
        for m in re.finditer(r"<url>(.*?)</url>", text, re.S):
            block = m.group(1)
            loc = re.search(r"<loc>\s*(.*?)\s*</loc>", block, re.S)
            lastmod = re.search(r"<lastmod>\s*(.*?)\s*</lastmod>", block, re.S)
            if loc:
                site.sitemap.append((html_mod.unescape(loc.group(1).strip()),
                                     lastmod.group(1).strip() if lastmod else None))
    else:
        gate.error("claims", "SEO-NO-SITEMAP", "sitemap.xml 이 없음", "sitemap.xml")

    for rel in html_files:
        try:
            site.pages[rel] = StaticPage(path=rel, text=read_text(os.path.join(root, rel)))
        except OSError:
            gate.warn("static", "STATIC-READ-FAIL", "HTML 파일을 읽지 못함", rel)
    return site


# ---------------------------------------------------------------------------
# 공통 인덱스
# ---------------------------------------------------------------------------

class Index:
    def __init__(self, site: Site, year: int) -> None:
        self.site = site
        self.year = year
        self.events = site.events
        self.by_date: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
        for e in self.events:
            if isinstance(e.get("date"), str):
                self.by_date[e["date"]].append(e)

        self.cities = sorted({e["city"] for e in self.events if isinstance(e.get("city"), str) and e.get("city")})
        self.industries = sorted({e["industry"] for e in self.events if isinstance(e.get("industry"), str)})
        self.types = sorted({e["type"] for e in self.events if isinstance(e.get("type"), str)})
        self.orgs = sorted({e["org"] for e in self.events if isinstance(e.get("org"), str)})

        self.city_slug: Dict[str, str] = {ascii_slug(c): c for c in self.cities}
        self.industry_ids = sorted(self.industries, key=len, reverse=True)

        self.category_map: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
        for dirname in site.category_dirs:
            base = dirname[: -len("-events")]
            found: Optional[Tuple[Optional[str], Optional[str]]] = None
            for ind in self.industry_ids:
                if base.endswith("-" + ind):
                    city_part = base[: -(len(ind) + 1)]
                    found = (self.city_slug.get(city_part) or city_part or None, ind)
                    break
            if found is None:
                found = (self.city_slug.get(base) or base or None, None)
            self.category_map[dirname] = found

        self.city_counts = collections.Counter(e.get("city") for e in self.events)
        self.city_orgs: Dict[str, set] = collections.defaultdict(set)
        self.ci_counts = collections.Counter()
        self.ci_orgs: Dict[Tuple[str, str], set] = collections.defaultdict(set)
        for e in self.events:
            if e.get("city"):
                self.city_orgs[e["city"]].add(e.get("org"))
                self.ci_counts[(e.get("city"), e.get("industry"))] += 1
                self.ci_orgs[(e.get("city"), e.get("industry"))].add(e.get("org"))

        self.slug_event: Dict[str, Dict[str, Any]] = {}
        self.event_slug: Dict[int, str] = {}

    def eligibility_of(self, e: Dict[str, Any]) -> Optional[str]:
        for key in ELIGIBILITY_KEYS:
            v = e.get(key)
            if v is None:
                continue
            if isinstance(v, (list, tuple)):
                vals = [str(x).strip() for x in v if str(x).strip()]
                if vals:
                    return " / ".join(vals)
            elif isinstance(v, str) and v.strip():
                return v.strip()
        return None


# ---------------------------------------------------------------------------
# [1] eligibility
# ---------------------------------------------------------------------------

def _observed_open(e: Dict[str, Any]) -> bool:
    """주최 측이 전체 공개라고 밝힌 행( audience=open to public )인지."""
    return "open" in fold_text(str(e.get("audience") or ""))


def check_eligibility(site: Site, idx: Index, gate: Gate, opts: argparse.Namespace) -> None:
    cat = "eligibility"
    fold_tokens = [fold_text(t) for t in STUDENT_ORG_TOKENS]
    student_industry = [e for e in idx.events if e.get("industry") == "students"]

    for e in idx.events:
        elig = idx.eligibility_of(e)
        title = e.get("title") or ""
        org = e.get("org") or ""
        url = (e.get("url") or "").lower()
        industry = e.get("industry")
        looked_student = (
            industry == "students"
            or ".ac.nz" in url
            or any(tok in fold_text(org) for tok in fold_tokens)
        )
        if looked_student and not elig and not _observed_open(e):
            if industry == "students":
                gate.error(cat, "ELIG-STUDENTS-MISSING",
                           "학생 전용 이벤트인데 참가 자격(eligibility) 표기가 없음",
                           f"{e.get('date')} {title}",
                           summary=f"{title} ({org})", org=org, date=e.get("date"))
            else:
                gate.warn(cat, "ELIG-STUDENTS-UNCLEAR",
                          "대학·학생 관련 이벤트인데 students 산업이 아니고 참가 자격 표기도 없음",
                          f"{e.get('date')} {title} · {org}",
                          summary=f"{title} ({org})")

        memberish = any(re.search(p, fold_text(title)) for p in MEMBER_PATTERNS)
        if memberish and not elig:
            gate.warn(cat, "ELIG-MEMBER-MISSING",
                      "회원/초청 전용으로 보이는데 참가 자격 표기가 없음",
                      f"{e.get('date')} {title}",
                      summary=f"{title} ({org})", org=org)

    if student_industry:
        gate.info(cat, "ELIG-STUDENTS-BASELINE",
                  f"students 산업 이벤트 {len(student_industry)}건", "students")

    allowed = [re.compile(p) for p in ELIGIBILITY_ALLOWED_PATTERNS]
    for e in idx.events:
        elig = idx.eligibility_of(e)
        if not elig:
            continue
        title = e.get("title") or ""
        norm = squash(fold_text(elig))
        if not norm:
            gate.error(cat, "ELIG-EMPTY", "eligibility 값이 비어 있음", title)
            continue
        if _observed_open(e):
            continue
        if not any(p.match(norm) for p in allowed):
            gate.warn(cat, "ELIG-UNKNOWN-VALUE", "허용 목록에 없는 참가 자격 표기",
                      f"{title} → {elig}", summary=f"{title} → {elig}")
        if "student" in norm and e.get("industry") != "students":
            gate.warn(cat, "ELIG-STUDENT-OUTSIDE-CATEGORY",
                      "students 산업이 아닌데 학생 전용 표기가 붙음",
                      f"{title} → {elig}", summary=f"{title} → {elig}")
        if re.search(r"members? only|exclusive", norm) and re.search(
                r"free for all|open to all|open to everyone|public welcome", fold_text(title)):
            gate.warn(cat, "ELIG-CONTRADICTION",
                      "제목은 전체 공개를 시사하는데 회원 전용 표기가 붙음",
                      f"{title} → {elig}", summary=f"{title} → {elig}")


# ---------------------------------------------------------------------------
# [2] dates
# ---------------------------------------------------------------------------

def check_dates(site: Site, idx: Index, gate: Gate, opts: argparse.Namespace) -> None:
    cat = "dates"
    today = opts.as_of
    year = idx.year
    years_seen: collections.Counter = collections.Counter()

    for e in idx.events:
        title = e.get("title") or "(제목 없음)"
        raw = e.get("date")
        d = parse_date(raw)
        if d is None:
            if isinstance(raw, str) and re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", raw.strip()):
                gate.error(cat, "DATE-FORMAT", "날짜 형식이 YYYY-MM-DD 가 아님",
                           f"{raw} · {title}", summary=f"{raw} · {title}")
            else:
                gate.error(cat, "DATE-INVALID", "날짜가 없거나 해석 불가",
                           f"{raw!r} · {title}", summary=f"{raw!r} · {title}")
        else:
            years_seen[d.year] += 1
            if d.year != year:
                gate.error(cat, "DATE-YEAR", f"{year}년 캘린더에 {d.year}년 날짜가 들어감",
                           f"{raw} · {title}", summary=f"{raw} · {title}")
            if d.year == today.year and d < today:
                gate.warn(cat, "DATE-PAST", "이미 지난 날짜의 이벤트",
                          f"{raw} · {title}", summary=f"{raw} · {title}")

        end_raw = e.get("end_date")
        if end_raw is not None:
            de = parse_date(end_raw)
            if de is None:
                gate.error(cat, "ENDDATE-INVALID", "end_date 형식이 잘못됨",
                           f"{end_raw!r} · {title}", summary=title)
            else:
                if de.year != year:
                    gate.error(cat, "ENDDATE-YEAR", "end_date 가 캘린더 연도를 벗어남",
                               f"{end_raw} · {title}", summary=title)
                if d and de < d:
                    gate.error(cat, "ENDDATE-ORDER", "종료일이 시작일보다 빠름",
                               f"{raw} → {end_raw} · {title}", summary=f"{raw} → {end_raw} · {title}")
                if d and de == d:
                    gate.warn(cat, "ENDDATE-SAME", "end_date 가 시작일과 같음",
                              f"{raw} · {title}", summary=title)

        t = analyse_time(e.get("time"))
        for code, msg in t["issues"]:
            sev = {"TIME-ORDER": "error",
                   "TIME-INVALID": "error",
                   "TIME-TYPE": "error",
                   "TIME-OVERNIGHT": "info"}.get(code, "warning")
            target = f"{e.get('time')!r} · {title}"
            gate.add(cat, sev, code, f"시간 표기 문제: {msg}", target, summary=target)

        if KOREAN_RE.search(title) and re.search(r"\d{1,2}\s*월", title):
            gate.warn(cat, "TITLE-KO-MONTH", "제목에 한국어 월 표기가 남아 있음", title, summary=title)
        yrs = {y for y in re.findall(r"\b((?:19|20)\d{2})\b", _strip_named_years(title))}
        if any(y != str(year) for y in yrs):
            gate.warn(cat, "TITLE-OTHER-YEAR", "제목에 캘린더 연도가 아닌 연도가 들어감",
                      title, summary=f"{title} · {sorted(yrs)}")

    if years_seen:
        dist = ", ".join(f"{y}:{n}" for y, n in sorted(years_seen.items()))
        gate.info(cat, "DATE-DISTRIBUTION", f"날짜 연도 분포 {dist}", "events")
        if set(years_seen) == {year}:
            gate.info(cat, "DATE-ALL-IN-YEAR",
                      f"모든 이벤트가 {year}년 안에 있음 ({sum(years_seen.values())}건)", "events")

    for e in idx.events:
        url = e.get("url") or ""
        title = e.get("title") or ""
        # 경로에 들어간 4자리 과정 번호(예: courses/2079-...)를 연도로 오인하지 않도록
        # 실제 달력 연도로 쓸 수 있는 범위만 본다.
        bad = sorted({y for y in re.findall(r"(?<![\d])(20\d{2})(?![\d])", url)
                      if y != str(year) and 2000 <= int(y) <= 2035})
        if bad:
            # Organiser URLs often carry the post/season year (2025-26 season pages,
            # 2026 news posts) rather than the event year. Minho-nim decided on
            # 2026-12-17 that these verified organiser URL patterns are INFO, not
            # warnings, so real listing problems stand out.
            gate.info(cat, "URL-OTHER-YEAR",
                      f"URL 에 캘린더 연도가 아닌 {', '.join(bad)}가 들어 있음",
                      f"{url} · {title}", summary=f"{url} · {', '.join(bad)}")

    for slug in site.event_dirs:
        m = re.search(r"-(20\d{2})-(\d{2})-(\d{2})(?:-\d+)?$", slug)
        if not m:
            gate.warn("static", "SLUG-NO-DATE", "events 폴더 이름 끝에 날짜가 없음", slug, summary=slug)
            continue
        try:
            dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            gate.error("static", "SLUG-DATE-INVALID", "폴더 이름의 날짜가 실재하지 않음", slug, summary=slug)
            continue
        if int(m.group(1)) != year:
            gate.warn(cat, "SLUG-OTHER-YEAR", f"이벤트 폴더 이름에 {m.group(1)}가 들어 있음(캘린더는 {year})",
                      slug, summary=slug)
        body_years = sorted({y for y in re.findall(r"(?<![\d])(20\d{2})(?![\d])",
                                                   _strip_named_years(slug[: m.start()]))
                             if y != str(year)})
        if body_years:
            gate.warn(cat, "SLUG-BODY-YEAR", "슬러그(제목 부분)에 다른 연도 표기가 들어 있음",
                      slug, summary=f"{slug} · {', '.join(body_years)}")


# ---------------------------------------------------------------------------
# [3] online / offline
# ---------------------------------------------------------------------------

def check_format(site: Site, idx: Index, gate: Gate, opts: argparse.Namespace) -> None:
    cat = "format"
    street_after = re.compile(
        r"\s*(street|st\b|road|rd\b|terrace|avenue|ave\b|drive|lane|place|crescent|highway|"
        r"parade|quay|square|park\b|ways?\b)", re.I)
    city_alias = {fold_text(c): c for c in idx.cities if len(fold_text(c)) >= 4}

    for e in idx.events:
        title = e.get("title") or ""
        venue = e.get("venue") or ""
        city = e.get("city")
        online = e.get("online")
        target = f"{e.get('date')} {title}"

        if not isinstance(online, bool):
            gate.error(cat, "ONLINE-FLAG-TYPE", "online 값이 true/false 가 아님", target, summary=target)
            continue

        att = e.get("attendance")
        if att is not None:
            if att not in KNOWN_ATTENDANCE:
                gate.warn(cat, "ATTENDANCE-UNKNOWN", "attendance 값이 허용 목록에 없음",
                          f"{title} · attendance={att!r}", summary=f"{title} · {att}")
            elif att == "in-person" and online:
                gate.warn(cat, "ATTENDANCE-FLAG", "attendance=in-person 인데 online=true",
                          target, summary=target)
            elif att == "online" and not online:
                gate.warn(cat, "ATTENDANCE-FLAG", "attendance=online 인데 online=false",
                          target, summary=target)

        if online:
            hybrid = (e.get("attendance") or "").lower() == "hybrid"
            if venue:
                fv = fold_text(venue)
                if not any(x in fv for x in VENUE_NAME_EXCEPTIONS):
                    looks_online_label = bool(ONLINE_WORDS.search(venue)) and not STREET_HINT.search(venue)
                    if not looks_online_label and not hybrid:
                        gate.warn(cat, "ONLINE-WITH-VENUE",
                                  "online=true 인데 물리 장소(venue)가 있음(하이브리드이거나 플래그 오류)",
                                  f"{title} · venue={venue!r}", summary=f"{title} · {venue}")
            if city and not hybrid:
                gate.warn(cat, "ONLINE-WITH-CITY", "online=true 인데 도시가 지정됨",
                          f"{title} · city={city}", summary=f"{title} · {city}")
        else:
            hay = " ".join([title, venue])
            m = ONLINE_WORDS.search(hay)
            hybrid = (e.get("attendance") or "").lower() == "hybrid"
            if m and not hybrid and not any(x in fold_text(venue) for x in VENUE_NAME_EXCEPTIONS):
                gate.warn(cat, "OFFLINE-ONLINE-WORD",
                          f"online=false 인데 제목/장소에 '{m.group(0)}'가 들어감",
                          f"{title} · venue={venue!r}", summary=f"{title} · {m.group(0)}")
            if not city and not venue:
                gate.warn(cat, "OFFLINE-NO-PLACE", "online=false 인데 도시와 장소가 모두 비어 있음",
                          target, summary=target)

        if city and venue:
            fc, fv = fold_text(city), fold_text(venue)
            if fc and fc not in fv and fc not in ("multiple cities",):
                for alias, real in city_alias.items():
                    if alias == fc:
                        continue
                    mm = re.search(r"\b" + re.escape(alias) + r"\b", fv)
                    if not mm:
                        continue
                    if street_after.match(fv[mm.end(): mm.end() + 14]):
                        continue                      # Albany Street, Cambridge Terrace
                    if fv[: mm.start()].rstrip().endswith("te"):
                        continue                      # Te Aroha, Te Awamutu
                    prefix = fv[: mm.start()].strip()
                    if prefix.endswith("hotel") or prefix.endswith("region"):
                        continue                      # Scenic Hotel Marlborough
                    gate.warn(cat, "CITY-VENUE-MISMATCH", "city 와 venue 가 다른 도시를 가리킴",
                              f"city={city} · venue={venue} · {title}",
                              summary=f"{city} ≠ {venue} · {title}")
                    break


# ---------------------------------------------------------------------------
# [4] normalize / duplicates
# ---------------------------------------------------------------------------

def extract_js_object_keys(html_text: str, var_name: str) -> Optional[List[str]]:
    """index.html 내 `var NAME = { ... }` 객체의 최상위 키 목록을 뽑는다(JS 리터럴 대응)."""
    m = re.search(r"(?:var|const|let)\s+" + re.escape(var_name) + r"\s*=\s*\{", html_text)
    if not m:
        return None
    start = html_text.find("{", m.start())
    depth = 0
    quote: Optional[str] = None
    escaped = False
    keys: List[str] = []
    token = ""
    for i in range(start, len(html_text)):
        ch = html_text[i]
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
                token += ch
            else:
                token += ch
            continue
        if ch in "\"'":
            quote = ch
            token += ch
            continue
        if ch == "{":
            depth += 1
            if depth == 1:
                token = ""
            continue
        if ch == "}":
            depth -= 1
            if depth == 0:
                return keys
            continue
        if depth != 1:
            continue
        if ch == ":":
            k = token.strip().strip("\"'")
            if k:
                keys.append(k)
            token = ""
        elif ch == ",":
            token = ""
        else:
            token += ch
    return keys


def extract_js_industry_labels(html_text: str) -> Optional[Dict[str, str]]:
    """index.html 의 `INDUSTRIES` 맵에서 industry 별 표시 라벨을 뽑는다."""
    m = re.search(r"(?:var|const|let)\s+INDUSTRIES\s*=\s*\{", html_text)
    if not m:
        return None
    end = html_text.find("\n};", m.start())
    blob = html_text[m.start(): end if end > 0 else len(html_text)]
    out: Dict[str, str] = {}
    for lm in re.finditer(r'"([a-z0-9-]+)"\s*:\s*\{\s*label\s*:\s*"([^"]*)"', blob):
        out[lm.group(1)] = html_mod.unescape(lm.group(2))
    return out or None


def extract_js_tracks(html_text: str) -> Optional[Dict[str, List[str]]]:
    """index.html 의 `var TRACKS = { ... }` 에서 트랙별 industry 목록을 뽑는다."""
    m = re.search(r"(?:var|const|let)\s+TRACKS\s*=\s*\{", html_text)
    if not m:
        return None
    end = html_text.find("\n};", m.start())
    blob = html_text[m.start(): end if end > 0 else len(html_text)]
    out: Dict[str, List[str]] = {}
    for tm in re.finditer(r'"?([A-Za-z][A-Za-z0-9-]*)"?\s*:\s*\{[^{}]*?inds\s*:\s*\[([^\]]*)\]', blob):
        out[tm.group(1)] = re.findall(r'"([^"]+)"', tm.group(2))
    return out or None


def check_normalize(site: Site, idx: Index, gate: Gate, opts: argparse.Namespace) -> None:
    cat = "normalize"

    # 4-1 필드 타입 / 미지의 키
    for n, e in enumerate(idx.events):
        label = f"#{n} {e.get('title') or '(제목 없음)'}"
        for key, typ in REQUIRED_FIELDS.items():
            if key not in e:
                gate.error(cat, "SCHEMA-MISSING", f"필수 필드 누락: {key}", label, summary=label)
                continue
            v = e.get(key)
            if not isinstance(v, typ):
                gate.error(cat, "SCHEMA-TYPE", f"{key} 값의 타입이 {typ.__name__} 가 아님",
                           f"{label} · {key}={v!r}", summary=label)
            elif typ is str and not str(v).strip():
                gate.error(cat, "SCHEMA-EMPTY", f"{key} 값이 빈 문자열", label, summary=label)
        for key, typ in NULLABLE_FIELDS.items():
            if key in e and e[key] is not None and not isinstance(e[key], typ):
                gate.error(cat, "SCHEMA-TYPE", f"{key} 값의 타입이 잘못됨",
                           f"{label} · {key}={e[key]!r}", summary=label)
        for key in e:
            if key in REQUIRED_FIELDS or key in NULLABLE_FIELDS or key in KNOWN_EXTRA_FIELDS:
                continue
            gate.warn(cat, "SCHEMA-UNKNOWN-KEY", f"스키마에 없는 필드: {key}", label, summary=f"{label} · {key}")

    # 4-1b 가격/무료 표기 (주최 측 페이지에서 확인되고 근거가 남은 경우에만)
    for n, e in enumerate(idx.events):
        label = f"#{n} {e.get('title') or '(제목 없음)'}"
        ps = e.get("price_status")
        if ps is not None and ps not in ("known", "unknown"):
            gate.warn(cat, "PRICE-STATUS-VALUE", "price_status 값이 known/unknown 이 아님",
                      f"{label} · {ps!r}", summary=label)
        if ps == "known":
            txt = e.get("price_text") if isinstance(e.get("price_text"), str) else ""
            if not txt.strip():
                gate.error(cat, "PRICE-TEXT-MISSING", "price_status=known 인데 price_text 가 비어 있음",
                           label, summary=label)
            elif re.search(r"\bfree\b", txt, re.I) and not (
                    isinstance(e.get("price_evidence"), str) and e["price_evidence"].strip()):
                gate.error(cat, "PRICE-EVIDENCE-MISSING",
                           "무료 표기(price_text=Free)인데 근거(price_evidence)가 없음",
                           label, summary=label)
        if e.get("free") is True and ps != "known":
            gate.error(cat, "PRICE-FREE-NO-EVIDENCE",
                       "free=true 인데 price_status=known 과 근거가 없음", label, summary=label)

    # 4-2 완전 중복 행
    seen: Dict[Tuple[str, ...], int] = collections.Counter()
    for e in idx.events:
        key = tuple(str(e.get(k)) for k in ("title", "org", "date", "city", "venue", "url"))
        seen[key] += 1
    for key, n in seen.items():
        if n > 1:
            gate.error(cat, "DUP-EXACT", f"완전히 동일한 이벤트 행이 {n}건",
                       f"{key[0]} · {key[2]}", summary=f"{key[0]} · {key[2]}")

    # 4-3 URL 중복
    by_url: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
    for e in idx.events:
        u = (e.get("url") or "").strip()
        if u:
            by_url[url_key(u)].append(e)
    for key, group in by_url.items():
        if len(group) == 1:
            continue
        titles = {squash(e.get("title") or "") for e in group}
        dates = {e.get("date") for e in group}
        dup_pairs = [(d, c) for (d, c), n in
                     collections.Counter((e.get("date"), e.get("city")) for e in group).items() if n > 1]
        if len(titles) == 1 and dup_pairs:
            gate.error(cat, "DUP-URL-SAME-DATE",
                       "같은 제목·같은 URL·같은 날짜·같은 도시 이벤트가 중복",
                       f"{next(iter(titles))} · {', '.join(str(d) for d, _ in dup_pairs)}",
                       summary=f"{next(iter(titles))} · {sorted(str(d) for d, _ in dup_pairs)}")
        elif len(titles) == 1:
            # A recurring series on the organiser's page is normal (Minho-nim, 2026-12-17).
            gate.info(cat, "DUP-URL-SERIES",
                      f"같은 제목·같은 URL 이 서로 다른 날짜에 {len(group)}회 반복(시리즈 또는 상세페이지 부재)",
                      f"{next(iter(titles))} · {key}", summary=f"{next(iter(titles))} · {len(group)}회")
        else:
            # Multiple events on one organiser page (calendar/listing URL) is normal.
            gate.info(cat, "DUP-URL-SHARED",
                      f"서로 다른 이벤트 {len(group)}건이 같은 URL 사용(목록 페이지 URL 가능성)",
                      key, summary=f"{key} · {len(group)}건")
        if LISTING_URL_RE.search(key):
            gate.info(cat, "URL-LISTING-PAGE", "상세 페이지가 아니라 목록/캘린더 페이지 URL 로 보임",
                      key, summary=key)

    # 4-4 같은 날짜 + 유사 제목
    for date, group in idx.by_date.items():
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                na, nb = norm_title(a.get("title") or ""), norm_title(b.get("title") or "")
                if not na or not nb or na == nb:
                    continue
                ratio = difflib.SequenceMatcher(None, na, nb).ratio()
                if ratio >= 0.94 and (a.get("url") or "") != (b.get("url") or ""):
                    gate.warn(cat, "DUP-SIMILAR-TITLE",
                              f"같은 날짜에 제목이 거의 같은 이벤트 2건(유사도 {ratio:.0%})",
                              f"{date} · {a.get('title')} / {b.get('title')}",
                              summary=f"{date} · {squash(a.get('title') or '')[:40]} / {squash(b.get('title') or '')[:40]}")
        tt: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
        for e in group:
            tt[squash(fold_text(e.get("title") or ""))].append(e)
        for tkey, g in tt.items():
            if len(g) > 1 and len({e.get("city") for e in g}) > 1:
                gate.warn(cat, "SLUG-COLLISION", "같은 날짜·같은 제목인데 도시가 달라 슬러그가 -2 로 갈라짐",
                          f"{date} · {g[0].get('title')}", summary=f"{date} · {g[0].get('title')}")

    # 4-5 표기 혼재 (장음 / 대시·공백)
    for fieldname in ("city", "org", "venue", "title"):
        groups: Dict[str, set] = collections.defaultdict(set)
        for e in idx.events:
            v = e.get(fieldname)
            if isinstance(v, str) and v.strip():
                groups[fold_text(v)].add(v.strip())
        for folded, variants in groups.items():
            if len(variants) < 2:
                continue
            variant_list = sorted(variants)
            stripped = {re.sub(r"[\s\-\u2010-\u2015]+", "", v) for v in variant_list}
            if len(stripped) == 1:
                gate.warn(cat, "TEXT-VARIANT",
                          f"{fieldname} 에 대시/공백만 다른 동일 표기가 섞여 있음",
                          " / ".join(variant_list), summary=" / ".join(variant_list))
            else:
                gate.error(cat, "MACRON-MIXED",
                           f"{fieldname} 에 장음 표기가 다른 동일 표기가 섞여 있음",
                           " / ".join(variant_list), summary=" / ".join(variant_list))
    all_values = set()
    for fieldname in ("city", "org", "venue", "title"):
        for e in idx.events:
            v = e.get(fieldname)
            if isinstance(v, str):
                all_values.add(v.strip())
    for a, b in MACRON_PAIRS:
        if a in all_values and b in all_values:
            gate.error(cat, "MACRON-PAIR", f"장음 표기 혼재: '{a}' 와 '{b}' 가 함께 쓰임",
                       f"{a} / {b}", summary=f"{a} / {b}")

    # 4-6 허용 목록 이탈
    for ind in idx.industries:
        if not re.fullmatch(r"[a-z][a-z0-9-]*", ind):
            gate.warn(cat, "IND-NAMING", "industry 값이 영문 소문자 슬러그 형식이 아님", ind, summary=ind)
    for dirname, (city, ind) in idx.category_map.items():
        if ind and ind not in idx.industries:
            gate.error(cat, "IND-UNKNOWN", "카테고리 폴더가 데이터에 없는 industry 를 가리킴", dirname, summary=dirname)
        if city and city not in idx.cities:
            gate.error(cat, "CITY-UNKNOWN", "카테고리 폴더가 데이터에 없는 도시를 가리킴", dirname, summary=dirname)
    for t in idx.types:
        if t not in KNOWN_TYPES:
            gate.warn(cat, "TYPE-UNKNOWN", "카드 분류기가 모르는 type 값(카드에 유형 태그가 붙지 않음)",
                      t, summary=t)

    # 산업 라벨/색상 맵(INDUSTRIES)과 데이터 industry 값 대조
    label_keys = extract_js_object_keys(site.index_html, "INDUSTRIES")
    if label_keys is None:
        gate.info(cat, "IND-MAP-ABSENT", "index.html 에 INDUSTRIES 라벨 맵이 없음(라벨을 다른 방식으로 뽑는 빌드)", "index.html")
    else:
        key_set = set(label_keys)
        missing = [i for i in idx.industries if i not in key_set]
        for ind in missing:
            n = sum(1 for e in idx.events if e.get("industry") == ind)
            gate.error(cat, "IND-LABEL-MISSING",
                       "INDUSTRIES 라벨/색상 맵에 없는 industry 값(카드 라벨이 원시 id 로 나오고 산업 필터에서 빠짐)",
                       ind, summary=f"{ind} · {n}건", events=n)
        visible = [k for k in label_keys if k in {e.get("industry") for e in idx.events}]
        gate.info(cat, "IND-FILTER-VISIBLE",
                  f"산업 필터에 노출되는 산업 {len(visible)}개 / 데이터 산업 {len(idx.industries)}개"
                  + (f" (누락: {', '.join(missing[:5])}…)" if len(missing) > 5 else
                     (f" (누락: {', '.join(missing)})" if missing else "")), "index.html")
    for c in idx.cities:
        if fold_text(c) in {"fiji", "melbourne", "sydney", "london", "singapore"}:
            gate.info(cat, "CITY-OUTSIDE-NZ",
                      "뉴질랜드 밖에서 열리는 이벤트의 도시(해외 개최 — 의도된 값인지 확인)", c, summary=c)

    # 산업 트랙(TRACKS): 모든 industry 가 정확히 한 트랙에 들어야 트랙 필터가 산업을 빠뜨리지 않는다.
    tracks = extract_js_tracks(site.index_html)
    if tracks is None:
        gate.info(cat, "IND-TRACK-ABSENT", "index.html 에 TRACKS 산업 트랙 정의가 없음", "index.html")
    else:
        in_tracks: Dict[str, List[str]] = collections.defaultdict(list)
        for tname, keys in tracks.items():
            for k in keys:
                in_tracks[k].append(tname)
        for k, tnames in sorted(in_tracks.items()):
            if len(tnames) > 1:
                gate.error(cat, "IND-TRACK-DUP",
                           "같은 industry 가 둘 이상의 트랙에 들어감(트랙 건수 합계가 전체와 어긋남)",
                           f"{k} → {', '.join(tnames)}", summary=f"{k} → {', '.join(tnames)}")
        known = set(label_keys or [])
        for k in sorted(set(idx.industries) - set(in_tracks)):
            n = sum(1 for e in idx.events if e.get("industry") == k)
            gate.error(cat, "IND-TRACK-MISSING",
                       "어느 트랙에도 속하지 않는 industry 값(트랙 필터에서 빠짐)",
                       k, summary=f"{k} · {n}건", events=n)
        for k in sorted(set(in_tracks) - known):
            gate.warn(cat, "IND-TRACK-STALE",
                      "TRACKS 가 가리키는 industry 키가 INDUSTRIES 맵에 없음(오래된 트랙 키)",
                      f"{k} → {', '.join(in_tracks[k])}", summary=f"{k} → {', '.join(in_tracks[k])}")
        gate.info(cat, "IND-TRACK-COVERAGE",
                  f"산업 트랙 {len(tracks)}개가 산업 {len(in_tracks)}개를 덮음 / 데이터 산업 {len(idx.industries)}개",
                  "index.html")

    # 4-6b 산업 분류 의미 검증 (2026-12-21, nzpe_taxonomy.py 와 함께)
    #   - INDUSTRIES 라벨이 정식 라벨과 다르거나 모르는 산업 키가 들어온 경우
    #   - 비정규 슬러그·별칭(PR, Tourism 등)이 그대로 들어온 경우
    #   - 제목·기관명 신호 또는 같은 기관 다수 산업과 어긋나는 분류(IND-MISMATCH / IND-ORG-OUTLIER)
    #   - 기관이 직접 확인해 확정한 산업을 덮어쓴 경우(IND-CONFIRMED-CHANGED, 오류)
    if TAXONOMY_INDUSTRY_LABELS:
        js_labels = extract_js_industry_labels(site.index_html)
        if js_labels is not None:
            for ind, canonical in TAXONOMY_INDUSTRY_LABELS.items():
                if ind in js_labels and js_labels[ind] != canonical:
                    gate.warn(cat, "IND-LABEL-DRIFT",
                              "INDUSTRIES 라벨이 정식 산업 라벨(nzpe_taxonomy)과 다름",
                              f"{ind}: {js_labels[ind]!r} != {canonical!r}",
                              summary=f"{ind}: {js_labels[ind]!r} != {canonical!r}")
            for ind in sorted(set(js_labels) - set(TAXONOMY_INDUSTRY_LABELS)):
                gate.warn(cat, "IND-LABEL-UNKNOWN",
                          "정식 산업 목록(nzpe_taxonomy)에 없는 INDUSTRIES 키",
                          ind, summary=ind)
        if taxonomy_alias_problems is not None:
            for a in taxonomy_alias_problems(idx.events):
                label = f"{a.get('org')} · {a.get('title')}"
                if a.get("suggested"):
                    gate.warn(cat, "IND-ALIAS",
                              "정규 슬러그 대신 별칭·비정규 표기가 쓰임",
                              f"{a.get('value')!r} → {a.get('suggested')!r} · {label}",
                              summary=f"{a.get('value')!r} → {a.get('suggested')!r} · {label}")
                else:
                    gate.warn(cat, "IND-UNKNOWN-NAME",
                              "정식 산업 목록에 없는 industry 값",
                              f"{a.get('value')!r} · {label}", summary=f"{a.get('value')!r} · {label}")
        if taxonomy_classify_events is not None:
            for s in taxonomy_classify_events(idx.events):
                detail = f"{s['org']} · {s['title']} ({s['from']} → {s['to']})"
                if s["code"] == "IND-CONFIRMED":
                    gate.error(cat, "IND-CONFIRMED-CHANGED",
                               "기관이 직접 확인해 확정한 산업을 데이터가 덮어씀(ORG_CONFIRMED)",
                               f"{detail} — {s['reason']}", summary=f"{s['org']} → {s['to']}")
                elif s["code"] == "IND-OUTLIER":
                    gate.info(cat, "IND-ORG-OUTLIER",
                              "같은 기관의 다수 산업과 다르고 제목·유형이 자기 산업을 뒷받침하지 않음(검토 항목)",
                              f"{detail} — {s['reason']}", summary=f"{s['org']} {s['from']} → {s['to']}")
                else:
                    gate.warn(cat, "IND-MISMATCH",
                              "행사 제목·기관명 신호와 산업 분류가 어긋남",
                              f"{detail} — {s['reason']}",
                              summary=f"{s['date']} · {s['org']} {s['from']} → {s['to']}")
        gate.info(cat, "IND-TAXONOMY",
                  f"산업 분류 규칙 nzpe_taxonomy {TAXONOMY_VERSION} 적용: 산업 {len(TAXONOMY_INDUSTRY_LABELS)}개 · "
                  f"제목 신호 {len(TAXONOMY_TITLE_SIGNALS)} · 기관명 신호 {len(TAXONOMY_ORG_SIGNALS)} · "
                  f"기관 확정 {len(TAXONOMY_ORG_CONFIRMED)}", "index.html")

    # 4-7 기관명 표기 흔들림
    org_groups: Dict[str, List[str]] = collections.defaultdict(list)
    for o in idx.orgs:
        org_groups[re.sub(r"[^a-z0-9]+", "", fold_text(o))].append(o)
    for key, variants in org_groups.items():
        if len(variants) > 1:
            gate.warn(cat, "ORG-VARIANT", "같은 기관으로 보이는 이름이 여러 표기로 나뉨",
                      " / ".join(sorted(variants)), summary=" / ".join(sorted(variants)))
    for o in idx.orgs:
        if KOREAN_RE.search(o) or "(" in o and KOREAN_RE.search(o):
            gate.warn(cat, "ORG-EDITORIAL-NOTE",
                      "기관명에 편집용 메모(한국어 주석)가 섞여 있음", o, summary=o)

    # 4-8 텍스트 위생
    for e in idx.events:
        title = e.get("title") or ""
        problems = []
        if title != title.strip():
            problems.append("앞뒤 공백")
        if "  " in title:
            problems.append("연속 공백")
        if any(h in title for h in MOJIBAKE_HINTS):
            problems.append("깨진 문자(모지바케)")
        if re.search(r"&(amp|quot|lt|gt|#\d+);", title):
            problems.append("HTML 엔티티가 그대로 저장됨")
        if "\ufffd" in title:
            problems.append("치환 문자(U+FFFD)")
        if problems:
            gate.warn(cat, "TEXT-HYGIENE", "제목 문자열 위생 문제: " + ", ".join(problems),
                      title, summary=title)


# ---------------------------------------------------------------------------
# [5] claims & SEO
# ---------------------------------------------------------------------------

def check_claims(site: Site, idx: Index, gate: Gate, opts: argparse.Namespace) -> None:
    cat = "claims"
    total = len(idx.events)
    org_total = len(idx.orgs)

    def claims_in(page: str, text: str, pattern: str, expected: int, what: str,
                  code: str, severity: str = "error") -> None:
        reported = False
        for m in re.finditer(pattern, text, re.I):
            raw = m.group(1).replace(",", "")
            try:
                claimed = int(raw)
            except ValueError:
                continue
            if 1900 <= claimed <= 2100 and len(raw) == 4:
                continue                      # 연도 표기는 건수 주장이 아니다
            if claimed == expected or reported:
                continue
            reported = True
            gate.add(cat, severity, code,
                     f"{what} 표기가 실제와 다름 (표기 {claimed} vs 실제 {expected})",
                     f"{page}: {squash(m.group(0))[:120]}",
                     summary=f"{page} · {claimed} vs {expected}",
                     claimed=claimed, actual=expected, page=page)

    idx_html = site.index_html
    claims_in("index.html", idx_html, r"(?<![\d.,])([\d,]+)\s+listings?\b", total, "listings", "CLAIM-COUNT")
    claims_in("index.html", idx_html, r"(?<![\d.,])([\d,]+)\s+events?\b", total, "events", "CLAIM-COUNT", "warning")
    claims_in("index.html", idx_html, r"from\s+(?<![\d.,])([\d,]+)\s+organisations?\b", org_total,
              "organisations", "CLAIM-ORG")

    ev_page = site.pages.get("events/index.html")
    if ev_page:
        claims_in("events/index.html", ev_page.text, r"(?<![\d.,])([\d,]+)\s+professional", total,
                  "이벤트 수", "CLAIM-COUNT")
        lis = len(re.findall(r"<li>", ev_page.text))
        links = re.findall(r'href="/events/([^"/]+)/"', ev_page.text)
        if links and len(links) != total:
            gate.error(cat, "CLAIM-LIST-COUNT",
                       f"events/index.html 목록 링크 수({len(links)})가 실제 이벤트 수({total})와 다름",
                       "events/index.html", claimed=len(links), actual=total)
        if site.event_dirs:
            missing = sorted(set(site.event_dirs) - set(links))
            extra = sorted(set(links) - set(site.event_dirs))
            if missing:
                gate.error(cat, "CLAIM-LIST-MISSING",
                           f"events/index.html 에 없는 이벤트 페이지 {len(missing)}건",
                           ", ".join(missing[:5]), count=len(missing))
            if extra:
                gate.error(cat, "CLAIM-LIST-EXTRA",
                           f"events/index.html 이 가리키는 페이지 중 존재하지 않는 것 {len(extra)}건",
                           ", ".join(extra[:5]), count=len(extra))
        gate.info(cat, "INFO-LIST-COUNT",
                  f"events/index.html 목록 항목 {lis}개 · 이벤트 링크 {len(links)}개", "events/index.html")

    for dirname, rel in site.category_dirs.items():
        city, ind = idx.category_map.get(dirname, (None, None))
        page = site.pages.get(rel)
        if not page:
            continue
        text = page.text
        if not city:
            gate.warn(cat, "CLAIM-CAT-UNMAPPED", "카테고리 폴더를 데이터와 매핑하지 못함", dirname)
            continue
        if ind:
            expected = idx.ci_counts.get((city, ind), 0)
            claims_in(rel, text, r"(?<![\d.,])([\d,]+)\s+[a-z &/-]*events? in\s+" + re.escape(city),
                      expected, f"{city} {ind} 이벤트 수", "CLAIM-CAT-COUNT")
        else:
            expected = idx.city_counts.get(city, 0)
            claims_in(rel, text, r"(?<![\d.,])([\d,]+)\s+events? in\s+" + re.escape(city),
                      expected, f"{city} 이벤트 수", "CLAIM-CAT-COUNT")
            claims_in(rel, text, r"from\s+(?<![\d.,])([\d,]+)\s+organisations?\b",
                      len(idx.city_orgs.get(city, set())), f"{city} 기관 수", "CLAIM-CAT-ORG")
        listed = len(re.findall(r'href="/events/[^"]+"', text))
        if listed != expected:
            gate.error(cat, "CLAIM-CAT-LIST",
                       f"{rel} 에 나열된 이벤트 링크 수({listed})가 실제({expected})와 다름",
                       rel, claimed=listed, actual=expected)

    # SEO 태그
    def seo_check(rel: str, text: str, expect_path: Optional[str]) -> None:
        canon = re.search(r'<link[^>]+rel="canonical"[^>]*href="([^"]+)"', text, re.I)
        og_title = re.search(r'property="og:title"', text)
        og_desc = re.search(r'property="og:description"', text)
        og_type = re.search(r'property="og:type"', text)
        og_url = re.search(r'property="og:url"\s+content="([^"]+)"', text)
        title = re.search(r"<title>(.*?)</title>", text, re.S)
        desc = re.search(r'name="description"\s+content="([^"]*)"', text)
        if not title or not title.group(1).strip():
            gate.error(cat, "SEO-NO-TITLE", "<title> 이 없음", rel)
        else:
            t = title.group(1).strip()
            if re.search(r"\b(undefined|null)\b", t):
                gate.error(cat, "SEO-BAD-TITLE", "<title> 에 undefined/null 이 들어감", f"{rel}: {t}")
            if len(t) > 70:
                gate.warn(cat, "SEO-TITLE-LONG", f"<title> 이 {len(t)}자(권장 70자 이하)", f"{rel}: {t[:80]}")
        if not desc:
            gate.warn(cat, "SEO-NO-DESCRIPTION", "meta description 이 없음", rel)
        if not canon:
            gate.error(cat, "SEO-NO-CANONICAL", "canonical 링크가 없음", rel)
        elif expect_path is not None and expect_path:
            href = canon.group(1)
            if expect_path not in href:
                gate.error(cat, "SEO-CANONICAL-MISMATCH", "canonical 이 현재 페이지 경로와 다름",
                           f"{rel} → {href}", summary=f"{rel} → {href}")
        if not (og_title and og_desc and og_type):
            gate.warn(cat, "SEO-OG-PARTIAL", "OG 태그 일부 누락", rel)
        if not og_url:
            gate.warn(cat, "SEO-OG-URL", "og:url 누락", rel)
        elif canon and og_url.group(1).rstrip("/") != canon.group(1).rstrip("/"):
            gate.warn(cat, "SEO-OG-URL-MISMATCH", "og:url 과 canonical 이 다름",
                      f"{rel}: {og_url.group(1)} vs {canon.group(1)}")

    seo_check("index.html", site.index_html, "")
    if "events/index.html" in site.pages:
        seo_check("events/index.html", site.pages["events/index.html"].text, "/events")
    for dirname, rel in site.category_dirs.items():
        seo_check(rel, site.pages[rel].text, "/" + dirname)
    for static in ("about", "privacy", "terms", "disclaimer", "submit", "free-events", "guides", "faq"):
        rel = f"{static}/index.html"
        if rel in site.pages:
            seo_check(rel, site.pages[rel].text, "/" + static)
    # 가이드 기사(guides/<slug>/)와 FAQ: canonical·SEO 태그와 임시 표기 규칙
    guide_pages = sorted(rel for rel in site.pages if rel.startswith("guides/") and rel.endswith("/index.html"))
    for rel in guide_pages:
        seo_check(rel, site.pages[rel].text, "/" + rel[:-len("index.html")].rstrip("/"))
    for rel in guide_pages + (["faq/index.html"] if "faq/index.html" in site.pages else []):
        text = site.pages[rel].text
        if "\u2014" in text:
            gate.error(cat, "COPY-EMDASH", "가이드·FAQ 본문에 em dash(—)가 있음", rel,
                       summary=f"{rel} · em dash {text.count(chr(0x2014))}곳")
        if not re.search(r"<h1[^>]*>", text):
            gate.error(cat, "COPY-NO-H1", "가이드·FAQ 페이지에 <h1> 이 없음", rel)

    # 이벤트 페이지 제목·canonical·중복 제목
    page_titles: Dict[str, List[str]] = collections.defaultdict(list)
    for slug, rel in site.event_dirs.items():
        page = site.pages.get(rel)
        if not page:
            continue
        t = re.search(r"<title>(.*?)</title>", page.text, re.S)
        if not t or not t.group(1).strip():
            gate.error(cat, "SEO-NO-TITLE", "이벤트 페이지에 <title> 이 없음", f"events/{slug}/")
        else:
            page_titles[squash(html_mod.unescape(t.group(1)))].append(slug)
        if not re.search(r'rel="canonical"', page.text):
            gate.error(cat, "SEO-NO-CANONICAL", "이벤트 페이지에 canonical 이 없음", f"events/{slug}/")
    for title_text, slugs in page_titles.items():
        if len(slugs) > 1:
            gate.warn(cat, "SEO-DUP-TITLE", f"이벤트 페이지 {len(slugs)}개의 <title> 이 동일함",
                      title_text, summary=f"{title_text} · {', '.join(sorted(slugs))}")

    # sitemap
    if site.sitemap:
        locs = [u for u, _ in site.sitemap]
        lastmods = [lm for _, lm in site.sitemap if lm]
        hosts = collections.Counter()
        for u in locs:
            m = re.match(r"https?://([^/]+)", u)
            if m:
                hosts[m.group(1)] += 1
        if len(hosts) > 1:
            gate.warn(cat, "SEO-SITEMAP-HOSTS", f"sitemap 에 여러 호스트가 섞여 있음: {dict(hosts)}", "sitemap.xml")
        if any(u.startswith("http://") for u in locs):
            gate.error(cat, "SEO-SITEMAP-HTTP", "sitemap 에 http:// URL 이 있음", "sitemap.xml")
        if len(locs) != len(set(locs)):
            gate.warn(cat, "SEO-SITEMAP-DUP", "sitemap 에 중복 URL 이 있음", "sitemap.xml")

        base = ("https://" + next(iter(hosts))) if hosts else "https://www.nzproevents.co.nz"
        base = base.rstrip("/")
        expected = {base + "/", base + "/events/"}
        expected |= {f"{base}/events/{s}/" for s in site.event_dirs}
        expected |= {f"{base}/{d}/" for d in site.category_dirs}
        # 사이트 정보 페이지(있는 경우에만)
        for static in ("about", "privacy", "terms", "disclaimer", "submit", "free-events", "guides", "faq"):
            if (Path(site.root) / static / "index.html").is_file():
                expected.add(f"{base}/{static}/")
        # 가이드 기사 페이지(guides/<slug>/)
        gdir = Path(site.root) / "guides"
        if gdir.is_dir():
            for child in sorted(gdir.iterdir()):
                if child.is_dir() and (child / "index.html").is_file():
                    expected.add(f"{base}/guides/{child.name}/")
        loc_set = {u.rstrip("/") + "/" for u in locs}
        exp_set = {u.rstrip("/") + "/" for u in expected}
        missing = [u for u in expected if u.rstrip("/") + "/" not in loc_set]
        extra = [u for u in loc_set if u not in exp_set]
        if missing:
            gate.error(cat, "SEO-SITEMAP-MISSING", f"sitemap 에 빠진 페이지 {len(missing)}건",
                       missing[0], summary=f"{len(missing)}건 · 예: {missing[0]}", count=len(missing))
        if extra:
            gate.warn(cat, "SEO-SITEMAP-EXTRA", f"sitemap 에만 있는 URL {len(extra)}건",
                      extra[0], summary=f"{len(extra)}건 · 예: {extra[0]}", count=len(extra))

        parsed = [parse_date(lm[:10]) for lm in lastmods]
        good = [p for p in parsed if p]
        if good:
            uniq = sorted({p.isoformat() for p in good})
            newest_lm = max(good)
            if len(uniq) == 1 and len(lastmods) > 3 and site.build_date and good[0] != site.build_date:
                gate.warn(cat, "SEO-LASTMOD-FROZEN", f"sitemap 의 모든 lastmod 가 {uniq[0]} 하나로 고정됨",
                          "sitemap.xml", summary=f"전체 lastmod={uniq[0]}")
            if site.build_date and newest_lm < site.build_date:
                gate.warn(cat, "SEO-LASTMOD-STALE",
                          f"sitemap lastmod({newest_lm})가 최신 빌드 파일 날짜({site.build_date})보다 과거",
                          "sitemap.xml", summary=f"lastmod {newest_lm} < build {site.build_date}")
            if (opts.as_of - newest_lm).days > opts.sitemap_stale_days:
                gate.warn(cat, "SEO-LASTMOD-OLD",
                          f"sitemap lastmod({newest_lm})가 {opts.sitemap_stale_days}일 넘게 갱신되지 않음",
                          "sitemap.xml")
        if len(good) != len(lastmods):
            gate.warn(cat, "SEO-LASTMOD-FORMAT", "sitemap lastmod 형식이 YYYY-MM-DD 가 아닌 항목이 있음", "sitemap.xml")

    # manifest
    m = re.search(r'rel="manifest"[^>]*href="data:application/json;base64,([^"]+)"', site.index_html)
    if m:
        manifest = None
        try:
            manifest = json.loads(base64.b64decode(m.group(1)).decode("utf-8"))
        except Exception:
            gate.warn(cat, "SEO-MANIFEST-PARSE", "manifest(base64) 디코딩 실패", "index.html")
        if manifest:
            desc = manifest.get("description") or ""
            meta = re.search(r'name="description"\s+content="([^"]*)"', site.index_html)
            if meta:
                y1 = set(re.findall(r"(20\d{2})", desc))
                y2 = set(re.findall(r"(20\d{2})", meta.group(1)))
                if y1 and y2 and y1 != y2:
                    gate.warn(cat, "CLAIM-MANIFEST-YEAR", "manifest 설명의 연도가 meta description 과 다름",
                              f"manifest={desc!r} vs meta={meta.group(1)!r}",
                              summary=f"manifest {sorted(y1)} vs meta {sorted(y2)}")
                months = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
                m1 = re.findall(months, desc)
                m2 = re.findall(months, meta.group(1))
                if m1 and m2 and m1 != m2:
                    gate.warn(cat, "CLAIM-MANIFEST-RANGE", "manifest 설명의 기간 표기가 meta description 과 다름",
                              f"manifest={desc!r} vs meta={meta.group(1)!r}",
                              summary=f"manifest {m1} vs meta {m2}")
            for icon in manifest.get("icons") or []:
                src = icon.get("src") or ""
                if not src or src.startswith("data:"):
                    continue
                if not os.path.isfile(os.path.join(site.root, src.lstrip("./"))):
                    gate.error(cat, "SEO-MANIFEST-ICON", f"manifest 가 참조하는 아이콘 파일이 없음: {src}",
                               src, summary=src)
            for key in ("start_url", "scope"):
                v = manifest.get(key)
                if v and (v.startswith("..") or v.startswith("/")):
                    gate.warn(cat, "SEO-MANIFEST-PATH", f"manifest {key} 가 사이트 루트 밖/절대경로({v})를 가리킴",
                              f"{key}={v}")

    robots = os.path.join(site.root, "robots.txt")
    if os.path.isfile(robots):
        if site.sitemap and "sitemap" not in read_text(robots).lower():
            gate.warn(cat, "SEO-ROBOTS-NO-SITEMAP", "robots.txt 에 Sitemap 지시가 없음", "robots.txt")
    else:
        gate.warn(cat, "SEO-NO-ROBOTS", "robots.txt 가 없음", "robots.txt")


# ---------------------------------------------------------------------------
# [6] URLs / links
# ---------------------------------------------------------------------------

def check_urls(site: Site, idx: Index, gate: Gate, opts: argparse.Namespace) -> None:
    cat = "urls"
    from urllib.parse import urlparse, parse_qs

    for e in idx.events:
        title = e.get("title") or ""
        url = e.get("url")
        if not isinstance(url, str) or not url.strip():
            gate.error(cat, "URL-EMPTY", "URL 이 비어 있음", title, summary=title)
            continue
        u = url.strip()
        if u != url:
            gate.warn(cat, "URL-WHITESPACE", "URL 앞뒤에 공백이 있음", u, summary=u)
        if re.search(r"\s", u):
            gate.error(cat, "URL-SPACE", "URL 안에 공백이 있음", u, summary=u)
        pu = urlparse(u)
        if not pu.scheme:
            gate.error(cat, "URL-NO-SCHEME", "URL 에 스킴(http/https)이 없음", u, summary=u)
            continue
        if pu.scheme != "https":
            gate.error(cat, "URL-NOT-HTTPS", f"HTTPS 가 아닌 URL({pu.scheme}://)", u, summary=u)
        host = (pu.netloc or "").lower()
        if not host:
            gate.error(cat, "URL-NO-HOST", "URL 에 호스트가 없음", u, summary=u)
            continue
        if host not in HOST_ALLOWLIST and STAGING_HOST_RE.search(host):
            gate.error(cat, "URL-STAGING", f"스테이징/테스트 도메인으로 보이는 호스트: {host}", u, summary=u)
        if re.search(r"\b(localhost|127\.0\.0\.1)\b", u):
            gate.error(cat, "URL-LOCALHOST", "localhost 를 가리키는 URL", u, summary=u)
        if pu.query:
            params = {k.lower() for k in parse_qs(pu.query, keep_blank_values=True)}
            tracked = sorted(params & TRACKING_PARAMS)
            if tracked:
                gate.warn(cat, "URL-TRACKING", f"추적 파라미터가 붙은 URL: {', '.join(tracked)}",
                          u, summary=f"{u} · {', '.join(tracked)}")
        if pu.fragment:
            gate.info(cat, "URL-FRAGMENT", "외부 URL 에 앵커(#)가 붙어 있음", u)
        if ".." in host or host.startswith(".") or host.endswith("."):
            gate.error(cat, "URL-HOST-FORMAT", "호스트 형식이 이상함", u, summary=u)

    # 내부 링크 무결성
    root = site.root
    broken: collections.Counter = collections.Counter()
    examples: Dict[str, str] = {}
    anchors = 0
    for rel, page in site.pages.items():
        for m in re.finditer(r'href="([^"]+)"', page.text):
            href = m.group(1).strip()
            if not href or href.startswith(("http://", "https://", "mailto:", "tel:", "data:", "javascript:", "#")):
                if href.startswith("#") and len(href) > 1:
                    ids = set(re.findall(r'id="([^"]+)"', page.text))
                    if href[1:] not in ids:
                        broken[href] += 1
                        examples.setdefault(href, rel)
                continue
            if CSS_OR_JS_HREF.search(href):
                continue
            path = href.split("#", 1)[0].split("?", 1)[0]
            frag = href.split("#", 1)[1] if "#" in href else None
            if path:
                if path.startswith("/"):
                    target = os.path.normpath(os.path.join(root, path.lstrip("/")))
                else:
                    target = os.path.normpath(os.path.join(os.path.dirname(os.path.join(root, rel)), path))
                if path.endswith("/") or os.path.isdir(target):
                    target = os.path.join(target, "index.html")
                if not os.path.isfile(target):
                    broken[href] += 1
                    examples.setdefault(href, rel)
            elif frag:
                anchors += 1
                ids = set(re.findall(r'id="([^"]+)"', page.text))
                if frag not in ids and frag != "top":
                    broken["#" + frag] += 1
                    examples.setdefault("#" + frag, rel)
    for href, n in broken.most_common():
        gate.error(cat, "LINK-BROKEN", f"존재하지 않는 내부 링크({n}곳에서 참조)",
                   href, summary=f"{href} (예: {examples[href]})", count=n)
    if anchors:
        gate.info(cat, "LINK-ANCHORS", f"페이지 내 앵커 {anchors}개 확인", "html")

    if opts.check_links:
        import urllib.error
        import urllib.request
        urls = sorted({e.get("url") for e in idx.events if isinstance(e.get("url"), str)})
        for u in urls[: opts.link_limit]:
            req = urllib.request.Request(u, method="HEAD",
                                         headers={"User-Agent": "Mozilla/5.0 (nzpe-quality-gate)"})
            try:
                with urllib.request.urlopen(req, timeout=8) as resp:
                    if resp.status >= 400:
                        gate.warn(cat, "URL-STATUS", f"외부 URL 응답 {resp.status}", u, summary=u)
            except urllib.error.HTTPError as ex:
                if ex.code in (403, 405, 406, 429):
                    gate.info(cat, "URL-STATUS-BLOCKED", f"외부 URL 이 봇을 차단({ex.code})", u)
                else:
                    gate.warn(cat, "URL-STATUS", f"외부 URL 응답 {ex.code}", u, summary=u)
            except Exception as ex:  # noqa: BLE001
                gate.info(cat, "URL-UNREACHABLE", f"외부 URL 연결 실패({type(ex).__name__})", u)


# ---------------------------------------------------------------------------
# [7] static pages
# ---------------------------------------------------------------------------

def assign_slugs(site: Site, idx: Index) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """events/<slug> 폴더와 이벤트를 1:1로 배정한다. (slug→event, 미배정 slug 목록)"""
    pairs: List[Tuple[float, str, int]] = []
    events_by_id = {id(e): e for e in idx.events}
    for slug in site.event_dirs:
        m = re.search(r"-(20\d{2}-\d{2}-\d{2})(?:-\d+)?$", slug)
        if not m:
            continue
        date = m.group(1)
        body = slug[: m.start()]
        for e in idx.by_date.get(date, []):
            cand = ascii_slug(e.get("title") or "")[:70].strip("-")
            ratio = difflib.SequenceMatcher(None, body, cand).ratio()
            if body and cand.startswith(body[: min(len(body), 40)]):
                ratio = max(ratio, 0.95)
            if ratio >= 0.45:
                pairs.append((ratio, slug, id(e)))
    pairs.sort(key=lambda p: -p[0])
    used_slugs: set = set()
    used_events: set = set()
    mapping: Dict[str, Dict[str, Any]] = {}
    for ratio, slug, ev_id in pairs:
        if slug in used_slugs or ev_id in used_events:
            continue
        used_slugs.add(slug)
        used_events.add(ev_id)
        mapping[slug] = events_by_id[ev_id]
    unmatched = [s for s in site.event_dirs if s not in mapping]
    return mapping, unmatched


def check_static(site: Site, idx: Index, gate: Gate, opts: argparse.Namespace) -> None:
    cat = "static"
    total = len(idx.events)

    mapping, unmatched = assign_slugs(site, idx)
    idx.slug_event = mapping
    idx.event_slug = {id(e): s for s, e in mapping.items()}

    if site.event_dirs:
        if len(site.event_dirs) != total:
            gate.error(cat, "STATIC-EVENT-COUNT",
                       f"events/ 폴더 수({len(site.event_dirs)})와 이벤트 수({total})가 다름",
                       "events/", dirs=len(site.event_dirs), events=total)
        else:
            gate.info(cat, "STATIC-EVENT-COUNT", f"events/ 폴더 {len(site.event_dirs)}개 = 이벤트 {total}건", "events/")

    for slug in unmatched:
        gate.error(cat, "STATIC-ORPHAN-PAGE", "JSON 에 대응하는 이벤트가 없는 정적 페이지",
                   f"events/{slug}/", summary=f"events/{slug}/")

    for slug, ev in mapping.items():
        rel = site.event_dirs[slug]
        page = site.pages.get(rel)
        if not page:
            continue
        text = page.text
        h1 = re.search(r"<h1[^>]*>(.*?)</h1>", text, re.S)
        if not h1:
            gate.error(cat, "STATIC-NO-H1", "이벤트 페이지에 <h1> 이 없음", f"events/{slug}/")
        else:
            h1_text = strip_tags(h1.group(1))
            ev_title = squash(ev.get("title") or "")
            if fold_text(h1_text) != fold_text(ev_title):
                gate.error(cat, "STATIC-TITLE-MISMATCH", "페이지 제목이 JSON 의 이벤트 제목과 다름",
                           f"events/{slug}/", summary=f"{slug}: {h1_text!r} vs {ev_title!r}")
        canon = re.search(r'rel="canonical"[^>]*href="([^"]+)"', text)
        if canon and f"/events/{slug}/" not in canon.group(1):
            gate.error(cat, "STATIC-CANONICAL", "canonical 이 자기 페이지를 가리키지 않음",
                       f"events/{slug}/ → {canon.group(1)}")
        where = re.search(r"<th>Where</th><td>(.*?)</td>", text, re.S)
        if where:
            where_text = strip_tags(where.group(1))
            hybrid = (ev.get("attendance") or "").lower() == "hybrid"
            if ev.get("online") and not where_text.lower().startswith("online") and not hybrid:
                if ONLINE_WORDS.search(where_text):
                    gate.warn(cat, "STATIC-WHERE-MISMATCH",
                              "online 이벤트인데 페이지 장소가 Online 표기가 아님(하이브리드 문구)",
                              f"events/{slug}/ · {where_text!r}")
                else:
                    gate.error(cat, "STATIC-WHERE-MISMATCH", "online 이벤트인데 페이지 장소가 Online 이 아님",
                               f"events/{slug}/ · {where_text!r}")
            if not ev.get("online") and where_text.lower() == "online":
                gate.error(cat, "STATIC-WHERE-MISMATCH", "오프라인 이벤트인데 페이지 장소가 Online 임",
                           f"events/{slug}/")
        dd = re.search(r"<th>Date</th><td>(.*?)</td>", text, re.S)
        if dd and parse_date(ev.get("date")):
            date_text = strip_tags(dd.group(1))
            expected = parse_date(ev["date"]).strftime("%A %d %B %Y")
            if parse_date(ev.get("end_date")):
                expected = (expected + " – "
                            + parse_date(ev["end_date"]).strftime("%A %d %B %Y"))
            if fold_text(date_text) != fold_text(expected):
                gate.error(cat, "STATIC-DATE-MISMATCH", f"페이지 날짜({date_text})가 JSON({expected})과 다름",
                           f"events/{slug}/")
        org_cell = re.search(r"<th>Organiser</th><td>(.*?)</td>", text, re.S)
        if org_cell and ev.get("org"):
            org_text = strip_tags(org_cell.group(1))
            if fold_text(org_text) != fold_text(ev.get("org") or ""):
                gate.error(cat, "STATIC-ORG-MISMATCH", "페이지 기관명이 JSON 과 다름",
                           f"events/{slug}/", summary=f"{org_text!r} vs {ev.get('org')!r}")
        out = re.search(r'class="btn"[^>]+href="([^"]+)"', text)
        if out and ev.get("url"):
            got, want = html_mod.unescape(out.group(1).strip()), ev["url"].strip()
            if url_key(got) != url_key(want):
                gate.warn(cat, "STATIC-OUTBOUND", "페이지 이동 버튼 URL 이 JSON 과 다름",
                          f"events/{slug}/", summary=f"{got} vs {want}")
        is_free = (ev.get("price_status") == "known"
                   and bool(re.search(r"\bfree\b", str(ev.get("price_text") or ""), re.I)))
        has_free_badge = 'class="freetag"' in text
        if is_free and not has_free_badge:
            gate.error(cat, "STATIC-FREE-BADGE-MISSING",
                       "무료로 확인된 이벤트인데 정적 페이지에 Free 배지가 없음",
                       f"events/{slug}/", summary=f"events/{slug}/")
        elif has_free_badge and not is_free:
            gate.error(cat, "STATIC-FREE-BADGE-EXTRA",
                       "무료로 표시되지 않은 이벤트인데 정적 페이지에 Free 배지가 있음",
                       f"events/{slug}/", summary=f"events/{slug}/")

    if site.event_dirs:
        missing_pages = [e for e in idx.events if id(e) not in idx.event_slug]
        for e in missing_pages:
            gate.error(cat, "STATIC-MISSING-PAGE", "정적 이벤트 페이지가 생성되지 않은 이벤트",
                       f"{e.get('date')} {e.get('title')}", summary=f"{e.get('title')}")

    # 슬러그 충돌(-2)
    by_title: Dict[Tuple[str, str], List[str]] = collections.defaultdict(list)
    for slug in site.event_dirs:
        m = re.search(r"-(20\d{2}-\d{2}-\d{2})(?:-\d+)?$", slug)
        if not m:
            continue
        base = re.sub(r"-+$", "", slug[: m.start()])
        by_title[(base, m.group(1))].append(slug)
    for key, slugs in by_title.items():
        if len(slugs) > 1:
            gate.warn(cat, "STATIC-SLUG-DUP", f"제목·날짜가 같아 -2 등으로 갈라진 페이지 {len(slugs)}개",
                      ", ".join(sorted(slugs)), summary=", ".join(sorted(slugs)))

    # 카테고리 페이지 목록 vs 데이터
    for dirname, rel in site.category_dirs.items():
        page = site.pages.get(rel)
        if not page:
            continue
        city, ind = idx.category_map.get(dirname, (None, None))
        links = re.findall(r'href="/events/([^"/]+)/"', page.text)
        dupes = [s for s, n in collections.Counter(links).items() if n > 1]
        if dupes:
            gate.warn(cat, "STATIC-LINK-DUP", f"{rel} 에 같은 이벤트 링크가 여러 번 나옴",
                      ", ".join(dupes[:5]))
        if not city:
            continue
        want = set()
        for ev in idx.events:
            slug = idx.event_slug.get(id(ev))
            if not slug:
                continue
            if ev.get("city") != city:
                continue
            if ind and ev.get("industry") != ind:
                continue
            want.add(slug)
        got = set(links)
        missing = sorted(want - got)
        if missing:
            gate.error(cat, "STATIC-CAT-LIST-MISSING",
                       f"{rel} 목록에 빠진 이벤트 {len(missing)}건",
                       ", ".join(missing[:5]), count=len(missing),
                       summary=f"{rel} · {len(missing)}건 · 예: {missing[0]}")
        extra = sorted(got - want)
        if extra:
            gate.warn(cat, "STATIC-CAT-LIST-EXTRA",
                      f"{rel} 목록에 이 도시/산업에 속하지 않는 이벤트 {len(extra)}건",
                      ", ".join(extra[:5]), count=len(extra))

    for asset in ("ads.txt", "robots.txt"):
        p = os.path.join(site.root, asset)
        if os.path.isfile(p) and os.path.getsize(p) == 0:
            gate.warn(cat, "STATIC-EMPTY-ASSET", f"{asset} 가 비어 있음", asset)

    # vercel.json 라우팅: 슬래시 정규화(trailingSlash) · 301 리다이렉트 대상 무결성
    vpath = os.path.join(site.root, "vercel.json")
    if os.path.isfile(vpath):
        vcfg: Optional[Dict[str, Any]] = None
        try:
            vcfg = json.loads(read_text(vpath))
        except Exception as ex:  # noqa: BLE001
            gate.error(cat, "ROUTE-PARSE", f"vercel.json 을 해석하지 못함({type(ex).__name__})", "vercel.json")
        if isinstance(vcfg, dict):
            if vcfg.get("trailingSlash") is not True:
                gate.warn(cat, "ROUTE-TRAILING-SLASH",
                          "vercel.json 에 trailingSlash: true 가 없음(슬래시 없는 URL 이 200 으로 열려 색인 중복)",
                          "vercel.json")
            redirects = vcfg.get("redirects") or []
            bad_targets: List[str] = []
            shadowed: List[str] = []
            for r in redirects:
                if not isinstance(r, dict):
                    continue
                src = str(r.get("source") or "")
                dst = str(r.get("destination") or "")
                if dst.startswith("/"):
                    clean = dst.split("#", 1)[0].split("?", 1)[0]
                    tgt = os.path.normpath(os.path.join(site.root, clean.lstrip("/")))
                    if clean.endswith("/"):
                        tgt = os.path.join(tgt, "index.html")
                    if not os.path.isfile(tgt):
                        bad_targets.append(f"{src} → {dst}")
                s = src.strip("/")
                if s and not any(ch in s for ch in "()*:?+[]"):
                    p = os.path.join(site.root, s)
                    if os.path.isdir(p) or os.path.isfile(p):
                        shadowed.append(src)
            if bad_targets:
                gate.error(cat, "ROUTE-REDIRECT-TARGET",
                           f"301 목적지가 사이트에 없는 리다이렉트 {len(bad_targets)}건",
                           bad_targets[0], summary=bad_targets[0], count=len(bad_targets))
            if shadowed:
                gate.warn(cat, "ROUTE-REDIRECT-SHADOW",
                          f"실제 페이지/파일과 같은 주소를 가리키는 리다이렉트 {len(shadowed)}건",
                          shadowed[0], summary=shadowed[0], count=len(shadowed))
            gate.info(cat, "ROUTE-REDIRECTS",
                      f"vercel.json 리다이렉트 {len(redirects)}개 · trailingSlash={vcfg.get('trailingSlash')!r}",
                      "vercel.json")


# ---------------------------------------------------------------------------
# 리포트
# ---------------------------------------------------------------------------

def build_report(site: Optional[Site], idx: Optional[Index], gate: Gate, opts: argparse.Namespace) -> Dict[str, Any]:
    return {
        "gate": GATE_NAME,
        "version": VERSION,
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "site_root": os.path.abspath(site.root) if site else opts.site,
        "events_source": site.events_source if site else None,
        "build_date": site.build_date.isoformat() if site and site.build_date else None,
        "calendar_year": idx.year if idx else opts.year,
        "counts": {
            "events": len(idx.events) if idx else 0,
            "organisations": len(idx.orgs) if idx else 0,
            "event_pages": len(site.event_dirs) if site else 0,
            "category_pages": len(site.category_dirs) if site else 0,
            "html_files": len(site.html_files) if site else 0,
            "sitemap_urls": len(site.sitemap) if site else 0,
        },
        "totals": {
            "error": len(gate.errors()),
            "warning": len(gate.warnings()),
            "info": len([f for f in gate.findings if f.severity == "info"]),
        },
        "by_category": gate.by_category(),
        "checks": gate.code_summary(),
        "result": "FAIL" if gate.errors() else ("PASS_WITH_WARNINGS" if gate.warnings() else "PASS"),
    }


def write_markdown(site: Optional[Site], idx: Optional[Index], gate: Gate, opts: argparse.Namespace,
                   report: Dict[str, Any], path: str) -> None:
    L: List[str] = []
    c, t = report["counts"], report["totals"]
    L.append("# NZ Pro Events 전수 품질 검증 결과")
    L.append("")
    L.append(f"- 실행: `python3 scripts/nzpe_quality_gate.py {opts.site}`")
    L.append(f"- 게이트 버전: {VERSION} · 생성 시각: {report['generated_at']}")
    L.append(f"- 검사 대상: `{report['site_root']}` · 데이터 출처: {report['events_source']}")
    if report.get("build_date"):
        L.append(f"- 빌드 파일 최신 날짜: {report['build_date']}")
    L.append(f"- 캘린더 연도: {report['calendar_year']}")
    L.append("")
    verdict = "❌ FAIL" if t["error"] else ("⚠️ PASS (경고 있음)" if t["warning"] else "✅ PASS")
    L.append(f"## 판정: {verdict}")
    L.append("")
    L.append("| 구분 | 건수 |")
    L.append("|---|---:|")
    L.append(f"| 오류(Hard Fail) | {t['error']} |")
    L.append(f"| 경고(Warning) | {t['warning']} |")
    L.append(f"| 참고(Info) | {t['info']} |")
    L.append("")
    L.append("| 이벤트 | 기관 | 이벤트 페이지 | 카테고리 페이지 | HTML | sitemap URL |")
    L.append("|---:|---:|---:|---:|---:|---:|")
    L.append(f"| {c['events']} | {c['organisations']} | {c['event_pages']} | {c['category_pages']} | {c['html_files']} | {c['sitemap_urls']} |")
    L.append("")
    L.append("### 범주별 집계")
    L.append("")
    L.append("| 범주 | 오류 | 경고 | 참고 |")
    L.append("|---|---:|---:|---:|")
    for key, title in CATEGORY_TITLES.items():
        row = report["by_category"].get(key, {})
        L.append(f"| {title} | {row.get('error', 0)} | {row.get('warning', 0)} | {row.get('info', 0)} |")
    L.append("")
    L.append("### 검사항목별 결과")
    L.append("")
    L.append("| 범주 | 심각도 | 코드 | 건수 | 설명 | 대표 사례 |")
    L.append("|---|---|---|---:|---|---|")
    for row in report["checks"]:
        ex = "<br>".join(str(x).replace("|", "\\|") for x in row["examples"] if x)
        sev = {"error": "오류", "warning": "경고"}.get(row["severity"], "참고")
        L.append(f"| {CATEGORY_TITLES.get(row['category'], row['category'])} | {sev} | "
                 f"`{row['code']}` | {row['count']} | {row['message'].replace('|', '\\|')} | {ex} |")
    L.append("")

    for label, items in (("오류 상세", gate.errors()), ("경고 상세", gate.warnings())):
        if not items:
            continue
        L.append(f"### {label}")
        L.append("")
        grouped: Dict[str, List[Finding]] = collections.defaultdict(list)
        for f in items:
            grouped[f.code].append(f)
        for code, group in sorted(grouped.items(), key=lambda kv: (kv[1][0].category, kv[0])):
            L.append(f"#### `{code}` — {group[0].message} ({len(group)}건)")
            L.append("")
            for f in group[: opts.max_examples]:
                extra = ""
                if opts.verbose and f.evidence:
                    extra = "  \n  `" + json.dumps(f.evidence, ensure_ascii=False) + "`"
                L.append(f"- {f.subject}{extra}")
            if len(group) > opts.max_examples:
                L.append(f"- …외 {len(group) - opts.max_examples}건")
            L.append("")

    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="NZ Pro Events 전수 품질 검증 게이트 (7개 범주 · 오류/경고 리포트 · exit code 게이트)")
    p.add_argument("site", help="사이트 빌드 폴더 또는 zip 경로")
    p.add_argument("--year", type=int, default=2027, help="캘린더 기준 연도 (기본 2027)")
    p.add_argument("--json", dest="json_out", help="결과 JSON 경로")
    p.add_argument("--md", dest="md_out", help="결과 Markdown 경로")
    p.add_argument("--only", help="검사할 범주만 (eligibility,dates,format,normalize,claims,urls,static)")
    p.add_argument("--skip", help="건너뛸 범주 (쉼표 구분)")
    p.add_argument("--strict", action="store_true", help="경고가 있어도 exit 1")
    p.add_argument("--max-examples", type=int, default=5, help="코드별 대표 사례 수 (기본 5)")
    p.add_argument("--verbose", action="store_true", help="Markdown/콘솔에 증거 JSON 포함")
    p.add_argument("--quiet", action="store_true", help="콘솔 요약만 출력")
    p.add_argument("--as-of", type=str, default=None, help="기준 날짜 YYYY-MM-DD (기본 오늘)")
    p.add_argument("--sitemap-stale-days", type=int, default=14, help="sitemap lastmod 정지 판정 일수")
    p.add_argument("--check-links", action="store_true", help="외부 URL 생존 확인(HEAD, 네트워크 사용)")
    p.add_argument("--link-limit", type=int, default=50, help="--check-links 시 확인할 URL 수")
    p.add_argument("--no-fail", action="store_true", help="오류가 있어도 exit 0 (리포트 전용)")
    return p


CHECK_FUNCS = [
    ("eligibility", check_eligibility),
    ("dates", check_dates),
    ("format", check_format),
    ("normalize", check_normalize),
    ("claims", check_claims),
    ("urls", check_urls),
    ("static", check_static),
]


def main(argv: Optional[Sequence[str]] = None) -> int:
    opts = build_parser().parse_args(argv)
    opts.as_of = parse_date(opts.as_of) if opts.as_of else dt.date.today()
    if opts.as_of is None:
        print("--as-of 는 YYYY-MM-DD 형식이어야 합니다.", file=sys.stderr)
        return 2

    only = {s.strip() for s in opts.only.split(",")} if opts.only else None
    skip = {s.strip() for s in opts.skip.split(",")} if opts.skip else set()
    unknown = (only or set()) | skip
    if unknown - set(CATEGORY_TITLES):
        print(f"알 수 없는 범주: {sorted(unknown - set(CATEGORY_TITLES))}", file=sys.stderr)
        return 2

    gate = Gate(max_examples=opts.max_examples)
    site = load_site(opts.site, gate)
    if site is None:
        return 2

    idx = Index(site, opts.year)
    if not idx.events:
        gate.error("static", "INPUT-NO-EVENTS", "이벤트 데이터가 비어 있음", site.events_source)
    else:
        for name, fn in CHECK_FUNCS:
            if only is not None and name not in only:
                continue
            if name in skip:
                continue
            try:
                fn(site, idx, gate, opts)
            except Exception:  # noqa: BLE001
                last = traceback.format_exc(limit=2).splitlines()[-1]
                gate.error(name, "CHECK-CRASH", f"검사 중 예외 발생: {last}", name)

    report = build_report(site, idx, gate, opts)

    if opts.json_out:
        with open(opts.json_out, "w", encoding="utf-8") as fh:
            json.dump({"summary": report, "findings": [f.as_dict() for f in gate.findings]},
                      fh, ensure_ascii=False, indent=2)
    if opts.md_out:
        write_markdown(site, idx, gate, opts, report, opts.md_out)

    if not opts.quiet:
        t, c = report["totals"], report["counts"]
        print(f"[{GATE_NAME} {VERSION}] {report['site_root']}")
        print(f"  이벤트 {c['events']} · 기관 {c['organisations']} · 이벤트 페이지 {c['event_pages']} · "
              f"카테고리 {c['category_pages']} · sitemap {c['sitemap_urls']}")
        for key, title in CATEGORY_TITLES.items():
            row = report["by_category"].get(key, {})
            if row.get("error") or row.get("warning"):
                print(f"  {title}: 오류 {row.get('error', 0)} · 경고 {row.get('warning', 0)}")
        print(f"  => 오류 {t['error']} · 경고 {t['warning']} · 참고 {t['info']} · 판정 {report['result']}")
        if opts.verbose:
            for row in report["checks"]:
                if row["severity"] == "error":
                    print(f"    [E] {row['code']} x{row['count']}: {row['message']}")

    if opts.no_fail:
        return 0
    if gate.errors():
        return 1
    if opts.strict and gate.warnings():
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
