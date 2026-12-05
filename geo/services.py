"""External data and polygon geometry.

The ONLY module that talks to the network. Every call is cached in Django's
database cache (weather 30 min, NDVI/soil 24 h); a missing key or any failure
returns None so the UI can show "data tidak tersedia" — never an exception.
"""

from django.utils.translation import gettext_lazy as _l
from django.utils.translation import gettext as _
import hashlib
import logging
import math
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

import requests
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from shapely.geometry import Polygon, shape
from shapely.validation import explain_validity

from farm.bootstrap import require_finance

from .models import FieldPolygon

log = logging.getLogger(__name__)

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
AGRO_BASE = "https://api.agromonitoring.com/agro/1.0"
TIMEOUT = 8
WEATHER_TTL = 30 * 60
SAT_TTL = 24 * 60 * 60

MIN_HA = Decimal("0.02")
MAX_HA = Decimal("1000")
TOTAL_MAX_HA = Decimal("1000")  # Agromonitoring free-tier cap
EARTH_R = 6371008.8  # mean Earth radius (m)

# Agromonitoring only accepts polygons of 1–3000 ha. Smaller polygons are still
# mapped (greenhouses), they just get no satellite/soil data — with an explicit reason.
AGRO_MIN_HA = Decimal("1")
AGRO_MAX_HA = Decimal("3000")
AGRO_FAIL_TTL = 10 * 60  # back off re-registering a rejected polygon
SAT_EMPTY_TTL = 3 * 60 * 60  # no imagery yet → re-check sooner than 24 h

# Why satellite/soil data is unavailable. None = available.
SAT_NO_KEY = "NO_KEY"
SAT_TOO_SMALL = "TOO_SMALL"
SAT_KEY_REJECTED = "KEY_REJECTED"
SAT_POLYGON_REJECTED = "POLYGON_REJECTED"
SAT_API_ERROR = "API_ERROR"
SAT_NO_IMAGERY = "NO_IMAGERY"
SAT_COVERED = "COVERED"
SAT_ARCHIVED = "ARCHIVED"

# A satellite sees the roof, not the crop, over these element types — no vegetation indices.
COVERED_TYPES = {"GREENHOUSE", "SCREEN_HOUSE", "HYDROPONIC"}

WEATHER_CODES = {
    0: _l("Cerah"), 1: _l("Cerah berawan"), 2: _l("Berawan sebagian"), 3: _l("Berawan"), 45: _l("Berkabut"), 48: _l("Berkabut"),
    51: _l("Gerimis ringan"), 53: _l("Gerimis"), 55: _l("Gerimis lebat"), 61: _l("Hujan ringan"), 63: _l("Hujan"), 65: _l("Hujan lebat"),
    66: _l("Hujan beku"), 67: _l("Hujan beku"), 71: _l("Salju"), 73: _l("Salju"), 75: _l("Salju"), 80: _l("Hujan lokal"),
    81: _l("Hujan lokal"), 82: _l("Hujan deras"), 95: _l("Badai petir"), 96: _l("Badai petir"), 99: _l("Badai petir"),
}
RAIN_CODES = {61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}


def require_editor(actor):
    require_finance(actor, _("Hanya OWNER/MANAGER yang dapat mengubah poligon."))


# ---------------------------------------------------------------------------
# Geometry (rule 33)
# ---------------------------------------------------------------------------


def _ring_area_m2(coords) -> float:
    """Geodesic area of a lon/lat ring on a sphere (Chamberlain & Duquette)."""
    total = 0.0
    n = len(coords)
    for i in range(n):
        lon1, lat1 = coords[i][:2]
        lon2, lat2 = coords[(i + 1) % n][:2]
        total += math.radians(lon2 - lon1) * (2 + math.sin(math.radians(lat1)) + math.sin(math.radians(lat2)))
    return abs(total * EARTH_R * EARTH_R / 2)


def polygon_area_ha(geom: Polygon) -> Decimal:
    area = _ring_area_m2(list(geom.exterior.coords)) - sum(_ring_area_m2(list(r.coords)) for r in geom.interiors)
    return (Decimal(str(area)) / Decimal("10000")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def clean_geometry(geojson) -> tuple[dict, Decimal]:
    """Validate a GeoJSON Polygon (or a Feature wrapping one) → (geometry dict, area ha)."""
    if isinstance(geojson, dict) and geojson.get("type") == "Feature":
        geojson = geojson.get("geometry")
    if not isinstance(geojson, dict) or geojson.get("type") != "Polygon":
        raise ValidationError(_("Geometri harus berupa satu poligon."))
    try:
        geom = shape(geojson)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        raise ValidationError(_("Koordinat poligon tidak valid."))
    if geom.is_empty or len(geom.exterior.coords) < 4:
        raise ValidationError(_("Poligon minimal memiliki 3 titik."))
    for lon, lat, *_rest in geom.exterior.coords:
        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
            raise ValidationError(_("Koordinat di luar jangkauan bujur/lintang."))
    if not geom.is_valid:
        raise ValidationError(_("Poligon tidak valid (berpotongan sendiri?): %(explain_validity)s.") % {"explain_validity": explain_validity(geom)})
    area = polygon_area_ha(geom)
    if area < MIN_HA or area > MAX_HA:
        raise ValidationError(_("Luas poligon %(area)s ha di luar batas %(MIN_HA)s–%(MAX_HA)s ha.") % {"area": area, "MIN_HA": MIN_HA, "MAX_HA": MAX_HA})
    return {"type": "Polygon", "coordinates": geojson["coordinates"]}, area


def _check_total(area, exclude_pk=None):
    qs = FieldPolygon.all_farms.all()  # The 1.000 ha cap is global (one Agromonitoring key)
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    total = (qs.aggregate(s=Sum("area_ha"))["s"] or Decimal("0")) + area
    if total > TOTAL_MAX_HA:
        raise ValidationError(_("Total luas semua poligon (%(total)s ha) melebihi batas %(TOTAL_MAX_HA)s ha.") % {"total": total, "TOTAL_MAX_HA": TOTAL_MAX_HA})


@transaction.atomic
def create_polygon(actor, name, geojson, element=None) -> FieldPolygon:
    require_editor(actor)
    if not (name or "").strip():
        raise ValidationError(_("Nama poligon wajib diisi."))
    geometry, area = clean_geometry(geojson)
    _check_total(area)
    return FieldPolygon.objects.create(name=name.strip(), geojson=geometry, area_ha=area, element=element,
                                       created_by=actor)


@transaction.atomic
def update_polygon(actor, polygon, *, name=None, geojson=None, element=False) -> FieldPolygon:
    """`element=False` leaves the link alone; None unlinks. Never touches `element.area_m2` (rule 33)."""
    require_editor(actor)
    polygon = FieldPolygon.objects.select_for_update().get(pk=polygon.pk)
    if name is not None:
        if not name.strip():
            raise ValidationError(_("Nama poligon wajib diisi."))
        polygon.name = name.strip()
    if geojson is not None:
        geometry, area = clean_geometry(geojson)
        _check_total(area, exclude_pk=polygon.pk)
        if geometry != polygon.geojson:
            _agro_delete(polygon.agro_polygon_id)  # remote geometry is immutable → re-register lazily
            polygon.agro_polygon_id = None
            cache.delete(_fail_key(polygon))  # new shape gets a fresh registration attempt
        polygon.geojson, polygon.area_ha = geometry, area
    if element is not False:
        polygon.element = element
    polygon.save()
    return polygon


def delete_polygon(actor, polygon):
    require_editor(actor)
    _agro_delete(polygon.agro_polygon_id)
    polygon.delete()


def use_plotted_area(actor, polygon):
    """Explicit "use plotted area" action: copy the polygon area onto its element (rule 33)."""
    require_editor(actor)
    if polygon.element is None:
        raise ValidationError(_("Poligon belum ditautkan ke lingkungan."))
    element = polygon.element
    element.area_m2 = (polygon.area_ha * 10000).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    element.save(update_fields=["area_m2"])
    return element


def centroid(polygon: FieldPolygon):
    c = shape(polygon.geojson).centroid
    return c.y, c.x


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


def _get_json(url, params):
    try:
        r = requests.get(url, params=params, timeout=TIMEOUT)
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError) as exc:
        log.warning("GET %s gagal: %s", url, exc)
        return None


