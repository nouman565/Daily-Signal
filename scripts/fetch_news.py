#!/usr/bin/env python3
"""
Zero-dependency RSS/Atom fetcher, story clusterer, and Groq AI summarizer
for The Daily Signal PWA.

Environment variables:
  GROQ_API_KEY  (optional, recommended) Free Groq API key for ultra-fast AI
                summaries and the 60-second executive brief.
                Falls back cleanly to RSS excerpts if unset.
  GROQ_MODEL    (optional) Defaults to llama-3.3-70b-versatile.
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

    # Rank: multi-source coverage boosts importance ("main main news"), then recency
    now_ts = dt.datetime.now(dt.timezone.utc).timestamp()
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


GROQ_MODELS = [
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
]


def fetch_article_excerpt(url: str) -> str:
    """Fetch opening paragraphs from an article URL when the RSS excerpt is thin."""
    raw = fetch_url(url)
    if not raw:
        return ""
    html_text = raw.decode("utf-8", errors="ignore")
    # Remove scripts, styles, nav, header, footer before extracting <p> tags
    cleaned = re.sub(r"<(script|style|nav|header|footer|aside)[^>]*>.*?</\1>", " ", html_text, flags=re.S | re.I)
    paragraphs = re.findall(r"<p[^>]*>(.*?)</p>", cleaned, flags=re.S | re.I)
    good: list[str] = []
    for p in paragraphs:
        txt = strip_html(p)
        if len(txt) >= 60 and not any(b in txt.lower() for b in ("cookie", "subscribe", "sign in", "all rights reserved")):
            good.append(txt)
        if sum(len(x) for x in good) >= 520 or len(good) >= 3:
            break
    return " ".join(good)[:600].strip()


def enrich_thin_excerpts(stories: list[dict[str, Any]]) -> None:
    """Upgrade short RSS snippets by extracting opening paragraphs from the source articles."""
    thin = [s for s in stories if len(s.get("summary", "")) < 220]
    if not thin:
        return
    print(f"Extracting article details for {len(thin)} short RSS items...")

    def _fill(story: dict[str, Any]) -> None:
        excerpt = fetch_article_excerpt(story["url"])
        if len(excerpt) > len(story.get("summary", "")):
            story["summary"] = excerpt

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_fill, thin))


def call_github_models_json(prompt: str, token: str, model: str = "openai/gpt-4o-mini") -> dict[str, Any] | None:
    """Call GitHub Models inference API using the built-in GITHUB_TOKEN."""
    url = "https://models.github.ai/inference/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": "You are a precise news editor. Return ONLY valid JSON."},
            {"role": "user", "content": prompt},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        text = body["choices"][0]["message"]["content"]
        return _extract_json_object(text)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="ignore")[:200]
        print(f"  [warn] GitHub Models ({model}) HTTP {exc.code}: {err_body}", file=sys.stderr)
        return None
    except Exception as exc:
        print(f"  [warn] GitHub Models ({model}) failed: {exc}", file=sys.stderr)
        return None


def call_openrouter_json(prompt: str, api_key: str, model: str = "openrouter/free") -> dict[str, Any] | None:
    """Call OpenRouter free router API requesting JSON output."""
    url = "https://openrouter.ai/api/v1/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": "You are a precise news editor. Return ONLY valid JSON, no markdown."},
            {"role": "user", "content": prompt},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "HTTP-Referer": "https://news.increify.com",
            "X-Title": "The Daily Signal",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        text = body["choices"][0]["message"]["content"]
        return _extract_json_object(text)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="ignore")[:200]
        print(f"  [warn] OpenRouter ({model}) HTTP {exc.code}: {err_body}", file=sys.stderr)
        return None
    except Exception as exc:
        print(f"  [warn] OpenRouter ({model}) failed: {exc}", file=sys.stderr)
        return None


def discover_groq_models(api_key: str) -> list[str]:
    """Query Groq's /models endpoint so we only use models active on this account."""
    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/models",
        headers={"Authorization": f"Bearer {api_key}", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        ids = [m["id"] for m in data.get("data", []) if isinstance(m, dict) and m.get("id")]
        skip = ("whisper", "guard", "tts", "playai", "orpheus", "embed", "safeguard", "distil-whisper")
        chat_ids = [mid for mid in ids if not any(s in mid.lower() for s in skip)]
        # Prefer strong general-purpose instruct/chat models first
        def _rank(mid: str) -> tuple[int, str]:
            m = mid.lower()
            for idx, pat in enumerate(("llama-3.3", "llama-4", "qwen", "gpt-oss", "llama", "deepseek", "gemma")):
                if pat in m:
                    return (idx, mid)
            return (99, mid)

        chat_ids.sort(key=_rank)
        if chat_ids:
            print(f"  Discovered Groq models: {', '.join(chat_ids[:5])}")
        return chat_ids or GROQ_MODELS
    except Exception as exc:
        print(f"  [warn] Could not list Groq models: {exc}", file=sys.stderr)
        return GROQ_MODELS


def _extract_json_object(text: str) -> dict[str, Any]:
    """Parse raw JSON or JSON wrapped in markdown fences."""
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.S)
        if match:
            return json.loads(match.group(0))
        raise


