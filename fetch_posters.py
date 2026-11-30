"""
Publishes posters of upcoming PUBLIC events from a whitelist of VRChat groups
for the in-world Poster Board. No VRChat login needed.

Output:
    site/events.json
    site/poster_0.png ... poster_5.png

Settings (GitHub repo -> Settings -> Secrets and variables -> Actions -> Variables):
    VRC_GROUPS    required: group IDs separated by commas, e.g.
                  grp_aaaaaaaa-1111-2222-3333-444444444444, grp_bbbbbbbb-...
                  (the grp_... part of the group's page URL on vrchat.com)
    VRC_CONTACT   your email or Discord, sent in the User-Agent (VRChat asks for this)
    MAX_POSTERS   default 6, must match the number of slots on the board
"""

import io
import json
import os
import sys
import shutil
import time
import datetime as dt

import requests
from PIL import Image, ImageDraw, ImageFont

API = "https://api.vrchat.cloud/api/1"
OUT = "site"
MAX_SIDE = 1280   # posters are shrunk to this; VRChat's limit is 2048
MAX_PAGES = 30    # safety limit when paging through discover (100 events per page)

groups = {g.strip() for g in os.environ.get("VRC_GROUPS", "").replace("\n", ",").split(",") if g.strip()}
if not groups:
    sys.exit("VRC_GROUPS variable is empty. Add your whitelisted grp_... IDs, separated by commas.")

max_posters = int(os.environ.get("MAX_POSTERS", "6") or 6)
contact = os.environ.get("VRC_CONTACT", "").strip() or "no-contact-given"

s = requests.Session()
s.headers["User-Agent"] = f"VRCPosterBoard/1.0 {contact}"


def parse_time(value):
    if not value:
        return None
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def discover(scope):
    """Yields public events from VRChat's discover feed, soonest first."""
    cursor = None
    for _ in range(MAX_PAGES):
        params = {"scope": scope, "n": 100}
        if scope == "upcoming":
            params["upcomingSort"] = "startTime_ascending"
        if cursor:
            params["nextCursor"] = cursor
        r = s.get(f"{API}/calendar/discover", params=params, timeout=30)
        if r.status_code == 401:
            sys.exit("VRChat now requires login for the discover feed. Tell Claude, it needs the cookie version again.")
        r.raise_for_status()
        data = r.json()
        page = data.get("results", [])
        for ev in page:
            yield ev
        cursor = data.get("nextCursor")
        if not cursor or not page:
            return
        time.sleep(1)  # be polite to the API


def get_upcoming():
    now = dt.datetime.now(dt.timezone.utc)
    seen, events = set(), []

    # live first (already started), then upcoming
    for scope in ("live", "upcoming"):
        for ev in discover(scope):
            if ev.get("ownerId") not in groups:
                continue
            start, end = parse_time(ev.get("startsAt")), parse_time(ev.get("endsAt"))
            if not start:
                continue
            end = end or start
            if end < now or ev.get("isDraft") or ev.get("deletedAt"):
                continue
            key = (ev.get("id"), ev.get("startsAt"))
            if key in seen:
                continue
            seen.add(key)
            ev["_start"], ev["_end"] = start, end
            events.append(ev)
        if len(events) >= max_posters and scope == "upcoming":
            break

    events.sort(key=lambda e: e["_start"])
    return events[:max_posters]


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


def image_urls(ev):
    """Full-size file first, then the public resized image endpoint as a fallback."""
    urls = []
    if ev.get("imageUrl"):
        urls.append(ev["imageUrl"])
    if ev.get("imageId"):
        urls.append(f"{API}/image/{ev['imageId']}/1/1024")
    return urls


def get_poster(ev):
    for url in image_urls(ev):
        try:
            r = s.get(url, timeout=60)
            r.raise_for_status()
            img = Image.open(io.BytesIO(r.content)).convert("RGB")
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            return img
        except Exception as e:
            print(f"  image failed ({url}): {e}")
    return placeholder(ev.get("title"))


def main():
    print(f"Whitelisted groups: {len(groups)}")
    events = get_upcoming()
    print(f"Found {len(events)} upcoming events")

    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    open(os.path.join(OUT, ".nojekyll"), "w").close()

    out_events = []
    for i, ev in enumerate(events):
        print(f"  [{i}] {ev['_start']:%Y-%m-%d %H:%M} UTC  {ev.get('ownerName')}: {ev.get('title')}")
        get_poster(ev).save(os.path.join(OUT, f"poster_{i}.png"), optimize=True)
        out_events.append({
            "title": ev.get("title") or "",
            "group": ev.get("ownerName") or "",
            "start": int(ev["_start"].timestamp()),
            "end": int(ev["_end"].timestamp()),
        })

    with open(os.path.join(OUT, "events.json"), "w", encoding="utf-8") as f:
        json.dump({
            "updated": int(dt.datetime.now(dt.timezone.utc).timestamp()),
            "events": out_events,
        }, f, ensure_ascii=False, indent=1)

    with open(os.path.join(OUT, "index.html"), "w", encoding="utf-8") as f:
        f.write("<!doctype html><meta charset=utf-8><title>Posters</title><body style='background:#111;color:#eee;font-family:sans-serif'>")
        for i, e in enumerate(out_events):
            f.write(f"<p>{e['group']}: {e['title']}</p><img src='poster_{i}.png' style='max-width:480px'>")


if __name__ == "__main__":
    main()