def _cached(key, ttl, fetch):
    """`ttl` may be a callable of the fetched value (e.g. shorter for empty results)."""
    hit = cache.get(key)
    if hit is not None:
        return hit
    value = fetch()
    if value is not None:
        cache.set(key, value, ttl(value) if callable(ttl) else ttl)
    return value


# ---------------------------------------------------------------------------
# Weather — Open-Meteo, no key (rule 34)
# ---------------------------------------------------------------------------


ID_MONTHS = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]


def _id_date(iso: str) -> str:
    try:
        y, m, d = (int(x) for x in iso.split("-"))
        return f"{d} {ID_MONTHS[m - 1]}"
    except (ValueError, IndexError):
        return iso


# Spray window: advice only, never blocks a pesticide report. Each rule is one physical risk with its
# source, noted next to its threshold below.
SPRAY_RAIN_PCT = 50  # "rain likely": more likely than not (a decision rule, not a finding)
SPRAY_RAIN_BAD_H = 2  # Politani Kupang: no rain 1-2 h after spraying
SPRAY_RAIN_FAIR_H = 6  # rain 2-6 h after spraying still washes some off (MSU cotton study: rain within 16 h hurt)
SPRAY_FAIR_WIND = 13  # km/h at 10 m; Politani Kupang crop-level table 6.5 / 9.6 km/h, x2 for height (GRDC 10.2)
SPRAY_BAD_WIND = 19
DELTA_T_LOW = 2  # GRDC 10.3 (Nufarm chart): spray at Delta T 2-8, caution below 2 or above 10
DELTA_T_HIGH = 8
DELTA_T_BAD = 10
INVERSION_BEFORE_SUNSET_H = 2  # GRDC 10.8: inversions most nights, 1-2 h before sundown to about 1 h after sunrise
INVERSION_AFTER_SUNRISE_H = 1
SPRAY_LOOKAHEAD_H = SPRAY_RAIN_FAIR_H
SPRAY_LABELS = {"GOOD": _l("Baik"), "FAIR": _l("Cukup"), "BAD": _l("Tidak direkomendasikan")}


def delta_t(temp, rh):
    """Dry-bulb minus wet-bulb temperature in °C; wet bulb by Stull (2011), J. Appl. Meteor. Climatol. 50, 2267-2269
    (valid for 5-99% humidity, within about 0.3 °C). None when either input is missing."""
    if temp is None or rh is None:
        return None
    t, rh = float(temp), min(max(float(rh), 5.0), 99.0)
    wet = (t * math.atan(0.151977 * math.sqrt(rh + 8.313659)) + math.atan(t + rh) - math.atan(rh - 1.676331)
           + 0.00391838 * rh ** 1.5 * math.atan(0.023101 * rh) - 4.686035)
    return max(0.0, t - wet)


def _in_inversion_window(time_str, sun) -> bool:
    """True from 2 h before sunset until 1 h after sunrise of the same date (local times from Open-Meteo)."""
    if not time_str or not sun:
        return False
    times = sun.get(time_str[:10])
    if not times:
        return False
    from datetime import datetime

    t = datetime.fromisoformat(time_str[:16])
    rise, set_ = datetime.fromisoformat(times[0][:16]), datetime.fromisoformat(times[1][:16])
    return t <= rise + timedelta(hours=INVERSION_AFTER_SUNRISE_H) or t >= set_ - timedelta(hours=INVERSION_BEFORE_SUNSET_H)


