#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nzpe_taxonomy.py — NZ Pro Events 산업(industry) 분류 규칙 단일 원천
=====================================================================

왜 이 파일이 필요한가
---------------------
2026-12-21 점검에서 행사 산업 분류 오류(UDINZ → architecture, Hospitality NZ 행사 → industry 등)가
드러났다. 뮤즈 수집 파이프라인에는 산업을 다시 계산하거나 검증하는 코드가 없었고, 행사마다 수집
배치 시점에 적어 둔 `industry` 값이 그대로 굳어 있었다. 산업 목록에 없는 분야(Urban Development)는
가까운 기존 산업(architecture)으로 밀려났고, 나중에 생긴 산업(hospitality)과 겹치는 기존 행사는
옛 값 그대로 남았다. 품질 게이트도 industry 가 목록·트랙에 있는지만 봤지 내용이 맞는지는 보지 않았다.

이 모듈은 분류 규칙을 한곳에 모아 `nzpe_classify_industry.py`(백테스트·정규화)와
`nzpe_quality_gate.py`(재발 방지 검증)가 함께 쓴다. 모든 규칙은 특정 행사 한 건이 아니라
모든 행사·기관에 같은 방식으로 적용되는 일반 규칙이다.

규칙 우선순위
-------------
1. 기관이 직접 확인해 준 산업(ORG_CONFIRMED)은 절대 덮어쓰지 않는다.
2. 제목 키워드(TITLE_SIGNALS) — 행사 내용이 분명한 경우.
3. 기관명 도메인(ORG_NAME_SIGNALS) — 기관 이름이 산업을 분명히 말하는 경우.
   상공회의소·대학처럼 여러 산업 행사를 다루는 우산 기관은 일부러 규칙에 넣지 않는다.
4. 같은 기관의 압도적 다수 산업(ORG_MAJORITY) — 기관 행사 3건 이상, 75% 이상이 한 산업이고
   나머지 행사의 제목·유형이 자기 산업을 뒷받침하지 않을 때만 제안한다.

들어오는 값이 비정규 표기(PR, Marketing and Communications, Tourism 등)이면 INDUSTRY_ALIASES 로
정규 슬러그를 찾는다.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

TAXONOMY_VERSION = "1.0.0"

# 사이트에 표시하는 정식 산업 슬러그와 라벨. index.html INDUSTRIES·generate_seo_pages.py
# INDUSTRY_LABELS 와 같아야 한다(품질 게이트 IND-LABEL-DRIFT 검사).
INDUSTRY_LABELS: Dict[str, str] = {
    "law": "Law",
    "regional-business": "Regional Business",
    "medical": "Health",
    "property": "Property",
    "students": "Students",
    "young-professionals": "Young Professionals",
    "tech": "Tech",
    "engineering": "Engineering",
    "hr": "HR & People",
    "community": "Community",
    "finance": "Finance",
    "governance": "Governance",
    "environment": "Environment",
    "accounting": "Accounting",
    "industry": "Industry",
    "hospitality": "Hospitality & Tourism",
    "marketing": "Marketing & Communications",
    "construction": "Construction",
    "infrastructure": "Infrastructure",
    "agriculture": "Agriculture",
    "energy": "Energy",
    "operations": "Operations & Procurement",
    "media": "Media",
    "mentoring": "Mentoring",
    "leadership": "Leadership",
    "projects": "Projects & BA",
    "architecture": "Architecture",
    "urban-development": "Urban Development",
    "design": "Design",
    "safety": "Safety",
    "data": "Data",
}

