"""
Publishes posters of PUBLIC events from a whitelist of VRChat groups
for the in-world Poster Board. No VRChat login needed.

Upcoming events come first (soonest first). If there are fewer upcoming events
than slots, the empty slots are filled with the most recent past events.
Past events are remembered in history.json on your own GitHub Pages site,
so the history starts building from the first run.

Output:
    site/events.json
    site/history.json
    site/poster_0.png ... poster_5.png

Settings (GitHub repo -> Settings -> Secrets and variables -> Actions -> Variables):
    VRC_GROUPS    required: group IDs separated by commas, e.g.
                  grp_aaaaaaaa-1111-2222-3333-444444444444, grp_bbbbbbbb-...
                  (the grp_... part of the group's page URL on vrchat.com)
    VRC_CONTACT   your email or Discord, sent in the User-Agent (VRChat asks for this)
    MAX_POSTERS   default 6, must match the number of slots on the board
    DAYS_AHEAD    default 120, how far into the future to look
"""

import io
import json
import os
import re
import sys
import shutil
import time
import datetime as dt

import requests
from PIL import Image, ImageDraw, ImageFont

API = "https://api.vrchat.cloud/api/1"
OUT = "site"
MAX_SIDE = 1280       # posters are shrunk to this; VRChat's limit is 2048
MAX_PAGES = 80        # safety limit when paging through discover (100 events per page)
HISTORY_KEEP = 60     # how many events to remember
HISTORY_DAYS = 365    # forget past events older than this
PAST_LABEL = "Past event"

# Pull every grp_... ID out of the variable, whatever separators or spaces were used
groups = set(re.findall(r"grp_[0-9a-fA-F-]{36}", os.environ.get("VRC_GROUPS", "")))
if not groups:
    sys.exit("VRC_GROUPS has no valid grp_... IDs. Paste the IDs from the group page addresses, separated by commas.")

max_posters = int(os.environ.get("MAX_POSTERS", "6") or 6)
days_ahead = int(os.environ.get("DAYS_AHEAD", "120") or 120)
contact = os.environ.get("VRC_CONTACT", "").strip() or "no-contact-given"

s = requests.Session()
s.headers["User-Agent"] = f"VRCPosterBoard/1.0 {contact}"


def parse_time(value):
    if not value:
        return None
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def pages_url():
    """Your own GitHub Pages address, worked out from the repo name."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")  # e.g. "YourName/vrc-posters"
    if "/" not in repo:
        return None
    owner, name = repo.split("/", 1)
    if name.lower() == f"{owner.lower()}.github.io":
        return f"https://{owner.lower()}.github.io/"
    return f"https://{owner.lower()}.github.io/{name}/"


# ---------------------------------------------------------------- history

def load_history():
    base = pages_url()
    if not base:
        print("History: not running on GitHub, starting empty")
        return []
    try:
        r = requests.get(base + "history.json", timeout=30)
        if r.status_code == 404:
            print("History: none yet (first run), starting empty")
            return []
        r.raise_for_status()
        items = r.json().get("events", [])
        print(f"History: loaded {len(items)} remembered events")
        return items
    except Exception as e:
        print(f"History: couldn't load ({e}), starting empty")
        return []


def to_record(ev):
    """The small set of fields we remember about an event."""
    return {
        "id": ev.get("id"),
        "title": ev.get("title") or "",
        "group": ev.get("ownerName") or "",
        "ownerId": ev.get("ownerId"),
        "startsAt": ev.get("startsAt"),
        "endsAt": ev.get("endsAt") or ev.get("startsAt"),
        "imageUrl": ev.get("imageUrl"),
        "imageId": ev.get("imageId"),
    }


def merge_history(history, fresh, now):
    merged = {}
    for rec in history + fresh:  # fresh last, so new info wins
        if rec.get("ownerId") not in groups or not rec.get("startsAt"):
            continue
        merged[(rec.get("id"), rec.get("startsAt"))] = rec
    cutoff = now - dt.timedelta(days=HISTORY_DAYS)
    items = [r for r in merged.values() if parse_time(r["endsAt"]) >= cutoff]
    items.sort(key=lambda r: r["startsAt"], reverse=True)
    return items[:HISTORY_KEEP]


# ---------------------------------------------------------------- discover

def discover(scope, stop_after):
    """Yields public events from VRChat's discover feed, soonest first."""
    params = {"scope": scope, "n": 100}
    if scope == "upcoming":
        params["upcomingSort"] = "startTime_ascending"

    total = 0
    for page_no in range(1, MAX_PAGES + 1):
        r = s.get(f"{API}/calendar/discover", params=params, timeout=30)
        if r.status_code == 401:
            sys.exit("VRChat now requires login for the discover feed. Tell Claude, it needs the cookie version again.")
        if r.status_code >= 400:
            print(f"  [{scope}] page {page_no}: HTTP {r.status_code} {r.text[:200]}")
            return
        data = r.json()
        page = data.get("results", [])
        total += len(page)

        last = page[-1].get("startsAt") if page else "-"
        print(f"  [{scope}] page {page_no}: {len(page)} events, last starts {last}")

        for ev in page:
            yield ev

        cursor = data.get("nextCursor")
        if not cursor or not page:
            print(f"  [{scope}] end of feed after {total} events")
            return

        last_time = parse_time(last) if page else None
        if last_time and last_time > stop_after:
            print(f"  [{scope}] reached {days_ahead} days ahead, stopping")
            return

        # The cursor remembers the original filters, so send only the cursor now
        params = {"nextCursor": cursor, "n": 100}
        time.sleep(1)  # be polite to the API


