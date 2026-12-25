#!/usr/bin/env python3
"""Restyle every NZ Pro Events subpage onto the 2026-12-20 design system.

The design source of truth is about/index.html: the white sticky top bar with
the compass mark and NZ | Professional Events wordmark, the navy #0f2438 /
gold #b8892f / paper #f8fafc tokens, serif headings, cards, buttons, badges,
and the matching dark-mode token set.

This script rewrites the inline <style> and the page skeleton (top bar, hero,
footer) of:
  - submit/index.html
  - events/index.html
  - events/<slug>/index.html             (964 event detail pages)
  - <city>-events/index.html             (77 category pages)
  - 404.html
  - privacy/index.html, terms/index.html, disclaimer/index.html

Everything else in <head> (title, description, canonical, OG, twitter,
AdSense, Vercel Analytics, JSON-LD) and the page content (tables, links,
.ics download links, the Web3Forms form and its script, newsletter forms,
related-event lists) is carried over unchanged.

Usage:
  python3 scripts/nzpe_restyle_subpages.py [ROOT]           rewrite in place (idempotent)
  python3 scripts/nzpe_restyle_subpages.py [ROOT] --check   exit 1 if any target is not restyled
"""
from __future__ import annotations

import os
import re
import sys

MONTHS = ("January", "February", "March", "April", "May", "June",
          "July", "August", "September", "October", "November", "December")

DESIGN_MARKER = '<header class="topbar">'
OLD_GRADIENT = 'linear-gradient(120deg,#2b3a55'