def spray_rating(now: dict, ahead: list, sun: dict | None = None) -> dict:
    """GOOD / FAIR / BAD for spraying in the hour `now`, given the following hours and the day's sun times.

 Bad: raining, rain likely within 2 h, wind > 19 km/h, or Delta T > 10.
 Fair: rain likely in 2-6 h, wind 13-19 km/h, Delta T < 2 or > 8, or the night inversion window.
 Missing humidity or sun times skip their rule rather than guess."""
    from django.utils.formats import number_format

    bad, fair = [], []
    wind = now.get("wind") or 0
    dt = delta_t(now.get("temp"), now.get("rh"))
    soon = max([h.get("rain_pct") or 0 for h in ahead[:SPRAY_RAIN_BAD_H]] or [0])
    later = max([h.get("rain_pct") or 0 for h in ahead[SPRAY_RAIN_BAD_H:SPRAY_RAIN_FAIR_H]] or [0])
    if (now.get("rain_mm") or 0) > 0 or now.get("code") in RAIN_CODES:
        bad.append(_("sedang hujan"))
    if soon >= SPRAY_RAIN_PCT:
        bad.append(_("peluang hujan %(pct)s%% dalam %(hours)s jam") % {"pct": round(soon), "hours": SPRAY_RAIN_BAD_H})
    elif later >= SPRAY_RAIN_PCT:
        fair.append(_("peluang hujan %(pct)s%% dalam %(start)s sampai %(end)s jam, cek waktu kering di label")
                    % {"pct": round(later), "start": SPRAY_RAIN_BAD_H, "end": SPRAY_RAIN_FAIR_H})
    if wind > SPRAY_BAD_WIND:
        bad.append(_("angin %(wind)s km/j") % {"wind": round(wind)})
    elif wind > SPRAY_FAIR_WIND:
        fair.append(_("angin %(wind)s km/j") % {"wind": round(wind)})
    if dt is not None:
        shown = number_format(round(dt, 1), 1, use_l10n=True)
        if dt > DELTA_T_BAD:
            bad.append(_("udara sangat kering (Delta T %(dt)s), tetes cepat menguap") % {"dt": shown})
        elif dt > DELTA_T_HIGH:
            fair.append(_("udara kering (Delta T %(dt)s), tetes cepat menguap") % {"dt": shown})
        elif dt < DELTA_T_LOW:
            fair.append(_("udara lembap (Delta T %(dt)s), tetes lambat kering") % {"dt": shown})
    if _in_inversion_window(now.get("time"), sun):
        fair.append(_("kemungkinan inversi suhu, kabut semprot bisa melayang"))
    level = "BAD" if bad else "FAIR" if fair else "GOOD"
    return {"level": level, "label": SPRAY_LABELS[level], "reasons": bad or fair}


def _rate_hours(hours, sun):
    """Spray level per forecast hour, rated with the current rules at read time."""
    return [{**row, "spray": spray_rating(row, hours[i + 1:i + 1 + SPRAY_LOOKAHEAD_H], sun)["level"]}
            for i, row in enumerate(hours)]


def _hours(data):
    """Hourly rows from now on: 48 h shown plus the hours the last ones look ahead to for the spray rating."""
    h = data.get("hourly") or {}
    times = h.get("time") or []
    now_key = (data.get("current") or {}).get("time", "")[:13]

    def col(name, i):
        values = h.get(name) or []
        return values[i] if i < len(values) else None

    rows = [{"time": t, "temp": col("temperature_2m", i), "rh": col("relative_humidity_2m", i),
             "rain_pct": col("precipitation_probability", i),
             "rain_mm": col("precipitation", i) or 0, "wind": col("wind_speed_10m", i), "gust": col("wind_gusts_10m", i),
             "code": col("weather_code", i)} for i, t in enumerate(times) if t[:13] >= now_key]
    return rows[:48 + SPRAY_LOOKAHEAD_H]


def _parse_weather(data, today=None):
    try:
        cur, daily = data["current"], data["daily"]
        today = (today or timezone.localdate()).isoformat()
        n = len(daily["time"])

        def col(name):
            return daily.get(name) or [None] * n

        days, history = [], []
        for i, day in enumerate(daily["time"]):
            code = daily["weather_code"][i]
            row = {
                "date": day, "code": code, "label": WEATHER_CODES.get(code, "-"),
                "tmax": daily["temperature_2m_max"][i], "tmin": daily["temperature_2m_min"][i],
                "rain_mm": daily["precipitation_sum"][i] or 0, "rain_pct": col("precipitation_probability_max")[i],
                "et0_mm": col("et0_fao_evapotranspiration")[i], "gust_max": col("wind_gusts_10m_max")[i],
            }
            (history if day < today else days).append(row)
        rainy = [d for d in days[:3] if d["code"] in RAIN_CODES and ((d["rain_pct"] or 0) >= 70 or d["rain_mm"] >= 20)]
        current = {
            "time": cur.get("time"), "temp": cur["temperature_2m"], "humidity": cur.get("relative_humidity_2m"),
            "rh": cur.get("relative_humidity_2m"),
            "wind": cur.get("wind_speed_10m"), "rain_mm": cur.get("precipitation"),
            "code": cur["weather_code"], "label": WEATHER_CODES.get(cur["weather_code"], "-"),
        }
        hours = _hours(data)
        sun = {d: [rise, set_] for d, rise, set_ in zip(daily["time"], col("sunrise"), col("sunset")) if rise and set_}
        return {
            "current": current,
            "days": days,
            "hours": hours,
            "history": history[-30:],
            "rain_30d_mm": round(sum(d["rain_mm"] for d in history[-30:]), 1),
            "sun": sun,
            "rain_warning": rain_warning(rainy[0]) if rainy else None,
        }
    except (KeyError, IndexError, TypeError):
        return None


def rain_class(mm) -> str:
    """BMKG daily rain classes: ringan 5-20 mm, sedang 20-50, lebat 50-100, sangat lebat 100-150, ekstrem > 150."""
    mm = mm or 0
    if mm >= 150:
        return _("Hujan ekstrem")
    if mm >= 100:
        return _("Hujan sangat lebat")
    if mm >= 50:
        return _("Hujan lebat")
    if mm >= 20:
        return _("Hujan sedang")
    return _("Hujan ringan")


def rain_warning(day) -> str:
    """The rain callout names the BMKG class of the day's total, in the user's number format, and gives advice that
    fits it: spraying is only put off for heavy rain; lighter rain means spray before it starts."""
    from django.utils.formats import number_format

    args = {"kind": rain_class(day["rain_mm"]), "date": _id_date(day["date"]),
            "mm": number_format(round(day["rain_mm"] or 0, 1), 1, use_l10n=True)}
    if (day["rain_mm"] or 0) >= 50:
        return _("%(kind)s diperkirakan %(date)s (%(mm)s mm). Tunda penyemprotan dan siapkan drainase.") % args
    if (day["rain_mm"] or 0) >= 20:
        return _("%(kind)s diperkirakan %(date)s (%(mm)s mm). Semprot sebelum hujan turun dan cek saluran air.") % args
    return _("%(kind)s diperkirakan %(date)s (%(mm)s mm). Semprot sebelum hujan turun.") % args