def call_groq_json(prompt: str, api_key: str, candidates: list[str], start_idx: int = 0) -> dict[str, Any] | None:
    """Call Groq OpenAI-compatible API requesting JSON output, rotating models to avoid OTPM limits."""
    url = "https://api.groq.com/openai/v1/chat/completions"
    ordered = candidates[start_idx % len(candidates):] + candidates[:start_idx % len(candidates)]

    for attempt in range(2):
        for candidate in ordered:
            payload = {
                "model": candidate,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": "You are a precise news editor. Always return valid JSON."},
                    {"role": "user", "content": prompt},
                ],
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": USER_AGENT,
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                text = body["choices"][0]["message"]["content"]
                return _extract_json_object(text)
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="ignore")[:200]
                print(f"  [warn] Groq ({candidate}) HTTP {exc.code}: {err_body}", file=sys.stderr)
                if exc.code in (400, 404, 429, 503):
                    time.sleep(1)
                    continue
                return None
            except Exception as exc:
                print(f"  [warn] Groq ({candidate}) failed: {exc}", file=sys.stderr)
                continue

        if attempt == 0:
            print("  [info] Waiting 25s for Groq per-minute rate limit to reset...", file=sys.stderr)
            time.sleep(25)

    print("  [warn] Groq models unavailable; using RSS fallback.", file=sys.stderr)
    return None