CSS = r"""
:root{
  color-scheme:light dark;
  --navy:#0f2438;
  --navy-2:#16324f;
  --paper:#f8fafc;
  --card:#ffffff;
  --line:#dde4ee;
  --line-soft:#eef2f7;
  --ink:#0e1a29;
  --muted:#5b6b81;
  --gold:#b8892f;
  --gold-ink:#8a6415;
  --gold-wash:#fbf4e4;
  --link:#1a4f8f;
  --focus:#1f6feb;
  --radius:16px;
  --shadow:0 1px 2px rgba(15,36,56,.05),0 8px 24px rgba(15,36,56,.06);
  --sans:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
  --serif:Georgia,"Iowan Old Style","Times New Roman",serif;
}
@media (prefers-color-scheme:dark){
  :root{
    --paper:#11161e;
    --card:#1a212c;
    --line:#2f3948;
    --line-soft:#232c39;
    --ink:#e8edf4;
    --muted:#a7b4c6;
    --gold:#d2a44d;
    --gold-ink:#e2bc72;
    --gold-wash:#2a2419;
    --link:#9fc2ff;
    --shadow:0 1px 2px rgba(0,0,0,.3),0 8px 24px rgba(0,0,0,.25);
  }
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;scroll-behavior:smooth}
@media (prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
body{margin:0;background:var(--paper);color:var(--ink);font-family:var(--sans);font-size:16px;line-height:1.6;-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
a{color:var(--link)}
a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{outline:2.5px solid var(--focus);outline-offset:2px;border-radius:4px}
img,svg{max-width:100%}

/* top bar */
.topbar{position:sticky;top:0;z-index:20;background:rgba(255,255,255,.94);border-bottom:1px solid var(--line);-webkit-backdrop-filter:saturate(140%) blur(10px);backdrop-filter:saturate(140%) blur(10px)}
@media (prefers-color-scheme:dark){.topbar{background:rgba(17,22,30,.94)}}
.topbar-inner{max-width:900px;margin:0 auto;padding:0 20px;height:62px;display:flex;align-items:center;gap:16px}
.brand{display:flex;align-items:center;gap:11px;text-decoration:none;color:var(--ink);flex:none}
.brand-logo{display:block;flex:none;width:30px;height:30px}
.brand-logo svg{display:block;width:100%;height:100%}
.brand-word{display:flex;align-items:baseline;gap:9px;white-space:nowrap}
.brand-nz{font-size:17.5px;font-weight:700;letter-spacing:.05em;line-height:1;color:var(--ink)}
.brand-rule{align-self:center;width:1px;height:17px;flex:none;background:linear-gradient(180deg,rgba(184,137,47,0),var(--gold) 22%,var(--gold) 78%,rgba(184,137,47,0))}
.brand-sub{font-family:var(--serif);font-size:15px;font-weight:600;letter-spacing:.004em;line-height:1;color:var(--ink)}
.nav{display:flex;align-items:center;gap:2px;margin-left:auto}
.nav a{text-decoration:none;color:var(--muted);font-size:14.5px;font-weight:550;padding:8px 12px;border-radius:7px;white-space:nowrap;line-height:1}
.nav a:hover{background:var(--line-soft);color:var(--ink)}
.nav a[aria-current="page"]{color:var(--ink);font-weight:650}
@media (max-width:620px){
  .topbar-inner{padding:0 16px;height:56px;gap:10px}
  .brand{gap:9px}
  .brand-logo{width:26px;height:26px}
  .brand-nz{font-size:16px}
  .brand-sub{font-size:13.5px}
  .nav a{padding:8px 8px;font-size:13.5px}
  .nav a.opt{display:none}
}
@media (max-width:380px){
  .brand-rule,.brand-sub{display:none}
}

/* page */
main{max-width:900px;margin:0 auto;padding:24px 20px 8px}
.crumbs{font-size:.9rem;color:var(--muted);margin:0 0 14px}
.crumbs a{color:var(--muted);text-decoration:none}
.crumbs a:hover{color:var(--ink);text-decoration:underline}

/* hero */
.hero{position:relative;overflow:hidden;background:linear-gradient(135deg,var(--navy) 0%,var(--navy-2) 68%,#3a3350 135%);color:#fff;border-radius:var(--radius);padding:36px 38px 34px;box-shadow:var(--shadow)}
.hero::before{content:"";position:absolute;left:0;right:0;top:0;height:3px;background:var(--gold);opacity:.95}
.eyebrow{font-size:12.5px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:#d2a44d;margin:0 0 10px}
.hero h1{font-family:var(--serif);font-weight:600;font-size:clamp(1.9rem,4.4vw,2.7rem);line-height:1.14;letter-spacing:-.01em;margin:0 0 14px}
.hero .lede{font-size:1.05rem;line-height:1.55;color:#d6e0ee;max-width:640px;margin:0}
.hero .lede a{color:#e2bc72;text-decoration:underline;text-underline-offset:2px}
.hero-event{padding:28px 32px 26px}
.hero-event h1{font-size:clamp(1.55rem,3.2vw,2.05rem);line-height:1.18;margin:0 0 10px}
.hero-meta{margin:0;color:#c9d6e7;font-size:.95rem;line-height:1.7}
.hero-meta .badge,.hero-meta .freetag{display:inline-block;margin-left:4px;padding:3px 10px;border-radius:999px;font-size:.76rem;line-height:1.35;vertical-align:1px;white-space:nowrap}
.hero-meta .badge{border:1px solid rgba(255,255,255,.34);background:rgba(255,255,255,.1);color:#fff;font-weight:600}
.hero-meta .freetag{background:var(--gold);color:#10202f;font-weight:700;letter-spacing:.05em;text-transform:uppercase}
@media (max-width:640px){
  main{padding:18px 16px 8px}
  .hero{padding:26px 22px 24px}
  .hero-event{padding:22px 20px 20px}
  .hero-event h1{font-size:1.42rem}
}

/* cards */
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);box-shadow:var(--shadow);padding:30px 32px;margin-top:18px}
.card h2{position:relative;padding-left:14px;font-size:1.3rem;line-height:1.3;letter-spacing:-.01em;margin:0 0 12px;color:var(--ink)}
.card h2::before{content:"";position:absolute;left:0;top:.22em;bottom:.22em;width:3px;border-radius:2px;background:var(--gold)}
.card p{margin:0 0 12px}
.card p:last-child{margin-bottom:0}
@media (max-width:640px){.card{padding:22px 20px;margin-top:14px}.card h2{font-size:1.18rem}}

/* event detail */
.card.detail{padding:26px 32px 26px}
.facts{width:100%;border-collapse:collapse;margin:0}
.facts th{width:128px;text-align:left;vertical-align:top;font-size:.76rem;font-weight:700;letter-spacing:.09em;text-transform:uppercase;color:var(--muted);padding:12px 16px 12px 0;border-top:1px solid var(--line-soft)}
.facts td{padding:12px 0;border-top:1px solid var(--line-soft);color:var(--ink);overflow-wrap:anywhere}
.facts a{color:var(--link);text-decoration:underline;text-decoration-color:rgba(26,79,143,.35);text-underline-offset:2px}
.facts tr:first-child th,.facts tr:first-child td{border-top:0;padding-top:0}
.actions{display:flex;flex-wrap:wrap;align-items:center;gap:12px 22px;margin-top:22px;padding-top:20px;border-top:1px solid var(--line)}
.actions p{margin:0}
.calrow{display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px;font-size:.92rem;color:var(--muted)}
.calrow a{color:var(--link);font-weight:600;text-decoration:none}
.calrow a:hover{text-decoration:underline}
.calrow a[download]{display:inline-block;padding:8px 13px;border:1px solid var(--line);border-radius:9px;background:var(--paper);color:var(--ink);font-weight:600;text-decoration:none}
.calrow a[download]:hover{border-color:var(--navy);background:var(--line-soft);text-decoration:none}
@media (prefers-color-scheme:dark){.calrow a[download]:hover{border-color:var(--muted)}}
.catlinks{margin:16px 0 0;font-size:.92rem;color:var(--muted)}
.catlinks a{color:var(--link);font-weight:600;text-decoration:none}
.catlinks a:hover{text-decoration:underline}
@media (max-width:640px){
  .card.detail{padding:20px 18px}
  .facts th{width:96px;padding-right:10px}
}

/* event lists */
.events{list-style:none;padding:0;margin:0}
.events li{padding:13px 0;border-top:1px solid var(--line-soft);line-height:1.45}
.events li:first-child{border-top:0}
.events li a{font-weight:600;color:var(--ink);text-decoration:none}
.events li a:hover{text-decoration:underline;text-decoration-color:var(--gold);text-underline-offset:3px}
.events li .meta{display:block;margin-top:2px;font-size:.88rem;color:var(--muted)}
.events br{display:none}
main > ul.events{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);box-shadow:var(--shadow);padding:8px 24px;margin:0 0 8px}
main > .hero + ul.events{margin-top:18px}
main > h2.month{position:relative;padding-left:14px;font-size:1.05rem;line-height:1.3;letter-spacing:-.01em;margin:26px 4px 10px;color:var(--ink)}
main > h2.month::before{content:"";position:absolute;left:0;top:.16em;bottom:.16em;width:3px;border-radius:2px;background:var(--gold)}
@media (max-width:640px){main > ul.events{padding:6px 18px}}
.card.more{padding:24px 32px 12px}
.card.more h2{margin-bottom:6px}

/* browse-by-industry chips */
.chipgrid{list-style:none;margin:14px 0 0;padding:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:8px}
.chipgrid li{display:flex;justify-content:space-between;align-items:baseline;gap:10px;background:var(--paper);border:1px solid var(--line);border-radius:10px;padding:9px 12px;font-size:.88rem;color:var(--muted);line-height:1.4}
.chipgrid a{color:var(--ink);font-weight:600;text-decoration:none}
.chipgrid a:hover{text-decoration:underline;text-decoration-color:var(--gold);text-underline-offset:2px}
.chip-t{min-width:0}
.chip-n{flex:none;font-size:.8rem;font-variant-numeric:tabular-nums;color:var(--muted);background:var(--card);border:1px solid var(--line);border-radius:999px;padding:1px 8px}
@media (max-width:640px){.chipgrid{grid-template-columns:1fr}}

/* legal pages */
.card.legal{padding:30px 32px}
.card.legal h2:not(:first-child){margin-top:24px}
.card.legal p,.card.legal li{line-height:1.65}
.card.legal ul{margin:0 0 12px;padding-left:20px}
.card.legal li{margin-bottom:4px}
.card.legal table{width:100%;border-collapse:collapse;margin:14px 0 18px}
.card.legal th{text-align:left;vertical-align:top;padding:10px 16px 10px 0;font-size:.9rem;font-weight:650;color:var(--ink);border-top:1px solid var(--line-soft);white-space:nowrap}
.card.legal td{padding:10px 0;border-top:1px solid var(--line-soft);vertical-align:top;color:var(--ink)}
.card.legal tr:first-child th,.card.legal tr:first-child td{border-top:0}
@media (max-width:640px){.card.legal{padding:20px 18px}.card.legal th{white-space:normal;padding-right:12px}}

/* submit form */
.submitcard h2{margin-top:28px}
.subform{display:grid;gap:16px;margin-top:18px}
.field{display:flex;flex-direction:column;gap:6px}
.field label{font-weight:600;font-size:.92rem;color:var(--ink)}
.field .optional{font-weight:500;color:var(--muted)}
.field input,.field select,.field textarea{font:inherit;width:100%;padding:11px 12px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--ink)}
.field input:focus,.field select:focus,.field textarea:focus{border-color:var(--gold)}
.field textarea{min-height:120px;resize:vertical}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}
@media (max-width:640px){.grid2{grid-template-columns:1fr}}
.hint{font-size:.86rem;margin:0;color:var(--muted)}
.submitbtn{align-self:start;background:var(--navy);color:#fff;border:1px solid var(--navy);padding:12px 22px;border-radius:9px;font:inherit;font-weight:600;font-size:.95rem;cursor:pointer;line-height:1.2}
.submitbtn:hover{background:var(--navy-2)}
.submitbtn[disabled]{opacity:.65;cursor:wait}
.status{margin:0;min-height:1.4em;font-size:.95rem}
.status.ok{color:#0f6652;font-weight:600}
.status.err{color:#a5471b;font-weight:600}
.fallback{margin:0;font-size:.92rem}
@media (prefers-color-scheme:dark){
  .submitbtn{background:#dbe4f0;color:#0f1a2a;border-color:#dbe4f0}
  .submitbtn:hover{background:#ffffff}
  .status.ok{color:#7fd6ba}
  .status.err{color:#f0a37d}
}

/* subscribe */
.subscribe{margin-top:18px;background:var(--gold-wash);border:1px solid var(--line);border-left:3px solid var(--gold);border-radius:var(--radius);padding:24px 26px;box-shadow:var(--shadow)}
.subscribe h2{margin:0 0 6px;font-size:1.18rem;line-height:1.3;letter-spacing:-.01em;color:var(--ink)}
.subscribe p{margin:0 0 14px;font-size:.95rem;color:var(--muted);line-height:1.55}
.subscribe form{display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end}
.subscribe label{flex:1 1 260px;font-weight:600;font-size:.88rem;color:var(--ink)}
.subscribe input[type=email]{display:block;width:100%;box-sizing:border-box;margin-top:6px;padding:11px 12px;border:1px solid var(--line);border-radius:10px;font:inherit;background:var(--card);color:var(--ink)}
.subscribe button{align-self:flex-end;background:var(--navy);color:#fff;border:1px solid var(--navy);padding:11px 18px;border-radius:9px;font:inherit;font-weight:600;font-size:.92rem;cursor:pointer;line-height:1.2}
.subscribe button:hover{background:var(--navy-2)}
.subscribe .note{font-size:.84rem;margin:12px 0 0}
@media (max-width:640px){.subscribe{padding:20px 18px}}
@media (prefers-color-scheme:dark){
  .subscribe button{background:#dbe4f0;color:#0f1a2a;border-color:#dbe4f0}
  .subscribe button:hover{background:#ffffff}
}

/* related links under lists */
.seelinks{margin:18px 4px 6px;font-size:.92rem;color:var(--muted)}
.seelinks a{color:var(--link);font-weight:600;text-decoration:none}
.seelinks a:hover{text-decoration:underline}

/* buttons */
.btn{display:inline-block;align-self:flex-start;background:var(--navy);color:#fff;border:1px solid var(--navy);padding:10px 16px;border-radius:9px;text-decoration:none;font-weight:600;font-size:.92rem;line-height:1.2}
.btn:hover{background:var(--navy-2)}
.btn.ghost{background:transparent;color:var(--ink);border-color:var(--line)}
.btn.ghost:hover{border-color:var(--navy);background:var(--line-soft)}
@media (prefers-color-scheme:dark){
  .btn{background:#dbe4f0;color:#0f1a2a;border-color:#dbe4f0}
  .btn:hover{background:#ffffff}
  .btn.ghost{background:transparent;color:var(--ink);border-color:var(--line)}
  .btn.ghost:hover{background:var(--line-soft);border-color:var(--muted)}
}
.meta{font-size:.88rem;color:var(--muted)}
.btnrow{display:flex;flex-wrap:wrap;gap:10px;margin:0 0 16px}

footer{max-width:900px;margin:0 auto;padding:10px 20px 44px;color:var(--muted);font-size:.88rem;line-height:1.65}
footer p{margin:0 0 6px}
footer a{color:var(--muted)}
footer a:hover{color:var(--ink)}
@media (max-width:640px){footer{padding:10px 16px 36px}}
""".strip("\n")

