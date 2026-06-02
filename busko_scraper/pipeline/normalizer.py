"""
Normalizer
----------
Maps raw scraped data from any source into the canonical car listing schema.
This is the single place where field names, value formats, and enums are enforced.

Output schema matches exactly what gets stored in PostgreSQL + pgvector.
"""

import re
from typing import Optional


# All enum values are English canonical — cheap to map via a dict, no API call.
# Spanish input from scrapers (bencina, camioneta, etc.) gets folded to English.

FUEL_MAP = {
    "diesel": "diesel",
    "bencina": "gasoline",
    "gasolina": "gasoline",
    "nafta": "gasoline",
    "gasoline": "gasoline",
    "electrico": "electric",
    "eléctrico": "electric",
    "electric": "electric",
    "hibrido": "hybrid",
    "híbrido": "hybrid",
    "hybrid": "hybrid",
    "gas": "gas",
}

TRANSMISSION_MAP = {
    "manual": "manual",
    "automatica": "automatic",
    "automática": "automatic",
    "automatico": "automatic",
    "automático": "automatic",
    "automatic": "automatic",
    "cvt": "automatic",
}

BODY_TYPE_MAP = {
    "camioneta": "pickup",
    "pickup": "pickup",
    "pick-up": "pickup",
    "pick up": "pickup",
    "suv": "suv",
    "sedan": "sedan",
    "sedán": "sedan",
    "hatchback": "hatchback",
    "hatch": "hatchback",
    "furgon": "van",
    "furgón": "van",
    "van": "van",
    "coupe": "coupe",
    "coupé": "coupe",
    "station wagon": "station_wagon",
    "station_wagon": "station_wagon",
    "todo terreno": "suv",
    "todo-terreno": "suv",
}

SELLER_TYPE_MAP = {
    "dealer": "dealer",
    "agencia": "dealer",
    "profesional": "dealer",
    "individual": "individual",
    "particular": "individual",
    "verified_individual": "verified_individual",
    "verificado": "verified_individual",
}


def normalize(raw: dict) -> Optional[dict]:
    normalized = {}

    source = raw.get("source", "").strip().lower()
    source_id = str(raw.get("source_id", "")).strip()
    listing_url = raw.get("listing_url", "").strip()

    if not source or not source_id or not listing_url:
        return None

    normalized["source"] = source
    normalized["source_id"] = source_id
    normalized["listing_url"] = listing_url

    normalized["make"] = _clean_string(raw.get("make"))
    normalized["model"] = _clean_string(raw.get("model"))
    normalized["title"] = _clean_string(raw.get("title"))

    year = _safe_int(raw.get("year"))
    if year and 1970 <= year <= 2026:
        normalized["year"] = year
    else:
        normalized["year"] = None

    # odometer = distance travelled (km). Accept legacy "mileage" key from
    # older scraper dicts as a synonym.
    odometer = _safe_int(raw.get("odometer") or raw.get("mileage"))
    if odometer and 0 <= odometer <= 999999:
        normalized["odometer"] = odometer
    else:
        normalized["odometer"] = None

    # mileage = fuel efficiency (km/L). Scrapers rarely set it directly, so we
    # try to parse it out of free text (title + description) as a fallback.
    mileage_val = None
    raw_mpg = raw.get("fuel_efficiency") or raw.get("km_per_liter")
    if raw_mpg is not None:
        try:
            mileage_val = float(str(raw_mpg).replace(",", "."))
        except (ValueError, TypeError):
            pass
    if mileage_val is None:
        mileage_val = _extract_fuel_efficiency(
            " ".join(filter(None, [raw.get("title"), raw.get("description")]))
        )
    normalized["mileage"] = mileage_val

    price = _safe_int(raw.get("price"))
    if price and price > 100000:
        normalized["price"] = price
    else:
        normalized["price"] = None

    normalized["fuel_type"] = _map_enum(raw.get("fuel_type"), FUEL_MAP)
    normalized["transmission"] = _map_enum(raw.get("transmission"), TRANSMISSION_MAP)
    normalized["body_type"] = _map_enum(raw.get("body_type"), BODY_TYPE_MAP)
    normalized["drive_type"] = _normalize_drive_type(raw.get("drive_type"))
    normalized["seller_type"] = _map_enum(raw.get("seller_type"), SELLER_TYPE_MAP)

    normalized["city"] = _clean_string(raw.get("city"))
    normalized["region"] = _clean_string(raw.get("region")) or _infer_region(raw.get("city"))

    normalized["description"] = _clean_string(raw.get("description"))
    normalized["seller_name"] = _clean_string(raw.get("seller_name"))
    normalized["seller_phone"] = _clean_string(raw.get("seller_phone"))
    normalized["seller_phone_b64"] = raw.get("seller_phone_b64") or None
    normalized["seller_profile_id"] = _clean_string(raw.get("seller_profile_id"))

    # features: free-form JSONB pass-through for seller fields we don't have
    # dedicated columns for (Asientos, Techo, Chasis, Motor size, etc.)
    features = raw.get("features")
    if isinstance(features, dict):
        merged = {k: v for k, v in features.items() if v}
        normalized["features"] = merged or None
    else:
        normalized["features"] = None
    normalized["color"] = _clean_string(raw.get("color"))

    normalized["published_date"] = _parse_date(raw.get("published_date"))
    # first_seen_at / last_seen_at are handled entirely by Storage (INSERT
    # default + ON CONFLICT bump). Normalizer doesn't set timestamps.
    normalized["is_active"] = True

    # NOTE: embedding_text is NOT built here. Scraping stays free of any
    # embedding template / model choice — the embedder builds it at embed time
    # via `build_embedding_text(listing)` so templates can be swapped freely.

    return normalized