def _weather_key(lat, lon):
    return f"weather3:{round(float(lat), 3)}:{round(float(lon), 3)}"


def fetch_weather(lat, lon):
    """Current, 48 h hourly, 7-day forecast, 30 days of rain history, ET₀ and the spray window.
 One Open-Meteo call, cached 30 minutes; None on failure."""
    if lat is None or lon is None:
        return None
    lat, lon = round(float(lat), 3), round(float(lon), 3)

    def fetch():
        data = _get_json(OPEN_METEO_URL, {
            "latitude": lat, "longitude": lon, "timezone": "Asia/Jakarta", "forecast_days": 7, "past_days": 30,
            "current": "temperature_2m,relative_humidity_2m,precipitation,weather_code,wind_speed_10m",
            "hourly": "temperature_2m,relative_humidity_2m,precipitation_probability,precipitation,weather_code,wind_speed_10m,wind_gusts_10m",
            "daily": ("weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
                      "precipitation_probability_max,et0_fao_evapotranspiration,wind_gusts_10m_max,sunrise,sunset"),
        })
        return _parse_weather(data) if data else None

    return _localize_weather(_cached(_weather_key(lat, lon), WEATHER_TTL, fetch))


def _localize_weather(w):
    """The cache holds what Open-Meteo said; every word a reader sees (weather labels, spray rating, rain advice) is
    built here per request, in the reader's language and with the current rules, so a cached string can never
    contradict the advice next to it or outlive a wording change."""
    if not w:
        return w
    w = dict(w)
    w["current"] = {**w["current"], "label": str(WEATHER_CODES.get(w["current"].get("code"), "-"))}
    w["days"] = [{**d, "label": str(WEATHER_CODES.get(d.get("code"), "-"))} for d in w["days"]]
    sun = w.get("sun") or {}
    rated = _rate_hours(w["hours"], sun)
    w["hours"] = rated[:48]
    spray = spray_rating(w["current"], rated[1:1 + SPRAY_LOOKAHEAD_H], sun)
    w["spray"] = {**spray, "label": str(spray["label"])}
    w["next_good_spray"] = next((h["time"] for h in w["hours"] if h["spray"] == "GOOD"), None)
    rainy = [d for d in w["days"][:3] if d["code"] in RAIN_CODES and ((d["rain_pct"] or 0) >= 70 or d["rain_mm"] >= 20)]
    w["rain_warning"] = rain_warning(rainy[0]) if rainy else None
    return w


# Longer rain and temperature history from Open-Meteo's free archive (no key), cached 24 h.
OPEN_METEO_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
HISTORY_PERIODS = (30, 90, 365)
HISTORY_TTL = 24 * 60 * 60


def _weekly(rows):
    """365 days → weekly bars: summed rain, mean max/min temperature (weeks start on the first day shown)."""
    out = []
    for i in range(0, len(rows), 7):
        chunk = rows[i:i + 7]

        def mean(key):
            vals = [r[key] for r in chunk if r[key] is not None]
            return round(sum(vals) / len(vals), 1) if vals else None

        out.append({"date": chunk[0]["date"], "date_end": chunk[-1]["date"],
                    "rain_mm": round(sum(r["rain_mm"] or 0 for r in chunk), 1),
                    "tmax": mean("tmax"), "tmin": mean("tmin")})
    return out


def fetch_weather_history(lat, lon, days=30, today=None):
    """Daily rain and max/min temperature for the last `days` days (weekly for a year); None on failure."""
    if lat is None or lon is None:
        return None
    days = days if days in HISTORY_PERIODS else HISTORY_PERIODS[0]
    lat, lon = round(float(lat), 3), round(float(lon), 3)
    today = today or timezone.localdate()
    end = today - timedelta(days=1)
    start = today - timedelta(days=days)

    def fetch():
        data = _get_json(OPEN_METEO_ARCHIVE_URL, {
            "latitude": lat, "longitude": lon, "timezone": "Asia/Jakarta",
            "start_date": start.isoformat(), "end_date": end.isoformat(),
            "daily": "precipitation_sum,temperature_2m_max,temperature_2m_min",
        })
        try:
            daily = data["daily"]
            rows = [{"date": d, "rain_mm": daily["precipitation_sum"][i], "tmax": daily["temperature_2m_max"][i],
                     "tmin": daily["temperature_2m_min"][i]} for i, d in enumerate(daily["time"])]
        except (KeyError, IndexError, TypeError):
            return None
        total = round(sum(r["rain_mm"] or 0 for r in rows), 1)
        rainy = sum(1 for r in rows if (r["rain_mm"] or 0) >= 1)
        return {"days": days, "grouping": "week" if days == 365 else "day",
                "rows": _weekly(rows) if days == 365 else rows, "total_mm": total, "rainy_days": rainy}

    return _cached(f"wxhist:{lat}:{lon}:{days}:{today.isoformat()}", HISTORY_TTL, fetch)


def cached_weather(lat, lon):
    """Weather only if already cached — for the 60 s notification poll, which must never hit the network."""
    if lat is None or lon is None:
        return None
    return cache.get(_weather_key(lat, lon))


def farm_location():
    """(lat, lon) of the farm profile, else the first polygon's centre, else (None, None)."""
    from core.services import get_farm_profile

    profile = get_farm_profile()
    if profile.has_location:
        return profile.latitude, profile.longitude
    first = FieldPolygon.objects.first()
    return centroid(first) if first else (None, None)


# Soil — Open-Meteo model data for any field size. Labelled "perkiraan model, bukan sensor".
SOIL_TEMPS = (("soil_temperature_0cm", "0 cm"), ("soil_temperature_6cm", "6 cm"), ("soil_temperature_18cm", "18 cm"))
SOIL_MOISTURES = (("soil_moisture_0_to_1cm", "0–1 cm"), ("soil_moisture_1_to_3cm", "1–3 cm"),
                  ("soil_moisture_3_to_9cm", "3–9 cm"), ("soil_moisture_9_to_27cm", "9–27 cm"))