BRAND_LOGO = '''<span class="brand-logo" aria-hidden="true">
        <svg viewBox="0 0 30 30" focusable="false" role="presentation">
          <rect width="30" height="30" rx="7.5" fill="#0f2438"/>
          <circle cx="15" cy="15" r="9.1" fill="none" stroke="#b8892f" stroke-opacity=".42" stroke-width="1.1"/>
          <path d="M15 8.6l1.65 4.75 4.75 1.65-4.75 1.65L15 21.4l-1.65-4.75L8.6 15l4.75-1.65z" fill="#b8892f"/>
        </svg>
      </span>'''


def topbar(current: str = "") -> str:
    """Same top bar as about/index.html; current is 'submit' when on /submit/."""
    submit_attr = ' aria-current="page"' if current == "submit" else ""
    return (
        '<header class="topbar">\n'
        '  <div class="topbar-inner">\n'
        '    <a class="brand" href="/" aria-label="NZ Professional Events home">\n'
        '      ' + BRAND_LOGO + '\n'
        '      <span class="brand-word" aria-hidden="true"><span class="brand-nz">NZ</span><span class="brand-rule"></span><span class="brand-sub">Professional Events</span></span>\n'
        '    </a>\n'
        '    <nav class="nav" aria-label="Site">\n'
        '      <a href="/">Calendar</a>\n'
        '      <a href="/guides/">Guides</a>\n'
        f'      <a class="opt" href="/submit/"{submit_attr}>Submit an event</a>\n'
        '      <a class="opt" href="/about/">About</a>\n'
        '    </nav>\n'
        '  </div>\n'
        '</header>'
    )


