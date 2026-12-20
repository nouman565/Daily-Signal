#!/usr/bin/env python3
"""
Zero-dependency RSS/Atom fetcher, story clusterer, and full-article summary
extractor for The Daily Signal PWA (100% free, zero AI / zero API keys).
"""

from __future__ import annotations

import datetime as dt
import email.utils
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config" / "feeds.json"
OUTPUT_PATH = ROOT_DIR / "data" / "edition.json"

USER_AGENT = "TheDailySignal/1.0 (+https://github.com/daily-signal)"
REQUEST_TIMEOUT = 8
MAX_STORY_AGE_HOURS = 12
FALLBACK_AGE_HOURS = 24

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
    "he", "in", "is", "it", "its", "of", "on", "or", "that", "the", "to",
    "was", "were", "will", "with", "over", "after", "amid", "into", "says",
    "say", "new", "more", "than", "how", "why", "what", "who", "this",
}


def strip_html(raw: str) -> str:
    """Remove HTML tags, decode entities, and collapse whitespace."""
    if not raw:
        return ""
    text = re.sub(r"<script[^>]*>.*?</script>", " ", raw, flags=re.S | re.I)
    text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def clean_google_news_title(title: str, source_hint: str) -> tuple[str, str]:
    """Google News RSS appends ' - Publisher Name' to titles; split it cleanly."""
    if "Google News" in source_hint and " - " in title:
        parts = title.rsplit(" - ", 1)
        if len(parts) == 2 and len(parts[1]) < 60:
            return parts[0].strip(), parts[1].strip()
    return title, source_hint


