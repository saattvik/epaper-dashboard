"""
Bengaluru (BLR) flight departures dashboard.

Fetches flight records from Aviationstack's /flights endpoint (paging across
offsets when needed), selects up to five upcoming departures with scheduled
times in the future, formats full destination names, and renders a 960x540
grayscale BMP for the e-paper display.

Required environment variable:
    AVIATIONSTACK_API_KEY
"""

import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from PIL import Image, ImageDraw, ImageFont


# ============================================================
# Configuration
# ============================================================

WIDTH, HEIGHT = 960, 540
AIRPORT_IATA = "BLR"
AIRPORT_NAME = "KEMPEGOWDA INTERNATIONAL AIRPORT"
CITY_NAME = "BENGALURU"
IST = ZoneInfo("Asia/Kolkata")

AVIATIONSTACK_URL = "https://api.aviationstack.com/v1/flights"
API_LIMIT = 100
MAX_PAGES = 20  # Safety cap; each page costs one API request

OUTPUT_PATH = Path("docs/current.bmp")
MANIFEST_PATH = Path("docs/current.json")

# Matches the font paths used by the existing dashboard.
FONT_REGULAR = Path("fonts/OpenSans-Regular.ttf")
FONT_BOLD = Path("fonts/BebasNeue-Regular.ttf")
FONT_DISPLAY = Path("fonts/BebasNeue-Regular.ttf")

BLACK = 0
DARK = 55
MID = 110
LIGHT = 185
WHITE = 255


# ============================================================
# Fonts and drawing helpers
# ============================================================

def load_font(path, size):
    """Load a project font, falling back to Pillow's default font."""
    try:
        if path.exists():
            return ImageFont.truetype(str(path), size)
    except OSError:
        pass
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default()


def text_width(draw, text, font):
    box = draw.textbbox((0, 0), str(text), font=font)
    return box[2] - box[0]


def fit_text(draw, text, font, max_width):
    """Shorten text with an ellipsis so it fits the available width."""
    text = str(text or "")
    if text_width(draw, text, font) <= max_width:
        return text

    ellipsis = "..."
    while text and text_width(draw, text + ellipsis, font) > max_width:
        text = text[:-1]
    return text + ellipsis if text else ellipsis


def parse_datetime(value):
    """
    Parse an Aviationstack departure timestamp as BLR local time.

    Aviationstack reports the airport's local wall-clock time but labels it
    "+00:00", so the offset is replaced, not converted.
    """
    if not value:
        return None

    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=IST)
    except (TypeError, ValueError):
        return None


def safe_value(obj, key, default=""):
    value = obj.get(key, default) if isinstance(obj, dict) else default
    return default if value is None else value


def format_destination(arrival):
    """Return full destination airport name when available, falling back to IATA."""
    airport = str(safe_value(arrival, "airport", "")).strip()
    iata = str(safe_value(arrival, "iata", "")).strip().upper()

    if airport:
        for suffix in (" International Airport", " Airport"):
            if airport.endswith(suffix):
                airport = airport[: -len(suffix)].strip()
        return airport.upper()

    return iata or "DESTINATION N/A"


# ============================================================
# Aviationstack API
# ============================================================

def fetch_flights_page(api_key, offset=0):
    """Fetch one page of BLR flight records from Aviationstack."""
    params = {
        "access_key": api_key,
        "dep_iata": AIRPORT_IATA,
        "flight_status": "scheduled",  # skip departed flights, saving pages
        "limit": API_LIMIT,
        "offset": offset,
    }

    response = requests.get(
        AVIATIONSTACK_URL,
        params=params,
        timeout=30,
    )

    try:
        payload = response.json()
    except ValueError:
        response.raise_for_status()
        raise RuntimeError("Aviationstack returned a response that was not JSON.")

    if response.status_code != 200:
        err = payload.get("error") if isinstance(payload, dict) else {}
        message = err.get("message", response.text) if isinstance(err, dict) else response.text
        raise RuntimeError(f"Aviationstack HTTP {response.status_code}: {message}")

    if isinstance(payload, dict) and payload.get("error"):
        error = payload["error"]
        message = error.get("message", "Unknown API error")
        code = error.get("code", "unknown")
        raise RuntimeError(f"Aviationstack API error ({code}): {message}")

    flights = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(flights, list):
        raise RuntimeError("Aviationstack response did not contain a flight list.")

    pagination = payload.get("pagination") if isinstance(payload, dict) else {}
    total = pagination.get("total") if isinstance(pagination, dict) else None
    return flights, total