def get_fresh(now):
    stop_after = now + dt.timedelta(days=days_ahead)
    seen, records = set(), []
    per_group = {g: 0 for g in groups}

    for scope in ("live", "upcoming"):
        print(f"Searching {scope} events...")
        for ev in discover(scope, stop_after):
            owner = ev.get("ownerId")
            if owner not in groups:
                continue
            start = parse_time(ev.get("startsAt"))
            if not start or start > stop_after or ev.get("isDraft") or ev.get("deletedAt"):
                continue
            key = (ev.get("id"), ev.get("startsAt"))
            if key in seen:
                continue
            seen.add(key)
            per_group[owner] += 1
            records.append(to_record(ev))

    print("Live/upcoming events found per group:")
    for g, count in per_group.items():
        print(f"  {g}: {count}")
    return records


def pick_for_board(history, now):
    upcoming = [r for r in history if parse_time(r["endsAt"]) >= now]
    past = [r for r in history if parse_time(r["endsAt"]) < now]
    upcoming.sort(key=lambda r: r["startsAt"])             # soonest first
    past.sort(key=lambda r: r["startsAt"], reverse=True)   # most recent first

    chosen = [(r, False) for r in upcoming[:max_posters]]
    free = max_posters - len(chosen)
    chosen += [(r, True) for r in past[:free]]
    print(f"Board: {len(chosen) - sum(p for _, p in chosen)} upcoming + {sum(p for _, p in chosen)} past")
    return chosen


# ---------------------------------------------------------------- images

def placeholder(title):
    img = Image.new("RGB", (1280, 720), (28, 24, 40))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=72)
    except TypeError:
        font = ImageFont.load_default()
    words, lines, line = (title or "Event").split(), [], ""
    for w in words:
        test = (line + " " + w).strip()
        if draw.textlength(test, font=font) > 1100 and line:
            lines.append(line)
            line = w
        else:
            line = test
    lines.append(line)
    lines = lines[:4]
    y = 360 - len(lines) * 45
    for ln in lines:
        x = (1280 - draw.textlength(ln, font=font)) / 2
        draw.text((x, y), ln, font=font, fill=(240, 230, 255))
        y += 90
    return img


def image_urls(rec):
    """Full-size file first, then the resized image endpoint as a fallback."""
    urls = []
    if rec.get("imageUrl"):
        urls.append(rec["imageUrl"])
    if rec.get("imageId"):
        urls.append(f"{API}/image/{rec['imageId']}/1/1024")
    return urls


def get_poster(rec):
    for url in image_urls(rec):
        try:
            r = s.get(url, timeout=60)
            r.raise_for_status()
            img = Image.open(io.BytesIO(r.content)).convert("RGB")
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            return img
        except Exception as e:
            print(f"  image failed ({url}): {e}")
    return placeholder(rec.get("title"))


# ---------------------------------------------------------------- main

def main():
    now = dt.datetime.now(dt.timezone.utc)
    print(f"Whitelisted groups: {len(groups)}")
    for g in sorted(groups):
        print(f"  {g}")

    history = merge_history(load_history(), get_fresh(now), now)
    chosen = pick_for_board(history, now)

    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    open(os.path.join(OUT, ".nojekyll"), "w").close()

    out_events = []
    for i, (rec, is_past) in enumerate(chosen):
        start, end = parse_time(rec["startsAt"]), parse_time(rec["endsAt"])
        tag = "PAST " if is_past else ""
        print(f"  [{i}] {tag}{start:%Y-%m-%d %H:%M} UTC  {rec['group']}: {rec['title']}")
        get_poster(rec).save(os.path.join(OUT, f"poster_{i}.png"), optimize=True)
        group_line = f"{PAST_LABEL} | {rec['group']}" if is_past else rec["group"]
        out_events.append({
            "title": rec["title"],
            "group": group_line,
            "start": int(start.timestamp()),
            "end": int(end.timestamp()),
            "past": is_past,
        })

    with open(os.path.join(OUT, "events.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": int(now.timestamp()), "events": out_events},
                  f, ensure_ascii=False, indent=1)

    with open(os.path.join(OUT, "history.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": int(now.timestamp()), "events": history},
                  f, ensure_ascii=False, indent=1)

    with open(os.path.join(OUT, "index.html"), "w", encoding="utf-8") as f:
        f.write("<!doctype html><meta charset=utf-8><title>Posters</title>"
                "<body style='background:#111;color:#eee;font-family:sans-serif;padding:20px'>")
        f.write(f"<p>Updated {now:%Y-%m-%d %H:%M} UTC &middot; {len(out_events)} on the board "
                f"&middot; {len(history)} remembered</p>")
        if not out_events:
            f.write("<p>No events found for your groups yet. Check the Actions log.</p>")
        for i, e in enumerate(out_events):
            f.write(f"<p>{e['group']}: {e['title']}</p><img src='poster_{i}.png' style='max-width:480px'>")


if __name__ == "__main__":
    main()