def parse_date(raw: str | None) -> dt.datetime:
    """Parse RFC 2822 or ISO 8601 dates into UTC datetime."""
    now = dt.datetime.now(dt.timezone.utc)
    if not raw:
        return now
    raw = raw.strip()
    try:
        parsed = email.utils.parsedate_to_datetime(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        pass
    try:
        iso = raw.replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(iso)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        return now


def normalize_for_similarity(title: str) -> str:
    """Normalize headline text for cross-source clustering."""
    words = re.findall(r"[a-z0-9]+", title.lower())
    filtered = [w for w in words if w not in STOPWORDS and len(w) > 1]
    return " ".join(filtered)


def titles_match(a: str, b: str) -> bool:
    """Return True if two headlines likely describe the same story."""
    na = normalize_for_similarity(a)
    nb = normalize_for_similarity(b)
    if not na or not nb:
        return False
    tokens_a = set(na.split())
    tokens_b = set(nb.split())
    overlap = len(tokens_a & tokens_b)
    min_len = min(len(tokens_a), len(tokens_b))
    if min_len >= 3 and overlap / min_len >= 0.6:
        return True
    return SequenceMatcher(None, na, nb).ratio() >= 0.72


def fetch_url(url: str) -> bytes | None:
    """Fetch URL bytes with a polite User-Agent and timeout."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            return resp.read()
    except Exception as exc:
        print(f"  [warn] Failed to fetch {url}: {exc}", file=sys.stderr)
        return None


def local_name(tag: str) -> str:
    """Strip XML namespace prefix."""
    return tag.split("}", 1)[-1] if "}" in tag else tag


def child_text(elem: ET.Element, names: tuple[str, ...]) -> str:
    """Return first non-empty text among candidate child tag names."""
    for child in elem:
        if local_name(child.tag) in names:
            txt = "".join(child.itertext()).strip()
            if txt:
                return txt
    return ""


def parse_feed(xml_bytes: bytes, source_name: str) -> list[dict[str, Any]]:
    """Parse RSS 2.0, Atom, or RDF XML into normalized item dicts."""
    items: list[dict[str, Any]] = []
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        print(f"  [warn] XML parse error for {source_name}: {exc}", file=sys.stderr)
        return items

    root_tag = local_name(root.tag).lower()
    raw_entries: list[ET.Element] = []

    if root_tag == "feed":
        raw_entries = [el for el in root if local_name(el.tag) == "entry"]
    else:
        for el in root.iter():
            if local_name(el.tag) == "item":
                raw_entries.append(el)

    for entry in raw_entries[:25]:
        raw_title = strip_html(child_text(entry, ("title",)))
        if not raw_title:
            continue

        link = ""
        for child in entry:
            cname = local_name(child.tag)
            if cname == "link":
                href = child.attrib.get("href", "").strip()
                rel = child.attrib.get("rel", "alternate")
                if href and rel in ("alternate", ""):
                    link = href
                    break
                if not link and child.text and child.text.strip():
                    link = child.text.strip()
        if not link:
            link = child_text(entry, ("guid", "id"))
        if not link.startswith("http"):
            continue

        desc = child_text(entry, ("encoded", "content", "summary", "description"))
        clean_desc = strip_html(desc)
        # Remove common boilerplate like "The post ... appeared first on ..."
        clean_desc = re.sub(r"The post .*? appeared first on .*?\.?$", "", clean_desc).strip()

        date_raw = child_text(entry, ("pubDate", "published", "updated", "date"))
        pub_dt = parse_date(date_raw)

        title, publisher = clean_google_news_title(raw_title, source_name)
        items.append(
            {
                "title": title,
                "url": link,
                "source": publisher,
                "publishedAt": pub_dt.isoformat(),
                "timestamp": pub_dt.timestamp(),
                "rawSummary": clean_desc[:900],
            }
        )

    return items


def cluster_and_rank(items: list[dict[str, Any]], section_id: str, max_items: int) -> list[dict[str, Any]]:
    """Group duplicate stories across sources and rank by coverage + recency."""
    # Sort newest first before clustering
    items.sort(key=lambda x: x["timestamp"], reverse=True)
    clusters: list[dict[str, Any]] = []

    for item in items:
        matched = None
        for cluster in clusters:
            if titles_match(item["title"], cluster["title"]):
                matched = cluster
                break

        if matched is None:
            story_id = hashlib.sha1(f"{section_id}:{item['title']}".encode("utf-8")).hexdigest()[:12]
            clusters.append(
                {
                    "id": story_id,
                    "sectionId": section_id,
                    "title": item["title"],
                    "url": item["url"],
                    "source": item["source"],
                    "publishedAt": item["publishedAt"],
                    "timestamp": item["timestamp"],
                    "summary": item["rawSummary"],
                    "coveredBy": [
                        {"source": item["source"], "url": item["url"]}
                    ],
                }
            )
        else:
            existing_sources = {c["source"] for c in matched["coveredBy"]}
            if item["source"] not in existing_sources:
                matched["coveredBy"].append({"source": item["source"], "url": item["url"]})
            # Keep the richer summary if the new one is more informative
            if len(item["rawSummary"]) > len(matched["summary"]) and len(matched["summary"]) < 180:
                matched["summary"] = item["rawSummary"]
            if item["timestamp"] > matched["timestamp"]:
                matched["timestamp"] = item["timestamp"]
                matched["publishedAt"] = item["publishedAt"]

    # Keep only fresh stories (<= 12h old; if a section has < 2 stories, allow up to 24h)
    now_ts = dt.datetime.now(dt.timezone.utc).timestamp()
    fresh = [c for c in clusters if (now_ts - c["timestamp"]) <= MAX_STORY_AGE_HOURS * 3600]
    if len(fresh) < 2:
        fresh = [c for c in clusters if (now_ts - c["timestamp"]) <= FALLBACK_AGE_HOURS * 3600]
    clusters = fresh

    # Rank: multi-source coverage boosts importance ("main main news"), then recency
    for c in clusters:
        age_hours = max(0.0, (now_ts - c["timestamp"]) / 3600.0)
        coverage_bonus = (len(c["coveredBy"]) - 1) * 18.0
        c["_score"] = coverage_bonus - age_hours

    clusters.sort(key=lambda x: x["_score"], reverse=True)
    selected = clusters[:max_items]
    for c in selected:
        c.pop("_score", None)
        c.pop("timestamp", None)
        if not c["summary"]:
            c["summary"] = f"Reported by {c['source']}. Open the source article for full coverage."
    return selected


def clean_sentence_summary(text: str, max_chars: int = 480) -> str:
    """Trim text cleanly at a sentence boundary without cutting off mid-word."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= max_chars:
        return text
    chunk = text[:max_chars]
    last_end = max(chunk.rfind(". "), chunk.rfind("! "), chunk.rfind("? "))
    if last_end > 140:
        return chunk[: last_end + 1].strip()
    last_space = chunk.rfind(" ")
    return (chunk[:last_space] if last_space > 100 else chunk).strip() + "..."


def _extract_meta_description(html_text: str) -> str:
    """Extract og:description or meta description if present."""
    for attr in (
        r'property=["\']og:description["\']',
        r'name=["\']description["\']',
        r'name=["\']twitter:description["\']',
    ):
        m = re.search(
            rf'<meta[^>]+{attr}[^>]+content=["\']([^"\']+)["\']',
            html_text,
            flags=re.I,
        )
        if not m:
            m = re.search(
                rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+{attr}',
                html_text,
                flags=re.I,
            )
        if m:
            desc = strip_html(m.group(1))
            if len(desc) >= 60:
                return desc
    return ""


def fetch_article_excerpt(url: str) -> str:
    """Fetch meta description + opening paragraphs from an article URL."""
    raw = fetch_url(url)
    if not raw:
        return ""
    html_text = raw.decode("utf-8", errors="ignore")
    meta_desc = _extract_meta_description(html_text)

    # Remove scripts, styles, nav, header, footer before extracting <p> tags
    cleaned = re.sub(r"<(script|style|nav|header|footer|aside)[^>]*>.*?</\1>", " ", html_text, flags=re.S | re.I)
    paragraphs = re.findall(r"<p[^>]*>(.*?)</p>", cleaned, flags=re.S | re.I)
    boilerplate = ("cookie", "subscribe", "sign in", "all rights reserved", "newsletter", "advertisement", "read more:")
    good: list[str] = []
    for p in paragraphs:
        txt = strip_html(p)
        if len(txt) >= 55 and not any(b in txt.lower() for b in boilerplate):
            if meta_desc and txt[:40].lower() in meta_desc.lower():
                continue
            good.append(txt)
        if sum(len(x) for x in good) >= 480 or len(good) >= 3:
            break

    combined = f"{meta_desc} {' '.join(good)}".strip() if meta_desc else " ".join(good).strip()
    return clean_sentence_summary(combined, max_chars=500)


def enrich_thin_excerpts(stories: list[dict[str, Any]]) -> None:
    """Upgrade short RSS snippets by extracting opening paragraphs from the source articles."""
    targets = [
        s for s in stories
        if len(s.get("summary", "")) < 280 and "news.google.com" not in s.get("url", "")
    ]
    if not targets:
        return
    print(f"Extracting detailed summaries from {len(targets)} articles...")

    def _fill(story: dict[str, Any]) -> None:
        excerpt = fetch_article_excerpt(story["url"])
        if len(excerpt) > len(story.get("summary", "")):
            story["summary"] = excerpt

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(_fill, targets))

    for s in stories:
        s["summary"] = clean_sentence_summary(s.get("summary", ""), max_chars=500)