# 비정규 라벨·표기를 정규 슬러그로 옮긴다(소문자, 영숫자 외 문자는 '-').
INDUSTRY_ALIASES: Dict[str, str] = {
    "pr": "marketing",
    "pr-marketing": "marketing",
    "marketing-pr": "marketing",
    "marketing-and-pr": "marketing",
    "public-relations": "marketing",
    "public-relation": "marketing",
    "communications": "marketing",
    "communication": "marketing",
    "comms": "marketing",
    "marketing-and-communications": "marketing",
    "marketing-communications": "marketing",
    "marketing-and-communication": "marketing",
    "tourism": "hospitality",
    "hospitality-and-tourism": "hospitality",
    "hospitality-tourism": "hospitality",
    "health": "medical",
    "healthcare": "medical",
    "health-and-medical": "medical",
    "urban-design": "urban-development",
    "urban-planning": "urban-development",
    "urban": "urban-development",
    "planning": "urban-development",
    "project-management": "projects",
    "project-management-ba": "projects",
    "business-analysis": "projects",
    "operations-and-procurement": "operations",
    "procurement": "operations",
    "supply-chain": "operations",
    "hr-and-people": "hr",
    "hr-people": "hr",
    "people": "hr",
    "young-professional": "young-professionals",
    "data-and-analytics": "data",
    "analytics": "data",
    "environment-and-sustainability": "environment",
    "sustainability": "environment",
    "agriculture-and-primary-industries": "agriculture",
    "primary-industries": "agriculture",
}

# 기관이 직접 이메일 등으로 확인해 준 산업. 다른 규칙보다 우선하며 게이트가 변경을 오류로 막는다.
ORG_CONFIRMED: List[Dict[str, str]] = [
    {
        "org": "UDINZ",
        "industry": "urban-development",
        "date": "2026-12-21",
        "evidence": "Organiser email (Sasha Kelly, info@udinz.nz): members range from urban designers, architects, developers; asked to change Architecture to Urban Development",
    },
    {
        "org": "The Worthies Awards",
        "industry": "marketing",
        "date": "2026-12-21",
        "evidence": "Organiser email (Paul, awards@theworthiesawards.com): asked for Marketing and Communications instead of PR",
    },
]

# 행사 제목의 강한 도메인 신호. 제목이 산업을 분명히 말할 때만 넣는다.
# (기관이 우산 기관이어도 제목이 분명하면 적용된다.)
TITLE_SIGNALS: List[Tuple[str, str, str]] = [
    (r"\b(?:hospitality|accommodation)\b", "hospitality",
     "title names the hospitality/accommodation sector"),
    (r"\bTRENZ\b", "hospitality",
     "TRENZ is New Zealand's international tourism trade event"),
    (r"\b(?:National AI Conference|Climate Tech|TechTuesday|Code Craft)\b", "tech",
     "title names a tech community, coding or AI conference event"),
    (r"\bWomen in Finance\b", "finance",
     "title names the financial services sector"),
    (r"\b(?:NZ Planning Conference|NZPIC\d+)\b", "urban-development",
     "NZ Planning Institute conference (urban planning)"),
    (r"\b(?:ForestTECH|Forestry)\b", "agriculture",
     "title names forestry, a primary industry"),
    (r"\bSeaweek\b", "environment",
     "Seaweek is an environment/ocean awareness event"),
    (r"\b(?:Polyfest|Round the Bays|Big Give|Pride Youth Ball)\b", "community",
     "title names a community festival, parade or charity event"),
]

# 기관명이 산업 도메인을 분명히 말하는 경우. 상공회의소·대학·이벤트 플랫폼 같은
# 우산 기관(multi-industry)은 일부러 넣지 않는다.
ORG_NAME_SIGNALS: List[Tuple[str, str, str]] = [
    (r"\b(?:hospitality|accommodation|tourism|hotel council)\b", "hospitality",
     "organisation name names the hospitality or tourism sector"),
    (r"\b(?:tech|technology|hi-tech|fintech|biotech)\b|\bAI\b", "tech",
     "organisation name names the technology sector"),
    (r"\b(?:finance|financial)\b", "finance",
     "organisation name names the finance sector"),
    (r"\bplanning\b", "urban-development",
     "organisation name names the planning/urban development profession"),
    (r"\b(?:forest|forestry|horticulture|agriculture|seafood|winegrowers|farmers?)\b", "agriculture",
     "organisation name names a primary industry"),
    (r"\b(?:environment|environmental|climate|water|waste|green|sustainable|sustainability)\b", "environment",
     "organisation name names the environment sector"),
    (r"\b(?:pride|volunteer\w*|disabilit\w*|youth|community)\b", "community",
     "organisation name names a community or volunteer organisation"),
]