FOOTER = (
    '<footer>\n'
    '  <p>NZ Pro Events lists professional, networking, mentoring and student events across New Zealand. Details can change, so always confirm on the organiser\'s official page.</p>\n'
    '  <p><a href="/">Back to the calendar</a> &middot; <a href="/guides/">Guides</a> &middot; <a href="/faq/">FAQ</a> &middot; <a href="/about/">About</a> &middot; <a href="/privacy/">Privacy</a> &middot; <a href="/terms/">Terms</a> &middot; <a href="/disclaimer/">Disclaimer</a></p>\n'
    '</footer>'
)

STYLE_RE = re.compile(r"<style>.*?</style>", re.S)
OLD_HEADER = '<header><a href="/">NZ Pro Events</a></header>'
FOOTER_RE = re.compile(r"<footer[^>]*>.*?</footer>", re.S)


class RestyleError(Exception):
    pass


def need(cond, msg):
    if not cond:
        raise RestyleError(msg)


def swap_style(html: str, rel: str) -> str:
    m = STYLE_RE.search(html)
    need(m, f"{rel}: no <style> block")
    return html[:m.start()] + "<style>\n" + CSS + "\n</style>" + html[m.end():]


def swap_header_footer(html: str, rel: str, current: str = "") -> str:
    need(OLD_HEADER in html, f"{rel}: old header not found")
    html = html.replace(OLD_HEADER, topbar(current), 1)
    fm = FOOTER_RE.search(html)
    need(fm, f"{rel}: no footer")
    return html[:fm.start()] + FOOTER + html[fm.end():]