def build_fallback_meta(
    stories: list[dict[str, Any]],
) -> tuple[list[dict[str, str]], dict[str, str] | None]:
    """Build Executive Brief and Spotlight deterministically when no AI key is used."""
    picks = [
        ("Pakistan", "pakistan"),
        ("World", "world"),
        ("AI & Tech", "ai"),
        ("Startups & Ideas", "startups"),
    ]
    brief: list[dict[str, str]] = []
    for tag, sec_id in picks:
        match = next((s for s in stories if s["sectionId"] == sec_id), None)
        if match:
            brief.append(
                {
                    "tag": tag,
                    "headline": match["title"],
                    "detail": match["summary"][:220],
                    "storyId": match["id"],
                }
            )

    spotlight_story = next(
        (s for s in stories if s["sectionId"] in ("ideas", "startups", "innovations")),
        None,
    )
    spotlight = None
    if spotlight_story:
        spotlight = {
            "storyId": spotlight_story["id"],
            "title": spotlight_story["title"],
            "whatItIs": spotlight_story["summary"][:260],
            "whyItMatters": f"Featured from {spotlight_story['source']} in today's innovation & startup radar.",
            "url": spotlight_story["url"],
            "source": spotlight_story["source"],
        }
    return brief, spotlight


def main() -> int:
    if not CONFIG_PATH.exists():
        print(f"Missing config: {CONFIG_PATH}", file=sys.stderr)
        return 1

    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    all_stories: list[dict[str, Any]] = []
    sections_output: list[dict[str, Any]] = []
    sections_meta: dict[str, str] = {}

    for sec in config["sections"]:
        sec_id = sec["id"]
        sections_meta[sec_id] = sec["label"]
        print(f"Fetching section: {sec['label']}...")
        raw_items: list[dict[str, Any]] = []

        def _fetch_one(feed: dict[str, str]) -> tuple[str, list[dict[str, Any]]]:
            xml_bytes = fetch_url(feed["url"])
            return feed["name"], parse_feed(xml_bytes, feed["name"]) if xml_bytes else []

        with ThreadPoolExecutor(max_workers=4) as pool:
            for fname, parsed in pool.map(_fetch_one, sec["feeds"]):
                if parsed:
                    raw_items.extend(parsed)
                    print(f"  + {fname}: {len(parsed)} items")

        clustered = cluster_and_rank(raw_items, sec_id, sec.get("maxItems", 6))
        all_stories.extend(clustered)
        sections_output.append(
            {
                "id": sec_id,
                "group": sec["group"],
                "label": sec["label"],
                "description": sec["description"],
                "count": len(clustered),
            }
        )

    enrich_thin_excerpts(all_stories)
    executive_brief, spotlight = build_fallback_meta(all_stories)
    summarizer_mode = "article-extractor"

    pkt_tz = dt.timezone(dt.timedelta(hours=5))
    now_pkt = dt.datetime.now(pkt_tz)
    edition_period = "Morning Edition" if now_pkt.hour < 15 else "Evening Edition"

    edition = {
        "title": config.get("editionTitle", "The Daily Signal"),
        "generatedAt": now_pkt.isoformat(),
        "dateLabel": now_pkt.strftime("%A, %B %d, %Y"),
        "timeLabel": now_pkt.strftime("%I:%M %p PKT"),
        "editionPeriod": edition_period,
        "summarizerMode": summarizer_mode,
        "executiveBrief": executive_brief,
        "spotlight": spotlight,
        "sections": sections_output,
        "stories": all_stories,
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(edition, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {len(all_stories)} stories to {OUTPUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