def build_embedding_text(listing: dict) -> str:
    """
    Build the text that gets embedded via sentence-transformers.

    IMPORTANT: This exact format must be shared with POC 3.
    When a buyer confirms their need, POC 3 must construct
    a comparable text from the buyer JSON and embed it
    using the same model (paraphrase-multilingual-mpnet-base-v2).
    """
    parts = []

    identity = " ".join(filter(None, [
        listing.get("make"),
        listing.get("body_type"),
        listing.get("model"),
        str(listing.get("year")) if listing.get("year") else None,
    ]))
    if identity.strip():
        parts.append(identity.strip())

    specs = " ".join(filter(None, [
        listing.get("fuel_type"),
        listing.get("transmission"),
        listing.get("drive_type"),
    ]))
    if specs.strip():
        parts.append(specs.strip())

    if listing.get("odometer"):
        parts.append(f"{listing['odometer']} kilometros")

    if listing.get("mileage"):
        parts.append(f"rendimiento {listing['mileage']} km por litro")

    if listing.get("price"):
        parts.append(f"precio {listing['price']} pesos")

    if listing.get("region") or listing.get("city"):
        parts.append(listing.get("region") or listing.get("city"))

    # Description is the richest signal for free-text buyer queries — include it
    # in full. The embedding model's tokenizer will truncate to its max context
    # window (512 tokens for mpnet) on its own if a description is unusually long.
    desc = listing.get("description", "")
    if desc:
        parts.append(desc)

    return ". ".join(parts)


def _clean_string(value) -> Optional[str]:
    if not value:
        return None
    cleaned = str(value).strip()
    return cleaned if cleaned else None


def _safe_int(value) -> Optional[int]:
    if value is None:
        return None
    try:
        cleaned = re.sub(r"[^\d]", "", str(value))
        return int(cleaned) if cleaned else None
    except (ValueError, TypeError):
        return None


def _map_enum(value, mapping: dict) -> Optional[str]:
    if not value:
        return None
    key = str(value).strip().lower()
    return mapping.get(key)