def strip_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s)


def restyle_event(html: str, rel: str) -> str:
    m = re.search(
        r'<article class="card"><h1>(?P<h1>.*?)</h1>\s*<p class="meta">(?P<meta>.*?)</p>\s*'
        r'<table>(?P<table>.*?)</table>\s*(?P<rest>.*?)</article>', html, re.S)
    need(m, f"{rel}: event article skeleton not found")
    h1, meta, table, rest = m.group("h1"), m.group("meta"), m.group("table"), m.group("rest").strip()

    cm = re.search(r'<p class="crumbs">(.*?)</p>', html, re.S)
    need(cm, f"{rel}: crumbs not found")
    crumb_text = strip_tags(cm.group(1))
    eyebrow = [s.strip() for s in crumb_text.split("/") if s.strip()][-1]

    btn_m = re.search(r'<p><a class="btn"[^>]*>.*?</a></p>', rest, re.S)
    need(btn_m, f"{rel}: Visit website button not found")
    btn_p = btn_m.group(0)
    rest2 = rest.replace(btn_p, "", 1).strip()

    rel_anchors = []
    while True:
        rm = re.match(r'<p>(<a href="/[^"]+-events/"[^>]*>.*?</a>)</p>\s*', rest2, re.S)
        if not rm:
            break
        rel_anchors.append(rm.group(1))
        rest2 = rest2[rm.end():].lstrip()

    need(rest2.startswith("<p><a href=\"") and " download>" in rest2 and rest2.endswith("</p>"),
         f"{rel}: calendar row not found in {rest2[:120]!r}")
    calrow = '<p class="calrow">' + rest2[len("<p>"):]

    new_article = (
        '<section class="hero hero-event" aria-labelledby="pagetitle">\n'
        f'  <p class="eyebrow">{eyebrow}</p>\n'
        f'  <h1 id="pagetitle">{h1}</h1>\n'
        f'  <p class="hero-meta">{meta}</p>\n'
        '</section>\n'
        '<article class="card detail">\n'
        f'<table class="facts">{table}</table>\n'
        '<div class="actions">\n'
        f'{btn_p}\n'
        f'{calrow}\n'
        '</div>\n'
        + ('<p class="catlinks">' + " &middot; ".join(rel_anchors) + '</p>\n' if rel_anchors else "")
        + '</article>'
    )
    html = html[:m.start()] + new_article + html[m.end():]

    # "More from <org>" list -> its own card
    mi = html.find("<h2>More from")
    if mi != -1:
        need(html.count("<h2>More from") == 1, f"{rel}: multiple More from blocks")
        ul_end = html.find("</ul>", mi)
        need(ul_end != -1, f"{rel}: More from list has no </ul>")
        html = (html[:mi] + '<section class="card more">\n' + html[mi:ul_end + 5]
                + '\n</section>' + html[ul_end + 5:])

    html = swap_header_footer(html, rel)
    html = swap_style(html, rel)
    return html


