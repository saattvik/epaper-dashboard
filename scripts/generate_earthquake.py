"""
Latest significant earthquakes (USGS) rendered as a 960x540 grayscale BMP
with a world map and a numbered list. No API key needed.
"""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 960, 540
IST = ZoneInfo("Asia/Kolkata")
# Magnitude 4.5+ over the past 7 days
FEED_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_week.geojson"
OUTPUT_PATH = Path("docs/current.bmp")
MANIFEST_PATH = Path("docs/current.json")
FONT_REGULAR = "fonts/OpenSans-Regular.ttf"
FONT_TITLE = "fonts/BebasNeue-Regular.ttf"
BLACK, DARK, MID, LIGHT, WHITE = 0, 55, 110, 185, 255
MAP = (22, 76, 938, 445)  # left, top, right, bottom
LAT_TOP, LAT_BOTTOM = 80, -65  # crop the mostly empty polar areas

# Natural Earth coastlines (public domain), downloaded once then reused
LAND_URL = ("https://raw.githubusercontent.com/nvkelso/natural-earth-vector/"
            "v5.1.2/geojson/ne_110m_land.geojson")
LAND_PATH = Path("assets/earthquake/ne_110m_land.geojson")


def load_font(path, size):
    for name in (path, "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default()


def fit_text(draw, text, font, max_width):
    if draw.textlength(text, font=font) <= max_width:
        return text
    while text and draw.textlength(text + "...", font=font) > max_width:
        text = text[:-1]
    return text + "..."


def fetch_quakes():
    """Return quakes from the USGS feed, newest first."""
    response = requests.get(FEED_URL, timeout=30)
    response.raise_for_status()
    quakes = []
    for feature in response.json()["features"]:
        props = feature["properties"]
        lon, lat = feature["geometry"]["coordinates"][:2]
        if props.get("mag") is None:
            continue
        quakes.append({
            "mag": props["mag"],
            "place": props.get("place") or "Unknown location",
            "time": datetime.fromtimestamp(props["time"] / 1000, IST),
            "lat": lat,
            "lon": lon,
        })
    return sorted(quakes, key=lambda q: q["time"], reverse=True)


def load_land():
    """Return land outlines as lists of (lon, lat), or [] if unavailable."""
    try:
        if not LAND_PATH.exists():
            response = requests.get(LAND_URL, timeout=30)
            response.raise_for_status()
            LAND_PATH.parent.mkdir(parents=True, exist_ok=True)
            LAND_PATH.write_bytes(response.content)
        rings = []
        for feature in json.loads(LAND_PATH.read_text(encoding="utf-8"))["features"]:
            shape = feature["geometry"]
            polygons = shape["coordinates"]
            if shape["type"] == "Polygon":
                polygons = [polygons]
            rings.extend(polygon[0] for polygon in polygons)
        return rings
    except (OSError, ValueError, KeyError, requests.RequestException) as error:
        print(f"WARNING: world map unavailable: {error}")
        return []


def map_xy(lon, lat):
    left, top, right, bottom = MAP
    lat = max(LAT_BOTTOM, min(LAT_TOP, lat))
    return (left + (lon + 180) / 360 * (right - left),
            top + (LAT_TOP - lat) / (LAT_TOP - LAT_BOTTOM) * (bottom - top))


def marker_position(x, y, placed):
    """Find a spot near (x, y) that does not cover another numbered marker."""
    offsets = [(0, 0)]
    for d in (22, 40, 58):
        offsets += [(-d, 0), (d, 0), (0, -d), (0, d),
                    (-d, -d), (d, -d), (-d, d), (d, d)]
    for dx, dy in offsets:
        px = max(MAP[0] + 11, min(MAP[2] - 11, x + dx))
        py = max(MAP[1] + 11, min(MAP[3] - 11, y + dy))
        if all((px - a) ** 2 + (py - b) ** 2 >= 21 ** 2 for a, b in placed):
            return px, py
    return x, y


def build_image(quakes, now, land):
    image = Image.new("L", (WIDTH, HEIGHT), WHITE)
    draw = ImageDraw.Draw(image)
    title = load_font(FONT_TITLE, 43)
    number = load_font(FONT_TITLE, 18)
    text = load_font(FONT_REGULAR, 14)
    small = load_font(FONT_REGULAR, 13)

    draw.text((22, 12), "EARTHQUAKES", font=title, fill=BLACK)
    draw.text((938, 30), "M4.5+  |  PAST 7 DAYS", font=text, fill=DARK, anchor="ra")
    draw.line((22, 66, 938, 66), fill=BLACK, width=3)

    for ring in land:
        draw.polygon([map_xy(lon, lat) for lon, lat in ring], fill=210, outline=MID)
    draw.rectangle(MAP, outline=MID)

    # Older quakes as small dots
    for q in quakes[6:]:
        x, y = map_xy(q["lon"], q["lat"])
        r = max(2, (q["mag"] - 4) * 2.5)
        draw.ellipse((x - r, y - r, x + r, y + r), fill=DARK)

    # Six most recent, numbered to match the list
    placed = []
    for index, q in enumerate(quakes[:6], start=1):
        x, y = map_xy(q["lon"], q["lat"])
        px, py = marker_position(x, y, placed)
        placed.append((px, py))
        if (px, py) != (x, y):
            draw.line((x, y, px, py), fill=BLACK)
            draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=BLACK)
        draw.ellipse((px - 10, py - 10, px + 10, py + 10), fill=BLACK, outline=WHITE)
        draw.text((px, py), str(index), font=number, fill=WHITE, anchor="mm")

    # List in two columns: 1-3 left, 4-6 right
    for index, q in enumerate(quakes[:6]):
        column, row = divmod(index, 3)
        x, y = 22 + column * 466, 464 + row * 19
        line = f"{index + 1}.  M{q['mag']:.1f}  {q['time']:%d %b %H:%M}  {q['place']}"
        draw.text((x, y), fit_text(draw, line, text, 440), font=text,
                  fill=BLACK, anchor="lm")
    if not quakes:
        draw.text((22, 464), "No earthquakes in the feed", font=text, fill=DARK)

    draw.text((22, 520), "Source: USGS  |  Map: Natural Earth  |  Times in IST",
              font=small, fill=DARK)
    draw.text((938, 520), f"UPDATED {now:%d %b %Y  %H:%M} IST",
              font=small, fill=DARK, anchor="ra")
    return image


def save(image):
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    image.save(OUTPUT_PATH, format="BMP")
    manifest = {
        "page": "earthquakes",
        "file": OUTPUT_PATH.name,
        "sha256": hashlib.sha256(OUTPUT_PATH.read_bytes()).hexdigest(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "width": WIDTH,
        "height": HEIGHT,
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def main():
    quakes = fetch_quakes()
    save(build_image(quakes, datetime.now(IST), load_land()))
    print(f"Saved {OUTPUT_PATH} ({len(quakes)} earthquakes)")


if __name__ == "__main__":
    main()