# 같은 기관 다수 산업 규칙에서 "이 행사가 자기 산업을 뒷받침하는가"를 볼 때 쓰는 보조 단어.
# 산업 라벨 단어만으로 부족한 경우를 보완한다.
INDUSTRY_SUPPORT_HINTS: Dict[str, str] = {
    "mentoring": r"mentor",
    "governance": r"governance|board|director|local government|council|councils|democracy|public sector|officer",
    "leadership": r"leader|leadership|principal|chief|delegate",
    "students": r"student|orientation|o-week|clubs expo|campus|career|graduate",
    "young-professionals": r"young|youth|emerging|graduate|early career",
    "industry": r"industry|manufactur|franchise|food|grocery|co-?op|cooperative|workplace|employer",
    "regional-business": r"business|chamber|network|connect|workshop|training|academy|seminar|masterclass",
    "community": r"community|volunteer|pride|youth|disabilit|ethnic|festival|parade",
    "tech": r"tech|digital|ai|data|analytics|cyber|software|saas|cloud|code|dev|hackathon|robot|innovation",
    "finance": r"finance|financial|investment|invest|capital|market|kiwisaver|bank|aml|insurance|wealth",
    "property": r"property|real estate|rental|auctioneer|valuation|housing|build to rent|facilit",
    "infrastructure": r"infrastructure|transport|freight|aviation|maritime|public works|facilit|pilot",
    "hospitality": r"hospitality|accommodation|tourism|hotel|cruise|food|events|meetings",
    "marketing": r"marketing|brand|communication|media|storytelling|copywriting|stakeholder",
    "medical": r"health|medical|clinical|nursing|nurse|dental|psycholog|surgery|surgeon|gp|triage|pharma",
    "environment": r"environment|climate|sustainab|waste|water|carbon|green",
    "agriculture": r"forest|horticultur|seafood|wine|farm|dairy|fieldays|primary",
    "energy": r"energy|electricity|power|fuel|substation",
    "law": r"law|legal|mediation|arbitration|litigation|court",
    "accounting": r"account|audit|payroll|tax|bookkeep|xero",
    "hr": r"hr|people|workplace|employment|recruit",
    "construction": r"construction|build|builder|concrete|excavator|timber|site",
    "engineering": r"engineer|fea|cfd|seismic|pile|retaining|design",
    "operations": r"operations|procurement|sourcing|supply|contract|fleet|facilit|freight|port",
    "data": r"data|analytics|conference",
    "design": r"design|fashion",
    "media": r"media|film|book|author|publish|music|journal",
    "safety": r"safety|asbestos|hazard|emergency",
    "projects": r"project|business analyst|business analysis",
    "architecture": r"architect",
    "urban-development": r"urban|planning|development|plan",
}

ORGANISATION_MAJORITY_MIN_EVENTS = 3
ORGANISATION_MAJORITY_SHARE = 0.75

# 대학·폴리테크닉은 이름에 Technology 가 있어도 여러 산업 행사를 다루는 우산 기관이다.
UMBRELLA_ORG_RE = re.compile(r"\b(?:university|universities|polytechnic|institute of technology)\b", re.I)

# 기관명 시그널보다 행사 자체의 프로그램·멘토링 성격이 분명하면 기관 기본값으로 덮지 않는다.
PROGRAMME_SUPPORT_RE = re.compile(r"\b(?:programme|program|internship|graduate|student|career)\b", re.I)


def normalize_slug(value: Any) -> str:
    """소문자 슬러그 형태로 정리한다. '&' 는 and, 공백·기호는 '-'."""
    s = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s


def normalize_industry(value: Any) -> Optional[str]:
    """정규 산업 슬러그를 돌려준다. 별칭이면 정규 슬러그, 모르는 값이면 None."""
    slug = normalize_slug(value)
    if slug in INDUSTRY_LABELS:
        return slug
    return INDUSTRY_ALIASES.get(slug)


def is_canonical_industry(value: Any) -> bool:
    return isinstance(value, str) and value in INDUSTRY_LABELS


def _support_terms(industry: str) -> List[str]:
    label = INDUSTRY_LABELS.get(industry, industry)
    words = [w for w in re.split(r"[^a-z0-9]+", label.lower()) if len(w) >= 4]
    hints = INDUSTRY_SUPPORT_HINTS.get(industry, "")
    return words + ([hints] if hints else [])