def restyle_category(html: str, rel: str) -> str:
    m = re.search(
        r'<main><p class="crumbs">(?P<crumbs>.*?)</p>\s*<h1>(?P<h1>.*?)</h1>\s*<p>(?P<intro>.*?)</p>\s*',
        html, re.S)
    need(m, f"{rel}: category head skeleton not found")
    crumbs, h1, intro = m.group("crumbs"), m.group("h1"), m.group("intro")
    crumb_segs = [s.strip() for s in strip_tags(crumbs).split("/") if s.strip()]
    eyebrow = crumb_segs[1] if len(crumb_segs) == 2 else " &middot; ".join(crumb_segs[1:])
    need(bool(eyebrow), f"{rel}: no eyebrow from crumbs {crumb_segs!r}")

    rest = html[m.end():]

    if '<h2>Browse by industry</h2><ul>' in rest:
        rest = rest.replace('<h2>Browse by industry</h2><ul>',
                            '<section class="card">\n<h2>Browse by industry</h2>\n<ul class="chipgrid">', 1)
        idx = rest.find('<ul class="chipgrid">')
        end = rest.find("</ul>", idx)
        need(end != -1, f"{rel}: chip list has no </ul>")
        chips = rest[idx:end]
        chips2, n = re.subn(r'<li>(<a href="/[^"]+-events/"[^>]*>.*?</a>) \((\d+)\)</li>',
                            r'<li><span class="chip-t">\1</span><span class="chip-n">\2</span></li>', chips)
        need(n == chips.count("<li>") and n > 0, f"{rel}: chip mixin matched {n}/{chips.count('<li>')}")
        rest = rest[:idx] + chips2 + rest[end:end + 5] + '\n</section>' + rest[end + 5:]

    month_re = re.compile(r'<h2>((?:' + "|".join(MONTHS) + r') \d{4})</h2>')
    rest = month_re.sub(r'<h2 class="month">\1</h2>', rest)
    rest = rest.replace('<p class="small">', '<p class="seelinks">')

    head = (
        '<main>\n'
        f'<p class="crumbs">{crumbs}</p>\n'
        '<section class="hero" aria-labelledby="pagetitle">\n'
        f'<p class="eyebrow">{eyebrow}</p>\n'
        f'<h1 id="pagetitle">{h1}</h1>\n'
        f'<p class="lede">{intro}</p>\n'
        '</section>\n'
    )
    html = html[:m.start()] + head + rest
    html = swap_header_footer(html, rel)
    html = swap_style(html, rel)
    return html