def fetch_soil_model(lat, lon):
    """Soil temperature (°C) and volumetric moisture (m³/m³) at several depths for the current hour."""
    if lat is None or lon is None:
        return None
    lat, lon = round(float(lat), 3), round(float(lon), 3)
    names = [n for n, _ in SOIL_TEMPS + SOIL_MOISTURES]

    def fetch():
        data = _get_json(OPEN_METEO_URL, {"latitude": lat, "longitude": lon, "timezone": "Asia/Jakarta",
                                          "forecast_days": 1, "hourly": ",".join(names)})
        try:
            hourly = data["hourly"]
            now_key = timezone.localtime().strftime("%Y-%m-%dT%H")
            i = next((k for k, t in enumerate(hourly["time"]) if t[:13] == now_key), 0)
            temps = [{"depth": label, "value": hourly[n][i]} for n, label in SOIL_TEMPS if hourly.get(n)]
            moist = [{"depth": label, "value": hourly[n][i]} for n, label in SOIL_MOISTURES if hourly.get(n)]
        except (KeyError, IndexError, TypeError):
            return None
        return {"time": hourly["time"][i], "temperature": temps, "moisture": moist, "source": "Open-Meteo"}

    return _cached(f"soil-model:{lat}:{lon}", WEATHER_TTL, fetch)


# ---------------------------------------------------------------------------
# Satellite & soil — Agromonitoring free tier, key server-side (rule 34)
# ---------------------------------------------------------------------------


def agro_key():
    """The active farm's own key (Pengaturan → Satelit), else AGRO_API_KEY from .env."""
    from core.tenancy import current_farm

    return current_farm().agro_api_key or getattr(settings, "AGRO_API_KEY", "") or ""


AGRO_KEY_OK, AGRO_KEY_REJECTED, AGRO_KEY_UNCHECKED = "OK", "REJECTED", "UNCHECKED"


def check_agro_key(key):
    """One call to see whether Agromonitoring accepts the key. A fresh key can be refused for hours."""
    try:
        r = requests.get(f"{AGRO_BASE}/polygons", params={"appid": key}, timeout=TIMEOUT)
    except requests.RequestException as exc:
        log.warning("Cek kunci Agromonitoring gagal: %s", exc)
        return AGRO_KEY_UNCHECKED
    if r.status_code in (401, 403):
        return AGRO_KEY_REJECTED
    return AGRO_KEY_OK if r.status_code < 400 else AGRO_KEY_UNCHECKED


def _agro_delete(polygon_id):
    if not polygon_id or not agro_key():
        return
    try:
        requests.delete(f"{AGRO_BASE}/polygons/{polygon_id}", params={"appid": agro_key()}, timeout=TIMEOUT)
    except requests.RequestException as exc:
        log.warning("Hapus poligon Agromonitoring gagal: %s", exc)


def satellite_eligible(polygon: FieldPolygon) -> bool:
    return AGRO_MIN_HA <= polygon.area_ha <= AGRO_MAX_HA


def _fail_key(polygon):
    # Keyed by the API key too, so fixing AGRO_API_KEY retries immediately.
    digest = hashlib.sha256(agro_key().encode()).hexdigest()[:10]
    return f"agro-fail:{polygon.pk}:{digest}"


def is_covered(polygon: FieldPolygon) -> bool:
    return bool(polygon.element_id) and polygon.element.element_type in COVERED_TYPES


def satellite_ok(polygon: FieldPolygon) -> bool:
    """Vegetation indices make sense here: 1–3000 ha and not under a roof."""
    return satellite_eligible(polygon) and not is_covered(polygon) and not is_archived(polygon)


def is_archived(polygon: FieldPolygon) -> bool:
    return bool(polygon.element_id) and not polygon.element.is_active


def satellite_block_reason(polygon: FieldPolygon):
    """Why satellite data cannot be fetched right now, or None. Never calls the network."""
    if is_archived(polygon):
        return SAT_ARCHIVED  # No satellite calls for an archived lingkungan
    if is_covered(polygon):
        return SAT_COVERED
    if not agro_key():
        return SAT_NO_KEY
    if not satellite_eligible(polygon):
        return SAT_TOO_SMALL
    if polygon.agro_polygon_id:
        return None
    return cache.get(_fail_key(polygon))


def satellite_message(reason, polygon: FieldPolygon):
    ha = f"{polygon.area_ha.normalize():f}".replace(".", ",")
    return {
        SAT_NO_KEY: _("Data satelit belum tersedia: kunci Agromonitoring belum dipasang. Pemilik kebun bisa "
                       "memasangnya gratis di Pengaturan → Satelit."),
        SAT_TOO_SMALL: _("Data satelit tidak tersedia: poligon ini %(ha)s ha, sedangkan Agromonitoring memerlukan 1–3.000 ha. "
                          "Gambar poligon yang lebih luas (mis. seluruh lahan terbuka) untuk NDVI.") % {"ha": ha},
        SAT_ARCHIVED: _("Lingkungan ini diarsipkan, jadi data satelitnya tidak diambil lagi."),
        SAT_COVERED: _("Indeks vegetasi tidak ditampilkan: %(type)s beratap, jadi satelit melihat atapnya, bukan tanaman. "
                        "Data tanah dan cuaca tetap tersedia.") % {"type": polygon.element.get_element_type_display() if polygon.element_id else ""},
        SAT_KEY_REJECTED: _("Data tidak tersedia: kunci Agromonitoring ditolak. Periksa kunci di Pengaturan → Satelit; "
                             "kunci baru bisa butuh beberapa jam sampai aktif."),
        SAT_POLYGON_REJECTED: _("Data tidak tersedia: Agromonitoring menolak poligon ini (periksa luas dan bentuknya)."),
        SAT_API_ERROR: _("Data tidak tersedia: layanan Agromonitoring tidak merespons. Coba lagi nanti."),
        SAT_NO_IMAGERY: _("Belum ada citra satelit untuk poligon ini. Citra pertama bisa butuh beberapa hari "
                           "setelah poligon didaftarkan."),
    }.get(reason, _("Data tidak tersedia."))