def fetch_departures():
    """
    Fetch all scheduled BLR departure records.

    Results are not ordered by departure time, so every page must be read
    before the earliest flights can be chosen.
    """
    api_key = os.getenv("AVIATIONSTACK_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "AVIATIONSTACK_API_KEY is not set in the environment."
        )

    all_flights = []
    offset = 0
    total = None

    print(f"Requesting Aviationstack flight data for {AIRPORT_IATA}...")
    for page in range(MAX_PAGES):
        flights, total = fetch_flights_page(api_key, offset=offset)
        print(
            f"  Page {page + 1} (offset={offset}): returned {len(flights)} "
            f"of {total} records."
        )
        all_flights.extend(flights)
        offset += len(flights)

        if not flights or (isinstance(total, int) and offset >= total):
            break
    else:
        print(
            f"WARNING: stopped at {MAX_PAGES} pages ({offset} of {total} "
            "records). Earlier departures may be missing."
        )

    print(f"Total flight records collected: {len(all_flights)}.")
    return all_flights


def get_next_departures(flights, now=None, count=5):
    """Select the next `count` upcoming BLR departures sorted by scheduled time."""
    now = now or datetime.now(IST)
    upcoming = []
    seen = set()

    # Process operating flights before codeshare listings of the same aircraft.
    flights = sorted(
        (f for f in flights if isinstance(f, dict)),
        key=lambda f: bool((f.get("flight") or {}).get("codeshared")),
    )

    for item in flights:
        departure = item.get("departure") or {}
        dep_iata = str(safe_value(departure, "iata", "")).upper()

        if dep_iata and dep_iata != AIRPORT_IATA:
            continue

        scheduled = parse_datetime(safe_value(departure, "scheduled"))
        if scheduled is None or scheduled < now:
            continue

        flight = item.get("flight") or {}
        airline = item.get("airline") or {}
        arrival = item.get("arrival") or {}

        flight_number = (
            safe_value(flight, "iata")
            or safe_value(flight, "number")
            or "UNKNOWN"
        )
        destination = format_destination(arrival)
        airline_name = safe_value(airline, "name", "AIRLINE N/A")

        # A codeshare record describes the operating flight under "codeshared".
        shared = flight.get("codeshared") or {}
        if shared:
            flight_number = shared.get("flight_iata") or flight_number
            airline_name = str(shared.get("airline_name") or airline_name).title()
        terminal = safe_value(departure, "terminal", "")
        gate = safe_value(departure, "gate", "")
        status = str(safe_value(item, "flight_status", "UNKNOWN")).upper()

        unique_key = (scheduled, safe_value(arrival, "iata") or destination)
        if unique_key in seen:
            continue
        seen.add(unique_key)

        upcoming.append({
            "scheduled": scheduled,
            "flight_number": str(flight_number).upper(),
            "destination": destination,
            "airline": str(airline_name),
            "terminal": str(terminal),
            "gate": str(gate),
            "status": status,
        })

    upcoming.sort(key=lambda f: f["scheduled"])
    return upcoming[:count]


# ============================================================
# Dashboard rendering
# ============================================================

