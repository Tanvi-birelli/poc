"""
Chileautos scraper v5
---------------------
Sources:
  1. `gallery_meta` JS object — primary source for make/model/year/price/etc.
  2. Detalles tab (#details) — supplementary label:value rows.

Características and Especificaciones tabs are intentionally skipped.

Run:
    python scraper_v5_uc.py
"""

import json
import re
import time
import unicodedata
from typing import Optional

from seleniumbase import Driver


BASE_URL = "https://www.chileautos.cl"
# Search page — edit query params to filter by make/region/etc.
SEARCH_URL = "https://www.chileautos.cl/vehiculos/"
PAGE_SIZE = 12   # chileautos default cards-per-page
MAX_PAGES = None  # None = scrape all pages; set an int to cap (e.g. 10)


# ------------------------------------------------------------------
# Enum maps (English canonical, matches busko_scraper/pipeline/normalizer.py)
# ------------------------------------------------------------------
FUEL_MAP = {
    "diesel": "diesel",
    "bencina": "gasoline", "gasolina": "gasoline", "nafta": "gasoline",
    "gasoline": "gasoline",
    "electrico": "electric", "eléctrico": "electric", "electric": "electric",
    "hibrido": "hybrid", "híbrido": "hybrid", "hybrid": "hybrid",
    "gas": "gas",
}

TRANSMISSION_MAP = {
    "manual": "manual", "mecánica": "manual", "mecanica": "manual",
    "automatica": "automatic", "automática": "automatic",
    "automatico": "automatic", "automático": "automatic",
    "automatic": "automatic", "cvt": "automatic",
}

BODY_TYPE_MAP = {
    "camioneta": "pickup", "pickup": "pickup", "pick-up": "pickup",
    "pick up": "pickup", "cabina simple": "pickup", "camionetas": "pickup",
    "suv": "suv", "todo terreno": "suv", "todo-terreno": "suv",
    "suv / station wagon": "suv", "crossover": "suv",
    "sedan": "sedan", "sedán": "sedan",
    "hatchback": "hatchback", "hatch": "hatchback", "citycar": "hatchback",
    "furgon": "van", "furgón": "van", "van": "van", "minivan": "van",
    "coupe": "coupe", "coupé": "coupe",
    "convertible": "convertible", "deportivas": "coupe",
    "station wagon": "station_wagon",
}

DRIVE_TYPE_MAP = {
    "4x4": "4x4", "4wd": "4x4", "awd": "4x4", "tracción total": "4x4",
    "4x2": "4x2", "2wd": "4x2",
    "delantera": "fwd", "fwd": "fwd", "tracción delantera": "fwd",
    "trasera": "rwd", "rwd": "rwd", "tracción trasera": "rwd",
}