def ensure_agro_polygon(polygon: FieldPolygon):
    """Register the polygon with Agromonitoring once; returns its id or None.

    A rejected registration is remembered for AGRO_FAIL_TTL (see `satellite_block_reason`).
    """
    if polygon.agro_polygon_id:
        return polygon.agro_polygon_id
    if satellite_block_reason(polygon):
        return None
    fail_key = _fail_key(polygon)
    try:
        r = requests.post(
            f"{AGRO_BASE}/polygons", params={"appid": agro_key(), "duplicated": "true"}, timeout=TIMEOUT,
            json={"name": polygon.name[:60], "geo_json": {"type": "Feature", "properties": {}, "geometry": polygon.geojson}},
        )
        if r.status_code in (401, 403):
            log.warning("Kunci Agromonitoring ditolak (%s)", r.status_code)
            cache.set(fail_key, SAT_KEY_REJECTED, AGRO_FAIL_TTL)
            return None
        if 400 <= r.status_code < 500:
            log.warning("Agromonitoring menolak poligon %s (%s)", polygon.pk, r.status_code)
            cache.set(fail_key, SAT_POLYGON_REJECTED, AGRO_FAIL_TTL)
            return None
        r.raise_for_status()
        pid = str(r.json()["id"])
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        log.warning("Daftar poligon Agromonitoring gagal: %s", exc)
        cache.set(fail_key, SAT_API_ERROR, AGRO_FAIL_TTL)
        return None
    FieldPolygon.objects.filter(pk=polygon.pk).update(agro_polygon_id=pid)
    polygon.agro_polygon_id = pid
    return pid


def _stat(stats):
    if not isinstance(stats, dict) or "mean" not in stats:
        return None
    return {k: stats.get(k) for k in ("min", "median", "mean", "max")}


# The period the satellite card covers. Index statistics cost three calls per pass, so only the latest
# MAX_PASSES passes get them; `pass_count` still counts every pass in the period.
SAT_RANGE_DAYS = (30, 60, 90, 180, 365)
SAT_DEFAULT_DAYS = 60
MAX_PASSES = 12
# The six indices Agromonitoring returns per pass. The extra three are fetched for the latest passes only,
# so one refresh stays under the free tier's 60 calls per minute (12×3 + 6×3 + search + history = 56).
SAT_INDICES = ("ndvi", "evi", "evi2", "nri", "dswi", "ndwi")
BASE_INDICES = ("ndvi", "evi", "ndwi")
EXTRA_INDEX_PASSES = 6


def sat_days(value) -> int:
    try:
        days = int(value)
    except (TypeError, ValueError):
        return SAT_DEFAULT_DAYS
    return days if days in SAT_RANGE_DAYS else SAT_DEFAULT_DAYS


CLEAR_MAX_CLOUD = 20  # % cloud; a cloudier pass shows the clouds, not the crop
CLEAR_MIN_COVERAGE = 70  # % of the polygon with valid pixels


def is_clear(row) -> bool:
    cloud, cover = row.get("cloud"), row.get("coverage")
    return (cloud is None or cloud <= CLEAR_MAX_CLOUD) and (cover is None or cover >= CLEAR_MIN_COVERAGE)


def image_pass(rows):
    """The pass whose NDVI picture is shown: the newest clear one, else the least cloudy (rows are newest first)."""
    with_image = [r for r in rows if r.get("ndvi_image")]
    if not with_image:
        return None
    return next((r for r in with_image if is_clear(r)), None) or min(with_image, key=lambda r: r.get("cloud") or 0)


def fetch_satellite(polygon: FieldPolygon, days=SAT_DEFAULT_DAYS, now=None):
    """Per-pass NDVI/EVI/EVI2/NRI/DSWI/NDWI min/median/mean/max, NDVI history over the period and latest NDVI image.
 Cached 24 h per period."""
    pid = ensure_agro_polygon(polygon)
    if not pid:
        return None
    now = now or timezone.now()
    end = int(now.timestamp())
    start = int((now - timedelta(days=days)).timestamp())

    def fetch():
        key = agro_key()
        passes = _get_json(f"{AGRO_BASE}/image/search", {"polyid": pid, "start": start, "end": end, "appid": key})
        if passes is None:
            return None
        rows = []
        for n, p in enumerate(sorted(passes, key=lambda x: x.get("dt", 0), reverse=True)[:MAX_PASSES]):
            stats_urls = p.get("stats") or {}
            row = {"dt": p.get("dt"), "type": p.get("type"), "cloud": p.get("cl"), "coverage": p.get("dc")}
            for index in (SAT_INDICES if n < EXTRA_INDEX_PASSES else BASE_INDICES):
                url = stats_urls.get(index)
                row[index] = _stat(_get_json(url, {})) if url else None
            row["ndvi_image"] = (p.get("image") or {}).get("ndvi")
            row["ndvi_data"] = (p.get("data") or {}).get("ndvi")
            rows.append(row)
        history = _get_json(f"{AGRO_BASE}/ndvi/history",
                            {"polyid": pid, "start": start, "end": end, "appid": key}) or []
        hist = [{"dt": h.get("dt"), "mean": (h.get("data") or {}).get("mean")} for h in history if (h.get("data") or {}).get("mean") is not None]
        hist.sort(key=lambda h: h["dt"])
        pick = image_pass(rows)
        return {"passes": rows, "history": hist, "latest_image": pick and pick["ndvi_image"],
                "latest_data": pick and pick.get("ndvi_data"),
                "image_pass": pick and {"dt": pick["dt"], "type": pick["type"], "cloud": pick["cloud"],
                                        "clear": is_clear(pick)},
                "pass_count": len(passes), "days": days}

    return _cached(f"sat2:{pid}:{start // 86400}", lambda v: SAT_TTL if v["passes"] else SAT_EMPTY_TTL, fetch)


# Place search — Nominatim (OpenStreetMap), free and keyless. Its usage policy allows at most
# 1 request/s with an identifying User-Agent, so calls are proxied here, cached for a week and throttled.
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_UA = "GoTani/1.0 (aplikasi manajemen kebun)"
GEOCODE_TTL = 7 * 24 * 60 * 60