def _normalize_drive_type(value) -> Optional[str]:
    if not value:
        return None
    text = str(value).lower()
    if "4x4" in text or "4wd" in text or "awd" in text or "tracción total" in text:
        return "4x4"
    if "4x2" in text or "2wd" in text or "fwd" in text or "rwd" in text:
        return "4x2"
    return None


def _extract_fuel_efficiency(text: Optional[str]) -> Optional[float]:
    """
    Parse fuel efficiency (km/L) from free Spanish text.

    Handles common patterns sellers use, with values clamped to 3–40 km/L:
      - "12 km/l", "12.5 km/L", "12,5 km/litro"
      - "rendimiento 14 km por litro", "rinde 15 kilómetros por litro"
      - "consumo 6.5 L/100km"  → converted to km/L (100 / 6.5 ≈ 15.4)
      - "100 km con 7 litros"  → 100/7 ≈ 14.3 km/L
    """
    if not text:
        return None
    t = text.lower().replace(",", ".")

    # km/L and variants
    m = re.search(
        r"(\d{1,2}(?:\.\d{1,2})?)\s*(?:km/?\s*l|km/?litro|km\s*por\s*litro|kil[oó]metros\s*por\s*litro)",
        t,
    )
    if m:
        val = float(m.group(1))
        if 3 <= val <= 40:
            return round(val, 2)

    # L/100km → km/L
    m = re.search(r"(\d{1,2}(?:\.\d{1,2})?)\s*(?:l/?100\s*km|litros?\s*/?\s*100\s*km)", t)
    if m:
        l100 = float(m.group(1))
        if 2 <= l100 <= 30:
            return round(100.0 / l100, 2)

    # "rinde/rindo/rendimiento <N> km/L" without explicit unit word
    m = re.search(
        r"(?:rinde|rendimiento|consumo|consume)\s*(?:de\s*)?(\d{1,2}(?:\.\d{1,2})?)\s*km",
        t,
    )
    if m:
        val = float(m.group(1))
        if 3 <= val <= 40:
            return round(val, 2)

    # "X km con Y litros" → X/Y km/L
    m = re.search(r"(\d{2,3})\s*km\s*con\s*(\d{1,2}(?:\.\d{1,2})?)\s*litros?", t)
    if m:
        km = float(m.group(1))
        litros = float(m.group(2))
        if litros > 0:
            val = km / litros
            if 3 <= val <= 40:
                return round(val, 2)

    return None


def _parse_date(value) -> Optional[str]:
    if not value:
        return None
    match = re.search(r"(\d{2})/(\d{2})/(\d{4})", str(value))
    if match:
        day, month, year = match.groups()
        return f"{year}-{month}-{day}"
    return None


def _infer_region(city: Optional[str]) -> Optional[str]:
    if not city:
        return None

    region_map = {
        "Santiago": "Región Metropolitana",
        "Las Condes": "Región Metropolitana",
        "Providencia": "Región Metropolitana",
        "San Miguel": "Región Metropolitana",
        "Vitacura": "Región Metropolitana",
        "Hualpén": "Región Metropolitana",
        "Región Metropolitana": "Región Metropolitana",
        "Valparaíso": "Valparaíso",
        "Viña del Mar": "Valparaíso",
        "Antofagasta": "Antofagasta",
        "Concepción": "Biobío",
        "Los Ángeles": "Biobío",
        "Chillán": "Ñuble",
        "Temuco": "Araucanía",
        "Villarrica": "Araucanía",
        "Talca": "Maule",
        "Curicó": "Maule",
        "Rancagua": "O'Higgins",
        "Iquique": "Tarapacá",
        "Arica": "Arica y Parinacota",
        "Copiapó": "Atacama",
        "La Serena": "Coquimbo",
        "Osorno": "Los Lagos",
        "Puerto Montt": "Los Lagos",
        "Punta Arenas": "Magallanes",
        "Coyhaique": "Aysén",
    }

    return region_map.get(city)