SELLER_TYPE_MAP = {
    "agencia": "dealer", "dealer": "dealer", "profesional": "dealer",
    "particular": "individual", "individual": "individual",
}


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------
def _slug(s: str) -> str:
    """Spanish label → snake_case ASCII key."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_").lower()
    return s


def _safe_int(v) -> Optional[int]:
    if v is None:
        return None
    digits = re.sub(r"[^\d]", "", str(v))
    return int(digits) if digits else None


def _map_enum(v, mapping) -> Optional[str]:
    if not v:
        return None
    return mapping.get(str(v).strip().lower())



def _infer_transmission_from_text(*texts: Optional[str]) -> Optional[str]:
    """
    Infer transmission from title/badge/URL tokens.
    Patterns: 6at/7at/8at/cvt → automatic; mt/6mt/5mt → manual.
    """
    blob = " ".join([t for t in texts if t]).lower()
    if not blob:
        return None
    if re.search(r"\d+at\b|\bat\b|\bcvt\b|autom[aá]ti[co|ca]|\bauto\b", blob):
        return "automatic"
    if re.search(r"\d*mt\b|\bmanual\b|mec[aá]nica", blob):
        return "manual"
    return None


def _infer_drive_type_from_text(*texts: Optional[str]) -> Optional[str]:
    """
    Fallback when listings don't expose `Drive Type` in the Detalles tab.
    Scans title/version/URL for tokens like 4x4, 4x2, 4wd, awd, fwd, rwd.
    """
    blob = " ".join([t for t in texts if t]).lower()
    if not blob:
        return None
    if re.search(r"\b4\s*x\s*4\b|\b4wd\b|\bawd\b|tracci[oó]n\s*total", blob):
        return "4x4"
    if re.search(r"\b4\s*x\s*2\b|\b2wd\b", blob):
        return "4x2"
    if re.search(r"\bfwd\b|tracci[oó]n\s*delantera|\bdelantera\b", blob):
        return "fwd"
    if re.search(r"\brwd\b|tracci[oó]n\s*trasera|\btrasera\b", blob):
        return "rwd"
    return None


# ------------------------------------------------------------------
# Extractors
# ------------------------------------------------------------------
def extract_gallery_meta(driver) -> dict:
    """Primary source. `var gallery_meta = {...};` injected on every listing."""
    try:
        meta = driver.execute_script(
            "return (typeof gallery_meta !== 'undefined') ? gallery_meta : null;"
        )
        return meta or {}
    except Exception:
        return {}


def extract_tab_items(driver, tab_selector: str) -> dict:
    """
    Parse a tab whose rows are standard `.features-item` → `{name: value}`.
    Works for #details and (mostly) #specifications.
    Uses `textContent` to read content even when the tab/collapse is hidden.
    """
    out = {}
    try:
        rows = driver.find_elements(
            "css selector", f"{tab_selector} .features-item"
        )
    except Exception:
        return out

    for row in rows:
        try:
            name_el = row.find_element("css selector", ".features-item-name")
            val_el = row.find_element("css selector", ".features-item-value")
            name = (name_el.get_attribute("textContent") or "").strip()
            value = (val_el.get_attribute("textContent") or "").strip()
            if name and value:
                out[_slug(name)] = value
        except Exception:
            continue
    return out



def extract_description(driver) -> Optional[str]:
    """Seller free-text from `.comments p`."""
    try:
        el = driver.find_element("css selector", ".comments p")
        text = (el.get_attribute("textContent") or "").strip()
        return text or None
    except Exception:
        return None


def extract_title(driver) -> Optional[str]:
    try:
        return driver.find_element("css selector", "h1").text.strip()
    except Exception:
        return None


# ------------------------------------------------------------------
# Normalization → BUSKO canonical shape
# ------------------------------------------------------------------
def normalize_to_busko(raw: dict, url: str) -> dict:
    """
    Map scraped raw dict → BUSKO schema (English enums, typed ints, features
    JSONB). Same shape as busko_scraper/pipeline/normalizer.py produces.
    """
    meta = raw.get("gallery_meta") or {}
    detalles = raw.get("detalles") or {}

    source_id = meta.get("networkid") or _extract_id_from_url(url)

    out: dict = {
        "source": "chileautos",
        "source_id": source_id,
        "listing_url": url,
        "title": raw.get("title"),
    }

    # make / model / year
    out["make"] = meta.get("make") or detalles.get("marca")
    out["model"] = meta.get("model") or detalles.get("modelo")
    year = meta.get("year") or detalles.get("ano") or detalles.get("ano_modelo")
    out["year"] = _safe_int(year)

    # price (gallery_meta.price is "19,790,188", detalles may be "$18,290,000 CLP")
    price_raw = meta.get("price") or detalles.get("precio")
    out["price"] = _safe_int(price_raw)

    # odometer
    odo_raw = meta.get("odometermin") or detalles.get("kilometros")
    out["odometer"] = _safe_int(odo_raw)

    # fuel, transmission, body, drive
    out["fuel_type"] = _map_enum(
        meta.get("fuelType") or detalles.get("combustible"),
        FUEL_MAP,
    )
    out["transmission"] = _map_enum(
        meta.get("gearType") or meta.get("genericGearType") or detalles.get("transmision"),
        TRANSMISSION_MAP,
    ) or _infer_transmission_from_text(raw.get("title"), meta.get("badge"), url)
    # drive_type: CPO listings expose "Drive Type" in Detalles; GI-AD listings
    # don't — fall back to scanning title / version / URL for 4x4/4x2/fwd/rwd.
    out["drive_type"] = _map_enum(
        detalles.get("drive_type") or detalles.get("traccion"),
        DRIVE_TYPE_MAP,
    ) or _infer_drive_type_from_text(
        raw.get("title"), meta.get("badge"), url
    )
    out["body_type"] = _map_enum(
        meta.get("bodystyle"),
        BODY_TYPE_MAP,
    )

    out["color"] = detalles.get("color") or meta.get("colour") or None

    # region / city
    out["region"] = meta.get("state") or detalles.get("region")
    out["city"] = detalles.get("comuna")

    # seller
    out["seller_type"] = _map_enum(meta.get("contentGroup3"), SELLER_TYPE_MAP)
    out["seller_name"] = None  # chileautos doesn't expose publicly on list page

    # description
    out["description"] = raw.get("description")

    # condition (Usado / Nuevo)
    adtype = (meta.get("adtype") or "").strip().lower()
    if adtype == "usado":
        out["condition"] = "used"
    elif adtype == "nuevo":
        out["condition"] = "new"

    # published_date — meta.publishdate is often "0001-01-01..." (null-ish)
    pub = (meta.get("publishdate") or "")[:10]
    out["published_date"] = pub if pub and pub != "0001-01-01" else None

    # --- features JSONB --------------------------------------------------
    features: dict = {}

    # Parse "Body" like "4 doors 5 seat Sedán" → doors, seats, body_raw
    body_raw = detalles.get("body")
    if body_raw:
        features["body_raw"] = body_raw
        m = re.search(r"(\d+)\s*door", body_raw, re.I)
        if m:
            features["doors"] = int(m.group(1))
        m = re.search(r"(\d+)\s*seat", body_raw, re.I)
        if m:
            features["seats"] = int(m.group(1))

    # Loose extras from Detalles
    for key in ("color_interior", "litros_motor", "cilindros", "cilindrada",
                "puertas", "version", "id_version", "iniciales",
                "ano_modelo", "pais", "tipo_vehiculo", "tipo_categoria",
                "estado_de_los_datos"):
        if key in detalles and detalles[key] and key not in features:
            features[key] = detalles[key]

    # badge from gallery_meta = trim level (e.g. "Torres Glx 1.5t 4wd 6at B")
    if meta.get("badge") and "version" not in features:
        features["version"] = meta["badge"]

    out["features"] = features or None

    # ID for pipeline.storage
    out["is_active"] = True
    return out


def _extract_id_from_url(url: str) -> Optional[str]:
    m = re.search(r"/((?:GI|CP)-AD-\d+)/?$", url)
    return m.group(1) if m else None


# ------------------------------------------------------------------
# Main
# ------------------------------------------------------------------
def scrape_one(driver, url: str) -> dict:
    print(f"\n🔎 {url}")
    driver.get(url)
    # Page needs a moment for gallery_meta script + feature tabs to render
    time.sleep(4)

    raw = {
        "url": url,
        "title": extract_title(driver),
        "gallery_meta": extract_gallery_meta(driver),
        "detalles": extract_tab_items(driver, "#details"),
        "description": extract_description(driver),
    }
    print(
        f"   gallery_meta fields: {len(raw['gallery_meta'])} | "
        f"detalles: {len(raw['detalles'])} | "
        f"description: {'yes' if raw['description'] else 'no'}"
    )
    return normalize_to_busko(raw, url)


# ------------------------------------------------------------------
# Phase 1 — collect listing URLs from search/list pages
# ------------------------------------------------------------------
def collect_listing_urls(driver, search_url: str = SEARCH_URL,
                         page_size: int = PAGE_SIZE,
                         max_pages: Optional[int] = MAX_PAGES) -> list[str]:
    """
    Paginate through chileautos search results and return all detail-page URLs.

    Pagination: ?offset=0, ?offset=12, ?offset=24, …
    Stops when a page returns no new URLs (last page) or max_pages is hit.
    """
    seen: set[str] = set()
    urls: list[str] = []
    page = 0

    while True:
        if max_pages is not None and page >= max_pages:
            print(f"   ⏹  Reached max_pages={max_pages}, stopping collection.")
            break

        offset = page * page_size
        page_url = f"{search_url}?offset={offset}"
        print(f"\n📄 List page {page + 1} — {page_url}")
        driver.get(page_url)
        time.sleep(3)

        # Extract all hrefs pointing to /vehiculos/detalles/
        anchors = driver.find_elements(
            "css selector", "a[href*='/vehiculos/detalles/']"
        )
        new_count = 0
        for a in anchors:
            href = a.get_attribute("href") or ""
            # Normalise to absolute, strip query/fragment
            href = href.split("?")[0].split("#")[0].rstrip("/") + "/"
            if not href.startswith("http"):
                href = BASE_URL + href
            if href not in seen:
                seen.add(href)
                urls.append(href)
                new_count += 1

        print(f"   Found {new_count} new URLs (total so far: {len(urls)})")

        if new_count == 0:
            print("   ✅ No new URLs — reached last page.")
            break

        page += 1

    return urls


def main():
    driver = Driver(uc=True, headless=False, user_data_dir="chrome_profile")
    print("\n⚠️  Solve CAPTCHA once if shown on the homepage.\n")

    driver.get(BASE_URL)
    time.sleep(8)
    print("✅ Session ready\n")

    # --- Phase 1: collect URLs -------------------------------------------
    listing_urls = collect_listing_urls(driver)
    print(f"\n🔗 Collected {len(listing_urls)} listing URLs total.\n")

    # --- Phase 2: scrape each detail page --------------------------------
    results = []
    try:
        for i, url in enumerate(listing_urls, 1):
            print(f"[{i}/{len(listing_urls)}]", end=" ")
            try:
                data = scrape_one(driver, url)
                results.append(data)
            except Exception as e:
                print(f"   ❌ Failed: {e}")
                results.append({"url": url, "error": str(e)})
    finally:
        driver.quit()

    out_path = "chileautos_samples.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)

    print(f"\n💾 Saved {len(results)} listings to {out_path}\n")
    print("=" * 80)
    for r in results:
        if "error" in r:
            print(f"❌ {r['url']} — {r['error']}")
            continue
        print(
            f"✅ {r.get('make')} {r.get('model')} {r.get('year')} | "
            f"{r.get('body_type')}/{r.get('fuel_type')}/{r.get('transmission')}/"
            f"{r.get('drive_type')} | CLP {r.get('price')} | {r.get('city')} | "
            f"features={len(r.get('features') or {})} keys"
        )


if __name__ == "__main__":
    main()