def search_places(query: str):
    """Desa/kecamatan/kabupaten in Indonesia → [{name, lat, lon, bbox}] or None when unavailable."""
    import time

    q = " ".join((query or "").split())[:100]
    if len(q) < 3:
        return []
    key = "geocode:" + hashlib.sha256(q.lower().encode()).hexdigest()[:24]
    hit = cache.get(key)
    if hit is not None:
        return hit
    if not cache.add("nominatim-throttle", 1, 1):  # someone called within the last second
        time.sleep(1)
        if not cache.add("nominatim-throttle", 1, 1):
            return None
    try:
        r = requests.get(NOMINATIM_URL, timeout=TIMEOUT, headers={"User-Agent": NOMINATIM_UA},
                         params={"q": q, "format": "jsonv2", "countrycodes": "id", "accept-language": "id", "limit": 6})
        r.raise_for_status()
        rows = r.json()
        places = [{"name": p["display_name"], "lat": float(p["lat"]), "lon": float(p["lon"]),
                   "type": p.get("addresstype") or p.get("type"),
                   "bbox": [float(x) for x in p.get("boundingbox") or []]} for p in rows]
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        log.warning("Pencarian lokasi gagal: %s", exc)
        return None
    cache.set(key, places, GEOCODE_TTL)
    return places


ALERT_RAIN_MM = 50
ALERT_GUST_KMH = 40
ALERT_DRY_DAYS = 7
DRY_DAY_MM = 1


def weather_alerts(weather, has_open_field_cycle: bool):
    """Bell alerts for farm roles: heavy rain or strong gusts tomorrow; a dry week while an
 open-field cycle is active. [{kind, title, body, date}]"""
    if not weather or len(weather.get("days") or []) < 2:
        return []
    out = []
    tomorrow = weather["days"][1]
    when = _id_date(tomorrow["date"])
    if (tomorrow.get("rain_mm") or 0) >= ALERT_RAIN_MM:
        out.append({"kind": "weather_rain", "title": _("Hujan lebat besok (%(when)s)") % {"when": when},
                    "body": _("Diperkirakan %(round)s mm. Tunda penyemprotan, cek drainase.") % {"round": round(tomorrow['rain_mm'])},
                    "date": weather["days"][0]["date"]})
    if (tomorrow.get("gust_max") or 0) >= ALERT_GUST_KMH:
        out.append({"kind": "weather_wind", "title": _("Angin kencang besok (%(when)s)") % {"when": when},
                    "body": _("Hembusan hingga %(round)s km/j. Periksa penyangga dan atap.") % {"round": round(tomorrow['gust_max'])},
                    "date": weather["days"][0]["date"]})
    recent = (weather.get("history") or [])[-ALERT_DRY_DAYS:]
    if has_open_field_cycle and len(recent) == ALERT_DRY_DAYS and all((d.get("rain_mm") or 0) < DRY_DAY_MM for d in recent):
        out.append({"kind": "weather_dry", "title": _("%(ALERT_DRY_DAYS)s hari tanpa hujan") % {"ALERT_DRY_DAYS": ALERT_DRY_DAYS},
                    "body": _("Lahan terbuka mungkin perlu irigasi tambahan. Lihat kebutuhan air di Cuaca & Satelit."),
                    "date": recent[-1]["date"]})
    return out


def water_needs(weather, today_index: int = 0):
    """Today's crop water need per active cycle: ET₀ × Kc (mm) − rain (rain ignored under a roof),
 litres = mm × element m². Without Kc only ET₀ is shown."""
    from farm.models import CropCycle

    if not weather or not weather.get("days"):
        return {"et0_mm": None, "rows": []}
    day = weather["days"][today_index]
    et0, rain = day.get("et0_mm"), day.get("rain_mm") or 0
    rows = []
    for cycle in CropCycle.objects.filter(is_active=True).select_related("element", "variety").order_by("element__name"):
        el, kc = cycle.element, cycle.variety.kc
        covered = el.element_type in COVERED_TYPES
        area = cycle.effective_area_m2  # Each crop waters its own share of a shared lingkungan
        row = {"element": el.name, "variety": cycle.variety.name, "kc": kc, "covered": covered,
               "area_m2": area, "need_mm": None, "deficit_mm": None, "litres": None, "cycle": cycle.pk}
        if kc is not None and et0 is not None:
            need = Decimal(str(et0)) * kc
            deficit = max(need - (Decimal("0") if covered else Decimal(str(rain))), Decimal("0"))
            row.update(need_mm=need.quantize(Decimal("0.1")), deficit_mm=deficit.quantize(Decimal("0.1")),
                       litres=(deficit * area).quantize(Decimal("1")))
        rows.append(row)
    return {"et0_mm": et0, "rain_mm": rain, "rows": rows}


def fetch_ndvi_image(polygon: FieldPolygon):
    """Latest NDVI PNG bytes, proxied so the API key never reaches the browser. Cached 24 h."""
    sat = fetch_satellite(polygon)
    url = sat and sat.get("latest_image")
    if not url:
        return None
    # Palette 4 is Agromonitoring's continuous red-yellow-green ramp (the map legend matches it).
    url += ("&" if "?" in url else "?") + "paletteid=4"

    def fetch():
        try:
            r = requests.get(url, timeout=TIMEOUT)
            r.raise_for_status()
        except requests.RequestException as exc:
            log.warning("Unduh citra NDVI gagal: %s", exc)
            return None
        return r.content

    return _cached(f"ndvi-img:{polygon.agro_polygon_id}:{url[-40:]}", SAT_TTL, fetch)


# Fixed NDVI reading scale (the same on every pass and polygon, so two pictures compare honestly).
NDVI_CLASSES = [
    (None, 0.2, "#c8553d", _l("Tanah terbuka / bukan tanaman")),
    (0.2, 0.4, "#f2a65a", _l("Jarang")),
    (0.4, 0.6, "#f6e27f", _l("Sedang")),
    (0.6, 0.8, "#8cc56b", _l("Rimbun")),
    (0.8, None, "#2e7d32", _l("Sangat rimbun")),
]
NDVI_GRID_MAX = 120  # cells per side sent to the browser for the hover readout
R_EARTH = 6378137.0


