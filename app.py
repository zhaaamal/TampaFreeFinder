from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import httpx
from icalendar import Calendar
from datetime import datetime, timezone, date
from typing import Optional
import re

app = FastAPI(title="TampaFreeFinder")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------- helpers ----------

def to_iso(dt) -> str:
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    if isinstance(dt, date):
        return datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc).isoformat()
    return str(dt)

def parse_date(s: Optional[str]) -> Optional[date]:
    if not s:
        return None
    return datetime.fromisoformat(s).date()

def strip_html(s: str) -> str:
    s = re.sub(r"<br\s*/?>", " ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return " ".join(s.split()).strip()

def classify_price(text: str) -> str:
    t = (text or "").lower()
    free_markers = ["free", "no cost", "no charge", "complimentary", "admission is free", "$0"]
    paid_markers = ["$", "ticket", "tickets", "admission", "fee", "paid", "price"]

    if any(m in t for m in free_markers):
        return "free"
    if any(m in t for m in paid_markers):
        return "paid"
    return "unknown"

# ---------- routes ----------

@app.get("/health")
def health():
    return {"ok": True}

@app.get("/events")
async def events(
    ics_url: str = Query(..., description="Public .ics URL OR tampagov:all"),
    limit: int = 50,
    q: Optional[str] = None,
    date_from: Optional[str] = Query(None, description="YYYY-MM-DD"),
    date_to: Optional[str] = Query(None, description="YYYY-MM-DD"),
    only_free: bool = Query(False, description="Only free events"),
):
    df = parse_date(date_from)
    dt_ = parse_date(date_to)

    items = []

    # ===== CASE 1: City of Tampa JSON feed =====
    if ics_url.startswith("tampagov:"):
        feed = ics_url.split(":", 1)[1] or "all"
        url = f"https://www.tampa.gov/mobile-feeds/events/{feed}"

        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(url)
            r.raise_for_status()
            data = r.json()

        for ev in data:
            title = str(ev.get("title", "")).strip() or "(no title)"

            # address comes as HTML
            location = strip_html(str(ev.get("field_event_address", "")))

            # dates in your sample = startDate / endDate
            raw_start = ev.get("startDate") or ev.get("start") or ev.get("start_date")
            raw_end = ev.get("endDate") or ev.get("end") or ev.get("end_date")

            if not raw_start:
                continue

            try:
                start_dt = datetime.fromisoformat(str(raw_start).replace("Z", "+00:00"))
            except Exception:
                continue

            if start_dt.tzinfo is None:
                start_dt = start_dt.replace(tzinfo=timezone.utc)

            end_dt = None
            if raw_end:
                try:
                    end_dt = datetime.fromisoformat(str(raw_end).replace("Z", "+00:00"))
                    if end_dt.tzinfo is None:
                        end_dt = end_dt.replace(tzinfo=timezone.utc)
                except Exception:
                    end_dt = None

            start_date = start_dt.date()

            if df and start_date < df:
                continue
            if dt_ and start_date > dt_:
                continue

            body_html = str(ev.get("body", "") or "")
            body_text = strip_html(body_html)
            hay = f"{title} {location} {body_text}".lower()
            if q and q.lower() not in hay:
                continue

            alias = ev.get("alias")
            event_url = f"https://www.tampa.gov{alias}" if alias else None

            price = classify_price(f"{title} {location} {body_text}")
            if only_free and price != "free":
                continue

            items.append({
                "title": title,
                "location": location,
                "start": start_dt.astimezone(timezone.utc).isoformat(),
                "end": end_dt.astimezone(timezone.utc).isoformat() if end_dt else None,
                "url": event_url,
                "price": price,
            })

        items.sort(key=lambda x: x["start"])
        return {"count": len(items), "items": items[:limit]}

    # ===== CASE 2: Regular ICS feed =====
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        r = await client.get(ics_url)
        r.raise_for_status()

    cal = Calendar.from_ical(r.content)

    for component in cal.walk():
        if component.name != "VEVENT":
            continue

        title = str(component.get("summary", "")).strip()
        location = str(component.get("location", "")).strip()
        dtstart = component.get("dtstart").dt
        dtend = component.get("dtend").dt if component.get("dtend") else None

        desc = str(component.get("description", "") or "")
        url_field = component.get("url")
        event_url = str(url_field) if url_field else None

        start_iso = to_iso(dtstart)
        start_date = datetime.fromisoformat(start_iso).date()

        if df and start_date < df:
            continue
        if dt_ and start_date > dt_:
            continue

        hay = f"{title} {location} {desc}".lower()
        if q and q.lower() not in hay:
            continue

        price = classify_price(hay)
        if only_free and price != "free":
            continue

        items.append({
            "title": title or "(no title)",
            "location": location,
            "start": start_iso,
            "end": to_iso(dtend) if dtend else None,
            "url": event_url,
            "price": price,
        })

    items.sort(key=lambda x: x["start"])
    return {"count": len(items), "items": items[:limit]}

# ---------- sources ----------

SOURCES = [
    {
        "id": "tampa_gov",
        "name": "City of Tampa — All Events",
        "ics_url": "tampagov:all",
    },
    {
        "id": "us_holidays",
        "name": "US Holidays (CalendarLabs)",
        "ics_url": "https://www.calendarlabs.com/ical-calendar/ics/76/US_Holidays.ics",
    },
]

@app.get("/sources")
def sources():
    return {"sources": SOURCES}

# ---------- frontend ----------
app.mount("/", StaticFiles(directory="frontend", html=True), name="frontend")