def _supports(industry: str, text: str) -> bool:
    t = (text or "").lower()
    for term in _support_terms(industry):
        if re.search(r"(?:%s)" % term, t, re.I):
            return True
    return False


def confirmed_industry(org: Any) -> Optional[str]:
    for row in ORG_CONFIRMED:
        if (org or "") == row["org"]:
            return row["industry"]
    return None


def _org_counts(events: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
    counts: Dict[str, Dict[str, int]] = {}
    for e in events:
        org = e.get("org") or ""
        ind = e.get("industry") or ""
        if not ind:
            continue
        counts.setdefault(org, {})
        counts[org][ind] = counts[org].get(ind, 0) + 1
    return counts


_ORG_COUNTS_CACHE: Dict[int, Dict[str, Dict[str, int]]] = {}


def _cached_counts(events: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
    key = id(events)
    cached = _ORG_COUNTS_CACHE.get(key)
    if cached is None:
        cached = _org_counts(events)
        _ORG_COUNTS_CACHE[key] = cached
    return cached


def classify_event(event: Dict[str, Any], events: Sequence[Dict[str, Any]]) -> Optional[Tuple[str, str, str]]:
    """
    행사 하나를 보고 산업이 틀렸다고 확신할 수 있을 때만 (industry, code, reason) 을 돌려준다.
    확신할 수 없으면 None. 현재 industry 와 같은 산업이면 None 이다.
    """
    current = event.get("industry")
    org = event.get("org") or ""
    title = event.get("title") or ""
    etype = event.get("type") or ""

    confirmed = confirmed_industry(org)
    if confirmed:
        if current != confirmed:
            return confirmed, "IND-CONFIRMED", "organiser confirmed this industry (see ORG_CONFIRMED)"
        return None

    for pattern, industry, why in TITLE_SIGNALS:
        if re.search(pattern, title, re.I):
            if industry != current:
                return industry, "IND-MISMATCH", f"title signal: {why}"
            return None

    for pattern, industry, why in ORG_NAME_SIGNALS:
        if UMBRELLA_ORG_RE.search(org):
            break
        if re.search(pattern, org, re.I):
            if industry != current:
                # 이미 Young Professionals/Students 로 분류된 프로그램·멘토링 행사는
                # 기관 이름만으로 덮어쓰지 않는다(예: Summer of Tech 의 멘토링 프로그램).
                if current in ("young-professionals", "students") and PROGRAMME_SUPPORT_RE.search(f"{title} {etype}"):
                    return None
                return industry, "IND-MISMATCH", f"organisation name signal: {why}"
            return None

    counts = _cached_counts(events).get(org) or {}
    total = sum(counts.values())
    if total >= ORGANISATION_MAJORITY_MIN_EVENTS:
        dominant, n = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0]
        if dominant != current and n / total >= ORGANISATION_MAJORITY_SHARE:
            if not _supports(current or "", f"{title} {etype}"):
                return dominant, "IND-OUTLIER", (
                    f"same organisation has {n}/{total} events in '{dominant}' and this title/type "
                    f"does not support '{current}'"
                )
    return None


def classify_events(events: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """모든 행사에 대해 제안 목록을 돌려준다. (변경이 필요한 행사만)"""
    _ORG_COUNTS_CACHE.clear()
    out: List[Dict[str, Any]] = []
    for i, e in enumerate(events):
        suggestion = classify_event(e, events)
        if suggestion:
            ind, code, reason = suggestion
            out.append({
                "index": i,
                "title": e.get("title"),
                "org": e.get("org"),
                "date": e.get("date"),
                "url": e.get("url"),
                "from": e.get("industry"),
                "to": ind,
                "code": code,
                "reason": reason,
            })
    return out


def alias_problems(events: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """정규 슬러그가 아닌 industry 값을 찾는다(별칭이면 정규 슬러그를 함께 제안)."""
    out: List[Dict[str, Any]] = []
    for i, e in enumerate(events):
        raw = e.get("industry")
        if not is_canonical_industry(raw):
            out.append({
                "index": i,
                "title": e.get("title"),
                "org": e.get("org"),
                "value": raw,
                "suggested": normalize_industry(raw),
            })
    return out