def ndvi_class(v):
    for i, (lo, hi, _c, _label) in enumerate(NDVI_CLASSES):
        if (lo is None or v >= lo) and (hi is None or v < hi):
            return i
    return len(NDVI_CLASSES) - 1


def _merc_to_lnglat(x, y):
    return math.degrees(x / R_EARTH), math.degrees(2 * math.atan(math.exp(y / R_EARTH)) - math.pi / 2)


def parse_ndvi_tiff(content: bytes):
    """Agromonitoring's single-band float GeoTIFF -> (rows of values, None for no data; [[s, w], [n, e]])."""
    import io

    from PIL import Image

    im = Image.open(io.BytesIO(content))
    if im.mode != "F":
        im = im.convert("F")
    tags = im.tag_v2
    tie, scale = tags.get(33922), tags.get(33550)
    if not tie or not scale or len(tie) < 5:
        raise ValueError("GeoTIFF tanpa georeferensi")
    w, h = im.size
    x0, y0, sx, sy = float(tie[3]), float(tie[4]), float(scale[0]), float(scale[1])
    x1, y1 = x0 + w * sx, y0 - h * sy
    if abs(x0) > 360 or "Mercator" in str(tags.get(34737, "")):
        (west, north), (east, south) = _merc_to_lnglat(x0, y0), _merc_to_lnglat(x1, y1)
    else:
        west, north, east, south = x0, y0, x1, y1
    try:
        nodata = float(tags.get(42113)) if tags.get(42113) is not None else None
    except (TypeError, ValueError):
        nodata = None
    flat = list(im.getdata())
    rows = []
    for j in range(h):
        rows.append([v if (v == v and v != nodata and -1.0 <= v <= 1.0) else None for v in flat[j * w:(j + 1) * w]])
    return rows, [[south, west], [north, east]]


def _ndvi_raw(polygon: FieldPolygon):
    sat = fetch_satellite(polygon)
    url = sat and sat.get("latest_data")
    if not url:
        return sat, None

    def fetch():
        try:
            r = requests.get(url, timeout=TIMEOUT)
            r.raise_for_status()
            rows, bounds = parse_ndvi_tiff(r.content)
        except (requests.RequestException, ValueError, OSError) as exc:
            log.warning("Unduh data NDVI gagal: %s", exc)
            return None
        return {"rows": rows, "bounds": bounds}

    return sat, _cached(f"ndvi-data:{hashlib.sha1(url.encode()).hexdigest()}", SAT_TTL, fetch)


def fetch_ndvi_grid(polygon: FieldPolygon):
    """The shown pass's NDVI values (cached 24 h): exact bounds, classes with their share, a coarse grid for hover."""
    sat, raw = _ndvi_raw(polygon)
    if not raw or not raw["rows"]:
        return None
    rows = raw["rows"]
    h, w = len(rows), len(rows[0])
    valid = [v for r in rows for v in r if v is not None]
    counts = [0] * len(NDVI_CLASSES)
    for v in valid:
        counts[ndvi_class(v)] += 1
    step = max(1, math.ceil(max(w, h) / NDVI_GRID_MAX))
    grid = [[None if v is None else round(v, 3) for v in r[::step]] for r in rows[::step]]
    info = sat.get("image_pass") or {}
    return {
        "bounds": raw["bounds"], "grid": grid, "grid_w": len(grid[0]) if grid else 0, "grid_h": len(grid),
        "mean": round(sum(valid) / len(valid), 3) if valid else None,
        "classes": [{"lo": lo, "hi": hi, "color": c, "label": str(label),
                     "pct": round(n * 100 / len(valid)) if valid else 0}
                    for (lo, hi, c, label), n in zip(NDVI_CLASSES, counts)],
        "dt": info.get("dt"), "type": info.get("type"), "cloud": info.get("cloud"), "clear": info.get("clear", True),
    }


def render_ndvi_png(polygon: FieldPolygon):
    """The NDVI picture on GoTani's fixed scale: one pixel per satellite pixel, no data transparent."""
    import io

    from PIL import Image

    _sat, raw = _ndvi_raw(polygon)
    if not raw or not raw["rows"]:
        return None
    rows = raw["rows"]
    h, w = len(rows), len(rows[0])
    rgb = [tuple(int(c[k:k + 2], 16) for k in (1, 3, 5)) + (235,) for _lo, _hi, c, _label in NDVI_CLASSES]
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    im.putdata([(0, 0, 0, 0) if v is None else rgb[ndvi_class(v)] for r in rows for v in r])
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def public_satellite(sat):
    """Strip upstream URLs (they embed the API key) before sending data to the browser."""
    if not sat:
        return None
    return {
        "passes": [{k: v for k, v in p.items() if k not in ("ndvi_image", "ndvi_data")} for p in sat["passes"]],
        "history": sat["history"],
        "has_image": bool(sat.get("latest_image")),
        "image_pass": sat.get("image_pass"),
        "pass_count": sat.get("pass_count", len(sat["passes"])),
        "days": sat.get("days", SAT_DEFAULT_DAYS),
    }


SAT_CSV_HEADER = ["tanggal", "satelit", "awan_pct", "cakupan_pct"] + [
    f"{index}_{stat}" for index in SAT_INDICES for stat in ("min", "median", "mean", "max")]


def satellite_csv_rows(sat):
    """One row per pass with index statistics, oldest first, dates in Asia/Jakarta."""
    from datetime import datetime, timezone as dt_tz

    rows = []
    for p in sorted((sat or {}).get("passes") or [], key=lambda x: x.get("dt") or 0):
        when = timezone.localtime(datetime.fromtimestamp(p["dt"], tz=dt_tz.utc)) if p.get("dt") else None
        row = [when.strftime("%Y-%m-%d %H:%M") if when else "", p.get("type") or "", p.get("cloud"), p.get("coverage")]
        for index in SAT_INDICES:
            stats = p.get(index) or {}
            row += [stats.get(k) for k in ("min", "median", "mean", "max")]
        rows.append(["" if v is None else v for v in row])
    return rows