def build_image(departures, generated_at=None):
    generated_at = generated_at or datetime.now(IST)

    image = Image.new("L", (WIDTH, HEIGHT), WHITE)
    draw = ImageDraw.Draw(image)

    f_header = load_font(FONT_DISPLAY, 43)
    f_airport = load_font(FONT_BOLD, 23)
    f_column = load_font(FONT_BOLD, 17)
    f_time = load_font(FONT_DISPLAY, 34)
    f_flight = load_font(FONT_BOLD, 23)
    f_destination = load_font(FONT_BOLD, 22)
    f_airline = load_font(FONT_REGULAR, 15)
    f_meta = load_font(FONT_REGULAR, 15)
    f_status = load_font(FONT_BOLD, 14)
    f_footer = load_font(FONT_REGULAR, 14)

    # Header
    draw.text((22, 12), "DEPARTURES", font=f_header, fill=BLACK)
    airport_text = f"{AIRPORT_IATA}  |  {CITY_NAME}"
    airport_width = text_width(draw, airport_text, f_airport)
    draw.text((938 - airport_width, 25), airport_text, font=f_airport, fill=BLACK)

    draw.text((24, 66), AIRPORT_NAME, font=f_column, fill=DARK)
    draw.line((22, 98, 938, 98), fill=BLACK, width=3)

    # Column headings
    draw.text((25, 110), "TIME", font=f_column, fill=MID)
    draw.text((190, 110), "FLIGHT", font=f_column, fill=MID)
    draw.text((405, 110), "DESTINATION", font=f_column, fill=MID)
    draw.text((770, 110), "GATE / TERMINAL", font=f_column, fill=MID)
    draw.line((22, 137, 938, 137), fill=LIGHT, width=1)

    row_top = 140
    row_height = 70

    for index in range(5):
        y = row_top + index * row_height

        if index < len(departures):
            flight = departures[index]
            time_text = flight["scheduled"].strftime("%H:%M")
            flight_text = fit_text(draw, flight["flight_number"], f_flight, 190)
            destination_text = fit_text(
                draw, flight["destination"], f_destination, 340
            )

            gate_terminal = []
            if flight["gate"]:
                gate_terminal.append(f"GATE {flight['gate']}")
            if flight["terminal"]:
                gate_terminal.append(f"T{flight['terminal']}")
            gate_text = "  /  ".join(gate_terminal) if gate_terminal else "--"

            draw.text((25, y + 5), time_text, font=f_time, fill=BLACK)
            draw.text((190, y + 10), flight_text, font=f_flight, fill=BLACK)
            draw.text((405, y + 10), destination_text, font=f_destination, fill=BLACK)
            draw.text(
                (770, y + 12),
                fit_text(draw, gate_text, f_meta, 165),
                font=f_meta,
                fill=DARK,
            )

            airline_text = fit_text(draw, flight["airline"], f_airline, 330)
            draw.text((190, y + 40), airline_text, font=f_airline, fill=MID)

            status_text = flight["status"]
            draw.text(
                (770, y + 39),
                fit_text(draw, status_text, f_status, 165),
                font=f_status,
                fill=DARK if status_text in ("SCHEDULED", "ACTIVE") else MID,
            )
        else:
            draw.text((25, y + 13), "--:--", font=f_time, fill=LIGHT)
            draw.text((190, y + 18), "NO FLIGHT DATA", font=f_flight, fill=MID)
            draw.text((405, y + 19), "Waiting for available records", font=f_meta, fill=MID)

        if index < 4:
            draw.line((22, y + row_height - 1, 938, y + row_height - 1), fill=LIGHT, width=1)

    # Footer
    footer_left = f"SHOWING {len(departures)} OF 5 UPCOMING DEPARTURES"
    draw.text((24, 508), footer_left, font=f_footer, fill=MID)

    footer_right = "UPDATED " + generated_at.strftime("%d %b %Y  %H:%M IST")
    footer_width = text_width(draw, footer_right, f_footer)
    draw.text((938 - footer_width, 508), footer_right, font=f_footer, fill=MID)

    return image


# ============================================================
# Manifest
# ============================================================

def write_page_manifest(page_name, bmp_path=OUTPUT_PATH):
    with open(bmp_path, "rb") as file:
        bmp_data = file.read()

    sha256 = hashlib.sha256(bmp_data).hexdigest()

    with Image.open(bmp_path) as bmp:
        width, height = bmp.size

    manifest = {
        "page": page_name,
        "file": bmp_path.name,
        "sha256": sha256,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "width": width,
        "height": height,
    }

    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(MANIFEST_PATH, "w", encoding="utf-8") as file:
        json.dump(manifest, file, indent=2)

    print(f"Saved manifest: {MANIFEST_PATH}")


# ============================================================
# Main
# ============================================================

def main():
    try:
        now = datetime.now(IST)
        flights = fetch_departures()
        departures = get_next_departures(flights, now=now, count=5)

        print(f"Found {len(departures)} upcoming BLR departures.")
        for flight in departures:
            print(
                f"  {flight['scheduled']:%H:%M} IST | "
                f"{flight['flight_number']} | {flight['destination']} | "
                f"{flight['status']}"
            )

        if not departures:
            print(
                "WARNING: No future scheduled departures were present in the "
                "returned records. The image will show NO FLIGHT DATA rows."
            )

        image = build_image(departures, generated_at=now)

        OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        image.save(OUTPUT_PATH, format="BMP")
        print(f"Saved {OUTPUT_PATH} ({WIDTH}x{HEIGHT}, grayscale BMP)")

        write_page_manifest("flight_departures", OUTPUT_PATH)

    except requests.RequestException as error:
        print(f"NETWORK ERROR: {error}", file=sys.stderr)
        raise
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise


if __name__ == "__main__":
    main()