def restyle_events_index(html: str, rel: str) -> str:
    m = re.search(
        r'<main><p class="crumbs">(?P<crumbs>.*?)</p>\s*<h1>(?P<h1>.*?)</h1>\s*<p>(?P<intro>.*?)</p>\s*',
        html, re.S)
    need(m, f"{rel}: events index head skeleton not found")
    crumbs, h1, intro = m.group("crumbs"), m.group("h1"), m.group("intro")
    rest = html[m.end():]

    um = re.match(r'<ul class="events">(?P<items>.*?)</ul>\s*', rest, re.S)
    need(um, f"{rel}: events list not found")
    items = re.findall(r"<li>.*?</li>", um.group("items"), re.S)
    need(bool(items), f"{rel}: no items in events list")

    month_re = re.compile(r'<span class="meta">(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day \d{1,2} ('
                          + "|".join(MONTHS) + r') (\d{4}) ')
    blocks = []
    cur_month = None
    cur_items = []
    for li in items:
        mm = month_re.search(li)
        need(mm, f"{rel}: cannot read month from item {li[:140]!r}")
        mon = f"{mm.group(1)} {mm.group(2)}"
        if mon != cur_month:
            if cur_items:
                blocks.append((cur_month, cur_items))
            cur_month, cur_items = mon, []
        cur_items.append(li)
    if cur_items:
        blocks.append((cur_month, cur_items))

    built = []
    for mon, lis in blocks:
        built.append(f'<h2 class="month">{mon}</h2>\n<ul class="events">\n'
                     + "".join(lis) + '\n</ul>\n')
    rest = rest[um.end():]
    rest = rest.replace('<p class="small">', '<p class="seelinks">')

    head = (
        '<main>\n'
        f'<p class="crumbs">{crumbs}</p>\n'
        '<section class="hero" aria-labelledby="pagetitle">\n'
        '<p class="eyebrow">All events</p>\n'
        f'<h1 id="pagetitle">{h1}</h1>\n'
        f'<p class="lede">{intro}</p>\n'
        '</section>\n'
    )
    html = html[:m.start()] + head + "\n".join(built) + rest
    html = swap_header_footer(html, rel)
    html = swap_style(html, rel)
    return html


def restyle_submit(html: str, rel: str) -> str:
    m = re.search(r'<article class="card">\n<h1>(?P<h1>.*?)</h1>\n<p class="meta">(?P<meta>.*?)</p>\n', html, re.S)
    need(m, f"{rel}: submit head skeleton not found")
    h1, meta = m.group("h1"), m.group("meta")
    hero = (
        '<section class="hero" aria-labelledby="pagetitle">\n'
        '<p class="eyebrow">Submit an event</p>\n'
        f'<h1 id="pagetitle">{h1}</h1>\n'
        f'<p class="lede">{meta}</p>\n'
        '</section>\n'
        '<article class="card submitcard">\n'
    )
    html = html[:m.start()] + hero + html[m.end():]
    html = swap_header_footer(html, rel, current="submit")
    html = swap_style(html, rel)
    return html


LEGAL_EYEBROW = {"privacy": "Privacy", "terms": "Terms of use", "disclaimer": "Disclaimer"}


def restyle_legal(html: str, rel: str, kind: str) -> str:
    m = re.search(r'<article class="card">\s*<h1>(?P<h1>.*?)</h1>\s*<p class="meta">(?P<meta>.*?)</p>\s*',
                  html, re.S)
    need(m, f"{rel}: legal head skeleton not found")
    h1, meta = m.group("h1"), m.group("meta")
    hero = (
        '<section class="hero" aria-labelledby="pagetitle">\n'
        f'<p class="eyebrow">{LEGAL_EYEBROW[kind]}</p>\n'
        f'<h1 id="pagetitle">{h1}</h1>\n'
        f'<p class="lede">{meta}</p>\n'
        '</section>\n'
        '<article class="card legal">\n'
    )
    html = html[:m.start()] + hero + html[m.end():]
    html = swap_header_footer(html, rel)
    html = swap_style(html, rel)
    return html