def enrich_with_ai(
    stories: list[dict[str, Any]],
    sections_meta: dict[str, str],
    provider: str,
    api_key: str,
    candidates: list[str],
) -> tuple[list[dict[str, str]], dict[str, str] | None]:
    """
    Generate:
      1) Detailed short summaries (all key facts/numbers/why it matters) per story
      2) 60-second Executive Brief (4 bullets)
      3) Idea / Startup of the Day spotlight
    """
    def _call(prompt: str, batch_idx: int = 0) -> dict[str, Any] | None:
        if provider == "github":
            return call_github_models_json(prompt, api_key, candidates[0])
        if provider == "openrouter":
            return call_openrouter_json(prompt, api_key, candidates[0])
        return call_groq_json(prompt, api_key, candidates, start_idx=batch_idx)

    # Summarize in batches of 10 stories, rotating models per batch to stay under per-minute limits
    for batch_idx, i in enumerate(range(0, len(stories), 10)):
        batch = stories[i : i + 10]
        compact_input = [
            {
                "id": s["id"],
                "section": sections_meta.get(s["sectionId"], s["sectionId"]),
                "title": s["title"],
                "source": s["source"],
                "excerpt": s["summary"][:400],
            }
            for s in batch
        ]
        prompt = (
            "You are an elite, neutral news editor preparing a daily English briefing for a reader in Pakistan "
            "interested in Pakistan national news, world affairs, AI, startups, finance, and big innovations.\n"
            "For each story below, write a crisp, factual 2-sentence summary that includes all concrete details "
            "available (who, what, numbers, dates, and why it matters). Do not invent facts.\n"
            "Return JSON strictly matching: {\"summaries\": {\"<id>\": \"<detailed summary>\"}}\n\n"
            f"Stories:\n{json.dumps(compact_input, ensure_ascii=False)}"
        )
        res = _call(prompt, batch_idx=batch_idx)
        if res and isinstance(res.get("summaries"), dict):
            for s in batch:
                new_sum = res["summaries"].get(s["id"])
                if isinstance(new_sum, str) and len(new_sum.strip()) > 20:
                    s["summary"] = new_sum.strip()

    # Generate 60-second Executive Brief + Idea/Startup Spotlight
    top_candidates = []
    for sec in ("pakistan", "world", "business", "ai", "startups", "innovations", "ideas"):
        sec_stories = [s for s in stories if s["sectionId"] == sec][:3]
        for s in sec_stories:
            top_candidates.append(
                {
                    "id": s["id"],
                    "section": sec,
                    "title": s["title"],
                    "summary": s["summary"][:300],
                }
            )

    brief_prompt = (
        "Based on today's top stories below, create:\n"
        "1. 'executiveBrief': exactly 4 concise, high-signal bullets covering: "
        "(a) Top Pakistan story, (b) Top World story, (c) Top AI/Tech shift, (d) Top Startup/Innovation/Finance story. "
        "Each item must have 'tag' (short 1-2 word label), 'headline', and 'detail' (1-2 sentences with key facts).\n"
        "2. 'spotlight': pick the single most interesting startup, unique idea, or big innovation story from the list "
        "and explain 'title', 'storyId', 'whatItIs' (1-2 sentences), and 'whyItMatters' (1-2 sentences).\n"
        "Return JSON with keys 'executiveBrief' (array) and 'spotlight' (object).\n\n"
        f"Candidates:\n{json.dumps(top_candidates, ensure_ascii=False)}"
    )
    meta_res = _call(brief_prompt, batch_idx=len(candidates) - 1)
    if meta_res:
        brief = meta_res.get("executiveBrief")
        spotlight = meta_res.get("spotlight")
        if isinstance(brief, list) and len(brief) >= 2:
            return brief[:4], spotlight if isinstance(spotlight, dict) else None

    return build_fallback_meta(stories)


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

    openrouter_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    openrouter_model = os.environ.get("OPENROUTER_MODEL", "openrouter/free").strip() or "openrouter/free"
    github_token = os.environ.get("GITHUB_TOKEN", "").strip()
    github_model = os.environ.get("GITHUB_AI_MODEL", "openai/gpt-4o-mini").strip() or "openai/gpt-4o-mini"
    groq_key = os.environ.get("GROQ_API_KEY", "").strip()
    custom_model = os.environ.get("GROQ_MODEL", "").strip()

    if openrouter_key and all_stories:
        print(f"Enriching {len(all_stories)} stories with OpenRouter ({openrouter_model})...")
        executive_brief, spotlight = enrich_with_ai(all_stories, sections_meta, "openrouter", openrouter_key, [openrouter_model])
        summarizer_mode = f"ai:{openrouter_model}"
    elif github_token and all_stories:
        print(f"Enriching {len(all_stories)} stories with GitHub Models ({github_model})...")
        executive_brief, spotlight = enrich_with_ai(all_stories, sections_meta, "github", github_token, [github_model])
        summarizer_mode = f"ai:github/{github_model}"
    elif groq_key and all_stories:
        discovered = discover_groq_models(groq_key)
        candidates = ([custom_model] + [m for m in discovered if m != custom_model]) if custom_model else discovered
        print(f"Enriching {len(all_stories)} stories with Groq ({candidates[0]})...")
        executive_brief, spotlight = enrich_with_ai(all_stories, sections_meta, "groq", groq_key, candidates)
        summarizer_mode = f"ai:groq/{candidates[0]}"
    else:
        print("No AI key set; using enriched article excerpts & deterministic brief.")
        executive_brief, spotlight = build_fallback_meta(all_stories)
        summarizer_mode = "article-excerpt"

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
