"""
Publishes posters of PUBLIC events from a whitelist of VRChat groups
for the in-world Poster Board. Reads each group's own calendar (needs a login cookie).

Upcoming events come first (soonest first). If there are fewer upcoming events
than slots, the empty slots are filled with the most recent past events.

Output:
    site/events.json
    site/poster_0.png ... poster_5.png

Settings (GitHub repo -> Settings -> Secrets and variables -> Actions):
  Secret:
    VRC_AUTH_COOKIE   value of the "auth" cookie from vrchat.com (required)
  Variables:
    VRC_GROUPS        required: group IDs separated by commas
                      (the grp_... part of the group's page address on vrchat.com)
    VRC_CONTACT       your email or Discord, sent in the User-Agent (VRChat asks for this)
    MAX_POSTERS       default 6, must match the number of slots on the board
    MONTHS_AHEAD      default 4, how many months ahead to look
    MONTHS_BACK       default 12, how many months back to look for past events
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
MAX_SIDE = 1280   # posters are shrunk to this; VRChat's limit is 2048
PAST_LABEL = "Past event"

auth = os.environ.get("VRC_AUTH_COOKIE", "").strip()
if auth.startswith("auth="):
    auth = auth[5:]
auth = auth.split(";")[0].strip()
if not auth:
    sys.exit("VRC_AUTH_COOKIE secret is empty. Copy the 'auth' cookie value from vrchat.com.")

# Pull every grp_... ID out of the variable, whatever separators or spaces were used
groups = sorted(set(re.findall(r"grp_[0-9a-fA-F-]{36}", os.environ.get("VRC_GROUPS", ""))))
if not groups:
    sys.exit("VRC_GROUPS has no valid grp_... IDs. Paste the IDs from the group page addresses, separated by commas.")

max_posters = int(os.environ.get("MAX_POSTERS", "6") or 6)
months_ahead = int(os.environ.get("MONTHS_AHEAD", "4") or 4)
months_back = int(os.environ.get("MONTHS_BACK", "12") or 12)
contact = os.environ.get("VRC_CONTACT", "").strip() or "no-contact-given"

s = requests.Session()
s.headers["User-Agent"] = f"VRCPosterBoard/1.0 {contact}"
s.cookies.set("auth", auth, domain="api.vrchat.cloud")
s.cookies.set("auth", auth, domain="vrchat.com")

# VRChat answers on two addresses; the working one is picked in check_login()
API_CANDIDATES = ["https://api.vrchat.cloud/api/1", "https://vrchat.com/api/1"]


def parse_time(value):
    if not value:
        return None
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def add_months(d, n):
    m = d.month - 1 + n
    return d.replace(year=d.year + m // 12, month=m % 12 + 1)


def check_login():
    global API
    print(f"Cookie length: {len(auth)}, starts with authcookie_: {auth.startswith('authcookie_')}")
    last = None
    for base in API_CANDIDATES:
        r = s.get(f"{base}/auth/user", timeout=30)
        print(f"Login check at {base}: HTTP {r.status_code}")
        if r.status_code == 200:
            data = r.json()
            if "requiresTwoFactorAuth" in data:
                print(f"  VRChat says 2FA is not finished: {data.get('requiresTwoFactorAuth')}")
                last = r
                continue
            API = base
            print(f"Logged in as {data.get('displayName', '?')} (using {base})")
            return
        print(f"  VRChat answered: {r.text[:300]}")
        last = r
    if last is not None and last.status_code == 200:
        sys.exit("This cookie hasn't finished 2FA. Log in fully on vrchat.com (with the code), then copy the auth cookie again.")
    sys.exit("VRChat refused the cookie on both addresses. Send Claude the 'VRChat answered' lines above.")


def fetch_group_month(group_id, month_start):
    results, offset = [], 0
    while True:
        r = s.get(f"{API}/calendar/{group_id}", params={
            "date": month_start.strftime("%Y-%m-%dT00:00:00.000Z"),
            "n": 100,
            "offset": offset,
        }, timeout=30)
        if r.status_code >= 400:
            print(f"    {month_start:%Y-%m}: HTTP {r.status_code} {r.text[:200]}")
            return results
        data = r.json()
        page = data.get("results", []) if isinstance(data, dict) else data
        results.extend(page)
        if not isinstance(data, dict) or not data.get("hasNext") or not page:
            return results
        offset += len(page)
        time.sleep(0.5)


def get_events(now):
    this_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    seen, upcoming, past = set(), [], []

    for g in groups:
        print(f"Group {g}")
        count = 0
        for i in range(-months_back, months_ahead + 1):
            month = add_months(this_month, i)
            for ev in fetch_group_month(g, month):
                start = parse_time(ev.get("startsAt"))
                if not start or ev.get("isDraft") or ev.get("deletedAt"):
                    continue
                if ev.get("accessType") != "public":
                    continue  # posters go on a public website, so only public events
                key = (ev.get("id"), ev.get("startsAt"))
                if key in seen:
                    continue
                seen.add(key)
                end = parse_time(ev.get("endsAt")) or start
                ev["_start"], ev["_end"] = start, end
                (upcoming if end >= now else past).append(ev)
                count += 1
            time.sleep(0.5)  # be polite to the API
        print(f"  {count} public events found")

    upcoming.sort(key=lambda e: e["_start"])             # soonest first
    past.sort(key=lambda e: e["_start"], reverse=True)   # most recent first

    chosen = [(e, False) for e in upcoming[:max_posters]]
    chosen += [(e, True) for e in past[:max_posters - len(chosen)]]
    print(f"Board: {sum(1 for _, p in chosen if not p)} upcoming + {sum(1 for _, p in chosen if p)} past")
    return chosen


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
    """Full-size file first, then the resized image endpoint as a fallback."""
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
    now = dt.datetime.now(dt.timezone.utc)
    check_login()
    print(f"Whitelisted groups: {len(groups)}")
    chosen = get_events(now)

    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    open(os.path.join(OUT, ".nojekyll"), "w").close()

    out_events = []
    for i, (ev, is_past) in enumerate(chosen):
        tag = "PAST " if is_past else ""
        group = ev.get("ownerName") or ""
        print(f"  [{i}] {tag}{ev['_start']:%Y-%m-%d %H:%M} UTC  {group}: {ev.get('title')}")
        get_poster(ev).save(os.path.join(OUT, f"poster_{i}.png"), optimize=True)
        out_events.append({
            "title": ev.get("title") or "",
            "group": f"{PAST_LABEL} | {group}" if is_past else group,
            "start": int(ev["_start"].timestamp()),
            "end": int(ev["_end"].timestamp()),
            "past": is_past,
        })

    with open(os.path.join(OUT, "events.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": int(now.timestamp()), "events": out_events},
                  f, ensure_ascii=False, indent=1)

    with open(os.path.join(OUT, "index.html"), "w", encoding="utf-8") as f:
        f.write("<!doctype html><meta charset=utf-8><title>Posters</title>"
                "<body style='background:#111;color:#eee;font-family:sans-serif;padding:20px'>")
        f.write(f"<p>Updated {now:%Y-%m-%d %H:%M} UTC &middot; {len(out_events)} on the board</p>")
        if not out_events:
            f.write("<p>No public events found for your groups. Check the Actions log.</p>")
        for i, e in enumerate(out_events):
            f.write(f"<p>{e['group']}: {e['title']}</p><img src='poster_{i}.png' style='max-width:480px'>")


if __name__ == "__main__":
    main()