def restyle_404(html: str, rel: str) -> str:
    need(OLD_HEADER in html, f"{rel}: old header not found")
    bm = re.search(r"<body>.*?</body>", html, re.S)
    need(bm, f"{rel}: no body")
    body = (
        "<body>\n" + topbar() + "\n\n<main>\n"
        '<section class="hero" aria-labelledby="pagetitle">\n'
        '<p class="eyebrow">404</p>\n'
        '<h1 id="pagetitle">That page is not here</h1>\n'
        '<p class="lede">The event may have been removed, or the address may have a typo.</p>\n'
        "</section>\n\n"
        '<section class="card">\n'
        '<p class="btnrow"><a class="btn" href="/">Browse the calendar</a> <a class="btn ghost" href="/events/">All 964 events</a> <a class="btn ghost" href="/about/">About this site</a></p>\n'
        '<p class="meta">If a link from this site brought you here, write to\n'
        '<a href="mailto:info@nzproevents.co.nz">info@nzproevents.co.nz</a> and we will fix it.</p>\n'
        "</section>\n</main>\n\n" + FOOTER + "\n</body>"
    )
    html = html[:bm.start()] + body + html[bm.end():]
    html = swap_style(html, rel)
    return html


def targets(root: str):
    out = []
    for rel, kind in (("submit/index.html", "submit"), ("events/index.html", "events_index"),
                      ("404.html", "404"), ("privacy/index.html", "privacy"),
                      ("terms/index.html", "terms"), ("disclaimer/index.html", "disclaimer")):
        p = os.path.join(root, rel)
        if os.path.isfile(p):
            out.append((rel, kind))
    ev = os.path.join(root, "events")
    if os.path.isdir(ev):
        for name in sorted(os.listdir(ev)):
            rel = f"events/{name}/index.html"
            if os.path.isfile(os.path.join(root, rel)):
                out.append((rel, "event"))
    for name in sorted(os.listdir(root)):
        if name.endswith("-events") and name not in ("events", "free-events"):
            rel = f"{name}/index.html"
            if os.path.isfile(os.path.join(root, rel)):
                out.append((rel, "category"))
    return out


def is_restyled(html: str) -> bool:
    return DESIGN_MARKER in html and OLD_GRADIENT not in html


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    flags = {a for a in argv[1:] if a.startswith("--")}
    root = args[0] if args else "."
    check = "--check" in flags
    todo = targets(root)
    counts = {}
    skipped = 0
    bad = []
    for rel, kind in todo:
        p = os.path.join(root, rel)
        with open(p, "r", encoding="utf-8") as fh:
            html = fh.read()
        counts[kind] = counts.get(kind, 0) + 1
        if check:
            if not is_restyled(html):
                bad.append(rel)
            continue
        if is_restyled(html):
            skipped += 1
            continue
        try:
            if kind == "event":
                new = restyle_event(html, rel)
            elif kind == "category":
                new = restyle_category(html, rel)
            elif kind == "events_index":
                new = restyle_events_index(html, rel)
            elif kind == "submit":
                new = restyle_submit(html, rel)
            elif kind == "404":
                new = restyle_404(html, rel)
            else:
                new = restyle_legal(html, rel, kind)
        except RestyleError as exc:
            bad.append(str(exc))
            continue
        if not is_restyled(new):
            bad.append(f"{rel}: transform did not apply cleanly")
            continue
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(new)
    if check:
        print(f"checked {len(todo)} pages: {sum(counts.values())} targets "
              f"({', '.join(f'{k}={v}' for k, v in sorted(counts.items()))}); not restyled: {len(bad)}")
        for b in bad[:20]:
            print("  OLD:", b)
        return 0 if not bad else 1
    print(f"restyled {len(todo) - skipped - len(bad)} pages, skipped (already new) {skipped}; "
          f"by type: {', '.join(f'{k}={v}' for k, v in sorted(counts.items()))}")
    if bad:
        for b in bad[:30]:
            print("  FAIL:", b)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
