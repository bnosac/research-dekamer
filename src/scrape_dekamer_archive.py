#!/usr/bin/env python3
"""
Scrape the full De Kamer (Belgian federal parliament) video archive
from media.dekamer.be into a CSV file.

Two endpoints are used:
  1. Listing/search:  GET https://media.dekamer.be/api/archive/search?searchText=&from={N}&limit={M}
     -> paginated list of meetings (key, title, organ, stream, dates, ...)
  2. Detail:          GET https://media.dekamer.be/api/archive/{key}
     -> full record for one meeting, including manifestUrls.hls (playable video)
        and eventTable.topics[].events[] (speaker + timestamp = "who's talking when")

Usage:
    python scrape_dekamer_archive.py --out dekamer_archive.csv
    python scrape_dekamer_archive.py --out dekamer_archive.csv --limit 100   # quick test run
    python scrape_dekamer_archive.py --out dekamer_archive.csv --resume     # continue after interruption
"""

import argparse
import csv
import json
import sys
import time
from pathlib import Path

import requests

BASE = "https://media.dekamer.be/api/archive"
SEARCH_URL = f"{BASE}/search"
DETAIL_URL = BASE + "/{key}"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (research script; contact: you@example.com)",
    "Accept": "application/json",
}

PAGE_SIZE = 100          # items per listing request
REQUEST_DELAY = 0.5      # seconds between requests -- be polite to their server
RETRY_COUNT = 3
RETRY_BACKOFF = 3.0

CSV_FIELDS = [
    "key",
    "url",
    "title_nl",
    "title_fr",
    "topic",                 # concatenated eventTable topic titles (nl), '; '-joined
    "organ_code",
    "organ_description",
    "meeting_type",
    "meeting_nr",
    "room",
    "legislature",
    "institution",
    "start_time",
    "end_time",
    "status",
    "video_stream_path",     # relative path, e.g. "56/020168-U1990.mp4"
    "video_hls_url",         # playable/downloadable HLS manifest URL
    "annotation_xml",        # underlying XML annotation filename, if you want the raw transcript file too
    "speaker_sections_json", # full serialized timeline: [{topic, speaker, party, time}, ...]
    "num_speaker_turns",
]


def get_json(url, params=None, retries=RETRY_COUNT):
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, params=params, headers=HEADERS, timeout=30)
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as e:
            print(f"  [warn] request failed ({e}) — attempt {attempt}/{retries}", file=sys.stderr)
            if attempt < retries:
                time.sleep(RETRY_BACKOFF * attempt)
            else:
                raise


def fetch_all_keys(limit_total=None):
    """Paginate the search endpoint and return the list of summary items."""
    items = []
    frm = 0
    total = None
    while True:
        params = {"searchText": "", "from": frm, "limit": PAGE_SIZE}
        data = get_json(SEARCH_URL, params=params)
        batch = data.get("items", [])
        total = data.get("total", total)
        items.extend(batch)
        print(f"  fetched {len(items)}/{total} meeting summaries")
        if not batch:
            break
        frm += PAGE_SIZE
        if limit_total and len(items) >= limit_total:
            items = items[:limit_total]
            break
        if total is not None and frm >= total:
            break
        time.sleep(REQUEST_DELAY)
    return items


def title_value(title_list, lang):
    for t in title_list or []:
        if t.get("language") == lang and t.get("value"):
            return t["value"]
    return ""


def extract_topics(event_table):
    """Flatten eventTable into (topic_titles_nl, flat speaker list)."""
    topic_titles = []
    speaker_rows = []
    if not event_table:
        return topic_titles, speaker_rows

    for topic in event_table.get("topics", []):
        # topic title: prefer nl 'main'/'item' combo, fall back to whatever is there
        nl_title = None
        for t in topic.get("title", []):
            if t.get("language") == "nl":
                main = t.get("main", "")
                item = t.get("item", "")
                nl_title = " - ".join(p for p in (main, item) if p) or None
        if nl_title:
            topic_titles.append(nl_title)

        for ev in topic.get("events", []):
            speaker_rows.append(
                {
                    "topic": nl_title or "",
                    "speaker": ev.get("speaker", ""),
                    "party": ev.get("party", ""),
                    "time": ev.get("time", ""),
                }
            )
    return topic_titles, speaker_rows


def build_row(summary, detail):
    title_list = summary.get("title", [])
    organ = summary.get("organ", {}) or {}
    key = summary["key"]

    manifest = (detail or {}).get("manifestUrls", {}) or {}
    event_table = (detail or {}).get("eventTable")
    topic_titles, speaker_rows = extract_topics(event_table)

    return {
        "key": key,
        "url": f"https://media.dekamer.be/meeting/{key}",
        "title_nl": title_value(title_list, "nl"),
        "title_fr": title_value(title_list, "fr"),
        "topic": "; ".join(dict.fromkeys(topic_titles)),  # dedupe, preserve order
        "organ_code": organ.get("drsCode", ""),
        "organ_description": organ.get("drsDescription", ""),
        "meeting_type": summary.get("meetingType", ""),
        "meeting_nr": summary.get("meetingNr", ""),
        "room": summary.get("room", ""),
        "legislature": summary.get("legislature", ""),
        "institution": summary.get("institution", ""),
        "start_time": summary.get("startTime", ""),
        "end_time": summary.get("endTime", ""),
        "status": summary.get("status", ""),
        "video_stream_path": summary.get("stream", ""),
        "video_hls_url": manifest.get("hls", ""),
        "annotation_xml": summary.get("annotation", ""),
        "speaker_sections_json": json.dumps(speaker_rows, ensure_ascii=False),
        "num_speaker_turns": len(speaker_rows),
    }


def load_existing_keys(csv_path):
    """For --resume: figure out which keys are already written."""
    if not csv_path.exists():
        return set()
    keys = set()
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            keys.add(row["key"])
    return keys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="dekamer_archive.csv", help="output CSV path")
    ap.add_argument("--limit", type=int, default=None, help="cap total meetings fetched (for testing)")
    ap.add_argument("--resume", action="store_true", help="skip keys already present in --out")
    args = ap.parse_args()

    out_path = Path(args.out)
    existing_keys = load_existing_keys(out_path) if args.resume else set()
    write_header = not (args.resume and out_path.exists())

    print("Fetching meeting list...")
    summaries = fetch_all_keys(limit_total=args.limit)
    print(f"Total meetings to process: {len(summaries)}")

    mode = "a" if (args.resume and out_path.exists()) else "w"
    with out_path.open(mode, encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if write_header:
            writer.writeheader()

        for i, summary in enumerate(summaries, 1):
            key = summary["key"]
            if key in existing_keys:
                continue

            try:
                detail = get_json(DETAIL_URL.format(key=key))
            except requests.RequestException as e:
                print(f"  [error] giving up on {key}: {e}", file=sys.stderr)
                detail = None

            row = build_row(summary, detail)
            writer.writerow(row)
            f.flush()

            if i % 25 == 0 or i == len(summaries):
                print(f"  processed {i}/{len(summaries)} ({key})")

            time.sleep(REQUEST_DELAY)

    print(f"Done. Wrote to {out_path}")


if __name__ == "__main__":
    main()
