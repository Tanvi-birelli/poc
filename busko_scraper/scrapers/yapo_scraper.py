"""
Yapo Scraper
------------
Scrapes used car listings from yapo.cl/autos-usados

Site characteristics (verified by analysis):
- Server-side rendered (SSR) — no JS execution needed
- Built on Encuentra24 platform
- Pagination: yapo.cl/autos-usados.{page}
- 30 listings per page, ~1210 pages total (~36k listings)
- Low bot protection — requests + BeautifulSoup works

Two-phase approach:
  Phase 1 (list page)  — extract listing URLs + quick fields (year, price, km, fuel, transmission)
  Phase 2 (detail page) — enrich with full description, reference, publication date
"""

import re
import json
import logging
from typing import Optional
from bs4 import BeautifulSoup

from scrapers.base_scraper import BaseScraper

logger = logging.getLogger(__name__)

BASE_URL = "https://www.yapo.cl"
LIST_URL = "https://www.yapo.cl/autos-usados"


def _slugify_feature_key(key: str) -> str:
    """Spanish label → snake_case ASCII key. 'Estilo del chasis' → 'estilo_del_chasis'."""
    import unicodedata
    s = unicodedata.normalize("NFKD", key).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_").lower()
    return s

# Lowercase model-name → body_type fallback map for the Chilean market.
# Used when title/description don't contain explicit body-type keywords.
MODEL_BODY_TYPE = {
    # Pickups / camionetas
    "hilux": "pickup", "tacoma": "pickup", "l200": "pickup",
    "dmax": "pickup", "d-max": "pickup", "d max": "pickup",
    "ranger": "pickup", "amarok": "pickup", "frontier": "pickup",
    "np300": "pickup", "navara": "pickup", "colorado": "pickup",
    "s10": "pickup", "maverick": "pickup", "dakota": "pickup",
    "ram 700": "pickup", "ram 1500": "pickup", "ram 2500": "pickup",
    "t60": "pickup", "t90": "pickup", "terraza": "pickup",
    "actyon sports": "pickup", "musso": "pickup",
    "strada": "pickup", "hr-v pickup": "pickup",
    "bt-50": "pickup", "bt50": "pickup",
    "great wall wingle": "pickup", "wingle": "pickup",
    "jac t6": "pickup", "jac t8": "pickup",
    "grand tiger": "pickup", "kingkar": "pickup",
    "saveiro": "pickup",
    # SUVs
    "rav4": "suv", "cr-v": "suv", "crv": "suv", "hr-v": "suv", "hrv": "suv",
    "cx-3": "suv", "cx-30": "suv", "cx-5": "suv", "cx-60": "suv", "cx-9": "suv",
    "cx-90": "suv", "tucson": "suv", "santa fe": "suv", "creta": "suv",
    "sportage": "suv", "sorento": "suv", "seltos": "suv", "stonic": "suv",
    "tracker": "suv", "captiva": "suv", "trailblazer": "suv", "tahoe": "suv",
    "suburban": "suv", "equinox": "suv",
    "kuga": "suv", "escape": "suv", "edge": "suv", "explorer": "suv",
    "territory": "suv", "ecosport": "suv", "bronco": "suv", "bronco sport": "suv",
    "x1": "suv", "x2": "suv", "x3": "suv", "x4": "suv", "x5": "suv", "x6": "suv",
    "q2": "suv", "q3": "suv", "q5": "suv", "q7": "suv", "q8": "suv",
    "gla": "suv", "glb": "suv", "glc": "suv", "gle": "suv", "gls": "suv",
    "xc40": "suv", "xc60": "suv", "xc90": "suv",
    "forester": "suv", "outback": "suv", "xv": "suv", "crosstrek": "suv",
    "outlander": "suv", "asx": "suv", "eclipse cross": "suv", "pajero": "suv",
    "montero": "suv", "patrol": "suv", "x-trail": "suv", "xtrail": "suv",
    "kicks": "suv", "qashqai": "suv", "juke": "suv", "murano": "suv",
    "tiguan": "suv", "taos": "suv", "nivus": "suv", "t-cross": "suv", "tcross": "suv",
    "touareg": "suv", "jimny": "suv", "vitara": "suv", "grand vitara": "suv",
    "s-cross": "suv", "scross": "suv",
    "tiggo": "suv", "arrizo": "suv",
    "h1": "suv", "h2": "suv", "h6": "suv", "h9": "suv",
    "cs15": "suv", "cs35": "suv", "cs55": "suv", "cs75": "suv", "cs95": "suv",
    "zs": "suv", "hs": "suv",
    "land cruiser": "suv", "prado": "suv", "fortuner": "suv", "4runner": "suv",
    "cherokee": "suv", "grand cherokee": "suv", "compass": "suv", "renegade": "suv",
    "wrangler": "suv",
    "2008": "suv", "3008": "suv", "5008": "suv", "4008": "suv",
    "c3 aircross": "suv", "c4 cactus": "suv", "c5 aircross": "suv",
    "dr3": "suv", "dr5": "suv", "dr7": "suv",
    # Hatchbacks
    "yaris": "hatchback", "fit": "hatchback", "jazz": "hatchback",
    "march": "hatchback", "mazda2": "hatchback", "mazda 2": "hatchback",
    "polo": "hatchback", "up!": "hatchback", "up": "hatchback",
    "gol": "hatchback", "fox": "hatchback",
    "208": "hatchback", "308": "hatchback",
    "clio": "hatchback", "kwid": "hatchback", "sandero": "hatchback",
    "swift": "hatchback", "baleno": "hatchback", "celerio": "hatchback",
    "i10": "hatchback", "i20": "hatchback", "i30": "hatchback",
    "rio": "hatchback", "picanto": "hatchback",
    "spark": "hatchback", "sail": "hatchback", "onix": "hatchback",
    "a1": "hatchback", "mini": "hatchback",
    "mirage": "hatchback",
    # Sedans
    "corolla": "sedan", "camry": "sedan", "yaris sedan": "sedan",
    "civic": "sedan", "city": "sedan", "accord": "sedan",
    "sentra": "sedan", "versa": "sedan", "altima": "sedan", "tiida": "sedan",
    "elantra": "sedan", "accent": "sedan", "sonata": "sedan",
    "cerato": "sedan", "forte": "sedan", "k5": "sedan", "optima": "sedan",
    "mazda3": "sedan", "mazda 3": "sedan", "mazda6": "sedan", "mazda 6": "sedan",
    "jetta": "sedan", "vento": "sedan", "virtus": "sedan", "passat": "sedan",
    "focus sedan": "sedan", "fiesta sedan": "sedan", "fusion": "sedan",
    "cruze": "sedan", "malibu": "sedan", "aveo sedan": "sedan",
    "logan": "sedan", "symbol": "sedan",
    "dzire": "sedan", "ciaz": "sedan",
    "a3 sedan": "sedan", "a4": "sedan", "a5": "sedan", "a6": "sedan", "a7": "sedan", "a8": "sedan",
    "3 series": "sedan", "5 series": "sedan", "7 series": "sedan",
    "318i": "sedan", "320i": "sedan", "328i": "sedan", "330i": "sedan",
    "520": "sedan", "525": "sedan", "528": "sedan", "530": "sedan",
    "c-class": "sedan", "e-class": "sedan", "s-class": "sedan",
    # Furgones / vans
    "kangoo": "van", "partner": "van", "berlingo": "van",
    "transit": "van", "sprinter": "van", "vito": "van",
    "h100": "van", "h350": "van",
    "urvan": "van", "nv200": "van", "nv350": "van",
    "ducato": "van", "boxer": "van", "jumper": "van",
    "master": "van", "trafic": "van",
    "deliver 3": "van", "deliver 9": "van",
    "g10": "van", "g10 minibus": "van",
    # Coupes
    "mustang": "coupe", "camaro": "coupe", "challenger": "coupe",
    "86": "coupe", "brz": "coupe", "gt86": "coupe",
    "mx-5": "coupe", "miata": "coupe",
    "supra": "coupe", "rx-8": "coupe",
    "220i": "coupe", "m2": "coupe", "m4": "coupe",
    "slc": "coupe", "slc class": "coupe",
}


class YapoScraper(BaseScraper):

    def __init__(self):
        super().__init__(
            rate_limit_min=1.5,
            rate_limit_max=3.5,
        )

    # ------------------------------------------------------------------
    # PHASE 1 — List Page
    # ------------------------------------------------------------------

    def build_list_url(self, page: int) -> str:
        if page == 1:
            return LIST_URL
        return f"{LIST_URL}.{page}"

    def get_total_pages(self) -> int:
        response = self.get(LIST_URL)
        if not response:
            return 0

        soup = BeautifulSoup(response.text, "html.parser")
        pagination_links = soup.select("a[href*='autos-usados.']")
        page_numbers = []
        for link in pagination_links:
            href = link.get("href", "")
            match = re.search(r"autos-usados\.(\d+)", href)
            if match:
                page_numbers.append(int(match.group(1)))

        if page_numbers:
            total = max(page_numbers)
            self.logger.info(f"Total pages detected: {total}")
            return total

        self.logger.warning("Could not detect total pages, defaulting to 1200")
        return 1200

    def scrape_listing_page(self, page: int) -> list[dict]:
        url = self.build_list_url(page)
        self.logger.info(f"Scraping list page {page}: {url}")

        response = self.get(url)
        if not response:
            self.logger.error(f"Failed to fetch list page {page}")
            return []

        soup = BeautifulSoup(response.text, "html.parser")
        listings = []

        card_links = soup.find_all("a", href=re.compile(r"/autos-usados/[^/]+/\d+"))

        seen_urls = set()
        for link in card_links:
            href = link.get("href", "")

            full_url = BASE_URL + href if href.startswith("/") else href
            if full_url in seen_urls:
                continue
            seen_urls.add(full_url)

            id_match = re.search(r"/(\d+)$", href)
            listing_id = id_match.group(1) if id_match else None
            if not listing_id:
                continue

            slug_match = re.search(r"/autos-usados/([^/]+)/\d+", href)
            slug = slug_match.group(1) if slug_match else ""

            card_container = self._find_card_container(link)
            card_text = card_container.get_text(separator=" ", strip=True) if card_container else ""

            listing = {
                "source": "yapo",
                "source_id": listing_id,
                "listing_url": full_url,
                "slug": slug,
                "raw_card_text": card_text,
            }

            price = self._extract_price(card_text)
            if price:
                listing["price"] = price

            year = self._extract_year(card_text)
            if year:
                listing["year"] = year

            mileage = self._extract_mileage(card_text)
            if mileage:
                listing["odometer"] = mileage

            fuel = self._extract_fuel(card_text)
            if fuel:
                listing["fuel_type"] = fuel

            transmission = self._extract_transmission(card_text)
            if transmission:
                listing["transmission"] = transmission

            location = self._extract_location_from_card(card_container or link)
            if location:
                listing["city"] = location

            seller = self._extract_seller_from_card(card_container or link)
            if seller:
                listing["seller_name"] = seller

            make, model = self._parse_make_model_from_slug(slug)
            if make:
                listing["make"] = make
            if model:
                listing["model"] = model

            # Body / drive inference from card text + slug
            infer_text = f"{card_text} {slug}".lower()
            dt = self._extract_drive_type(infer_text)
            if dt:
                listing["drive_type"] = dt
            bt = self._extract_body_type(infer_text) or self._lookup_body_type_by_model(model, card_text)
            if bt:
                listing["body_type"] = bt

            listings.append(listing)

        self.logger.info(f"Page {page}: found {len(listings)} listings")
        return listings

    # ------------------------------------------------------------------
    # PHASE 2 — Detail Page
    # ------------------------------------------------------------------

    def scrape_detail_page(self, url: str) -> Optional[dict]:
        """
        Parse a Yapo detail page. Primary source is the JSON-LD schema.org/Car
        block, which gives clean description/brand/model/price/etc. We fall back
        to the visible label/value panel for Spanish-specific fields (Localización,
        Publicado, Transmisión) and to the breadcrumb for region.
        """
        self.logger.info(f"Scraping detail: {url}")
        response = self.get(url)
        if not response:
            return None

        soup = BeautifulSoup(response.text, "html.parser")
        listing = {
            "source": "yapo",
            "listing_url": url,
        }

        id_match = re.search(r"/(\d+)$", url)
        if id_match:
            listing["source_id"] = id_match.group(1)

        # --- 1. JSON-LD ---
        ld = self._parse_json_ld(response.text)
        if ld:
            if ld.get("name"):
                listing["title"] = ld["name"]
            if ld.get("brand"):
                listing["make"] = ld["brand"]
            model_obj = ld.get("model")
            if isinstance(model_obj, dict) and model_obj.get("name"):
                listing["model"] = model_obj["name"]
            elif isinstance(model_obj, str):
                listing["model"] = model_obj
            if ld.get("vehicleModelDate"):
                listing["year"] = self._safe_int(ld["vehicleModelDate"])
            if ld.get("fuelType"):
                listing["fuel_type"] = ld["fuelType"]
            if ld.get("vehicleTransmission"):
                listing["transmission"] = ld["vehicleTransmission"]
            if ld.get("color"):
                listing["color"] = ld["color"]
            mileage_obj = ld.get("mileageFromOdometer")
            if isinstance(mileage_obj, dict) and mileage_obj.get("value"):
                listing["odometer"] = self._safe_int(mileage_obj["value"])
            offers = ld.get("offers")
            if isinstance(offers, dict) and offers.get("price") is not None:
                try:
                    listing["price"] = int(float(offers["price"]))
                except (ValueError, TypeError):
                    pass
            if ld.get("description"):
                listing["description"] = ld["description"].strip()

        # Prefer the full description from the DOM (JSON-LD truncates with "...")
        desc_div = soup.select_one(".d3-property-about__text")
        if desc_div:
            full_desc = desc_div.get_text("\n", strip=True)
            if full_desc:
                listing["description"] = full_desc

        # --- 2. Label/value panel (Marca | Modelo | Año | Tracción | ...) ---
        # Extracts canonical fields and spills everything else into features.
        panel = self._parse_detail_panel(soup)
        for canonical in ("city", "published_date", "drive_type", "color",
                          "year", "odometer", "price"):
            if panel.get(canonical) and not listing.get(canonical):
                listing[canonical] = panel[canonical]
        # Overwrite cases: panel transmission/fuel are Spanish canonical — use
        # them only if we don't already have a value.
        for overwrite_if_empty in ("transmission", "fuel_type", "make", "model"):
            if panel.get(overwrite_if_empty) and not listing.get(overwrite_if_empty):
                listing[overwrite_if_empty] = panel[overwrite_if_empty]
        if panel.get("features"):
            listing["features"] = panel["features"]

        # --- 3. Breadcrumb for region + city ---
        # The page has many list-widgets that match breadcrumb selectors, so we
        # slice from the LAST "Inicio" onwards to get the real trail:
        #   Inicio > Vehículos > Autos Usados > {Region} > [{City}] > {Title}
        crumbs = [
            li.get_text(" ", strip=True)
            for li in soup.select("[class*='breadcrumb'] li, nav.breadcrumb li, ol.breadcrumb li")
        ]
        crumbs = [c for c in crumbs if c]
        inicio_positions = [i for i, c in enumerate(crumbs) if c == "Inicio"]
        if inicio_positions:
            trail = crumbs[inicio_positions[-1]:]
            # trail[0]=Inicio, [1]=Vehículos, [2]=Autos Usados, [3]=Region, [-1]=Title
            if len(trail) >= 5:
                listing["region"] = trail[3]
            if len(trail) >= 6:
                # City present when trail is 6+ items (Inicio...Region,City,Title)
                city_from_crumb = trail[4]
                if not listing.get("city") or listing["city"] == listing.get("region"):
                    listing["city"] = city_from_crumb
        # If Localización panel gave us a region name (e.g. "Región Metropolitana"),
        # promote it out of the city field.
        if listing.get("city") and listing["city"].lower().startswith("región"):
            if not listing.get("region"):
                listing["region"] = listing["city"]
            listing["city"] = None

        # --- 4. Seller name + type ---
        name_el = soup.select_one(".contact_name")
        if name_el:
            listing["seller_name"] = name_el.get_text(" ", strip=True)
            profile_href = name_el.get("href", "")
            pid = re.search(r"/user/profile/id/(\d+)", profile_href)
            if pid:
                listing["seller_profile_id"] = pid.group(1)

        # "Profesional" seal image = dealer; "verified" icon = verified individual
        contact_block = soup.select_one(".contact_info") or soup
        has_pro_seal = bool(
            contact_block.find("img", title=re.compile("profesional", re.I))
            or contact_block.find(attrs={"alt": re.compile("profesional", re.I)})
        )
        has_verified = bool(contact_block.find(title=re.compile("verificad", re.I)))
        if has_pro_seal:
            listing["seller_type"] = "dealer"
        elif has_verified:
            listing["seller_type"] = "verified_individual"
        else:
            listing["seller_type"] = "individual"

        # --- 5. Inferred body_type / drive_type from title + description ---
        full_text = " ".join(
            filter(None, [listing.get("title"), listing.get("model"),
                          listing.get("description")])
        ).lower()
        listing["drive_type"] = self._extract_drive_type(full_text)
        listing["body_type"] = (
            self._extract_body_type(full_text)
            or self._lookup_body_type_by_model(listing.get("model"), listing.get("title"))
        )

        return listing

    def _parse_json_ld(self, html: str) -> Optional[dict]:
        """Find and parse the schema.org/Car JSON-LD block."""
        for m in re.finditer(
            r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
            html, re.S,
        ):
            raw = m.group(1).strip()
            try:
                data = json.loads(raw, strict=False)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and data.get("@type") == "Car":
                return data
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("@type") == "Car":
                        return item
        return None

    def _parse_detail_panel(self, soup: BeautifulSoup) -> dict:
        """
        Yapo's detail page has a clean label/value panel with rows like:
            Marca         Maxus
            Localización  Villarrica
            Publicado     14/04/2026
            Transmisión   Manual
        We find each label by text and read the adjacent value.
        """
        out: dict = {"features": {}}

        # Canonical labels we map to dedicated columns — everything else in
        # the details panel spills into `features` (JSONB).
        label_to_field = {
            "localización":   "city",
            "localizacion":   "city",
            "publicado":      "published_date",
            "transmisión":    "transmission",
            "transmision":    "transmission",
            "combustible":    "fuel_type",
            "tracción":       "drive_type",
            "traccion":       "drive_type",
            "color":          "color",
            "año":            "year",
            "kilómetros":     "odometer",
            "kilometros":     "odometer",
            "marca":          "make",
            "modelo":         "model",
            "precio":         "price",
            "tipo de vendedor": "seller_type",
        }

        panel = soup.select_one(".d3-property-details")
        if panel:
            lines = [l.strip() for l in panel.get_text("\n").splitlines() if l.strip()]
        else:
            lines = [l.strip() for l in soup.get_text("\n").splitlines() if l.strip()]

        i = 0
        while i < len(lines) - 1:
            key = lines[i]
            value = lines[i + 1]
            key_lower = key.lower()
            field = label_to_field.get(key_lower)
            if field:
                if field == "published_date":
                    m = re.search(r"\d{2}/\d{2}/\d{4}", value)
                    out[field] = m.group(0) if m else None
                elif field == "year":
                    out[field] = self._safe_int(value)
                elif field == "odometer":
                    out[field] = self._clean_mileage(value)
                elif field == "price":
                    out[field] = self._clean_price(value)
                else:
                    out[field] = value
                i += 2
                continue

            # Heuristic for "is this a label/value pair we don't recognize?"
            # Labels on Yapo are short Spanish words/phrases ending without
            # punctuation; values are anything. We only capture when both
            # sides look plausible and we're inside the details panel.
            if (
                panel is not None
                and 2 <= len(key) <= 40
                and " " not in key_lower.split(":")[0][:3]  # not a sentence
                and not re.match(r"^\$|^\d", key)
                and value
                and len(value) <= 120
            ):
                out["features"][_slugify_feature_key(key)] = value
                i += 2
                continue
            i += 1

        if not out["features"]:
            out.pop("features")
        return out


    # ------------------------------------------------------------------
    # EXTRACTION HELPERS
    # ------------------------------------------------------------------

    def _extract_structured_fields(self, soup: BeautifulSoup, listing: dict):
        field_map = {
            "marca":        "make",
            "modelo":       "model",
            "año":          "year",
            "precio":       "price",
            "kilómetros":   "odometer",
            "combustible":  "fuel_type",
            "transmisión":  "transmission",
            "localización": "city",
            "publicado":    "published_date",
        }

        dts = soup.find_all("dt")
        for dt in dts:
            key = dt.get_text(strip=True).lower()
            dd = dt.find_next_sibling("dd")
            if dd and key in field_map:
                value = dd.get_text(strip=True)
                field = field_map[key]
                if field == "year":
                    listing[field] = self._safe_int(value)
                elif field == "odometer":
                    listing[field] = self._clean_mileage(value)
                elif field == "price":
                    listing[field] = self._clean_price(value)
                else:
                    listing[field] = value

        text_blocks = soup.find_all(["p", "span", "div"], string=re.compile(r":\s+\w"))
        for block in text_blocks:
            text = block.get_text(strip=True)
            for key, field in field_map.items():
                if key in text.lower() and ":" in text:
                    value = text.split(":", 1)[-1].strip()
                    if value and field not in listing:
                        listing[field] = value

    def _extract_price(self, text: str) -> Optional[int]:
        match = re.search(r"\$\s*([\d.,]+)", text)
        if match:
            return self._clean_price(match.group(0))
        return None

    def _clean_price(self, text: str) -> Optional[int]:
        digits = re.sub(r"[^\d]", "", text)
        return int(digits) if digits else None

    def _extract_year(self, text: str) -> Optional[int]:
        match = re.search(r"\b(19[9]\d|20[012]\d)\b", text)
        return int(match.group(1)) if match else None

    def _extract_mileage(self, text: str) -> Optional[int]:
        match = re.search(r"([\d.,\']+)\s*km", text, re.I)
        if match:
            return self._clean_mileage(match.group(0))
        return None

    def _clean_mileage(self, text: str) -> Optional[int]:
        digits = re.sub(r"[^\d]", "", text)
        val = int(digits) if digits else None
        if val and val > 999999:
            return None
        return val

    def _extract_fuel(self, text: str) -> Optional[str]:
        text_lower = text.lower()
        if "diesel" in text_lower:
            return "diesel"
        if "bencina" in text_lower:
            return "bencina"
        if "eléctrico" in text_lower or "electrico" in text_lower:
            return "electrico"
        if "híbrido" in text_lower or "hibrido" in text_lower:
            return "hibrido"
        if "gas" in text_lower:
            return "gas"
        return None

    def _extract_transmission(self, text: str) -> Optional[str]:
        text_lower = text.lower()
        if "automática" in text_lower or "automatica" in text_lower or "automático" in text_lower:
            return "automatica"
        if "manual" in text_lower:
            return "manual"
        return None

    def _extract_drive_type(self, text: str) -> Optional[str]:
        if re.search(r"\b4\s*x\s*4\b|\b4wd\b|\bawd\b|tracci[oó]n\s*total|tracci[oó]n\s*4x4", text):
            return "4x4"
        if re.search(r"\b4\s*x\s*2\b|\b2wd\b|\bfwd\b|\brwd\b|tracci[oó]n\s*delantera|tracci[oó]n\s*trasera", text):
            return "4x2"
        return None

    def _lookup_body_type_by_model(self, model: Optional[str], title: Optional[str]) -> Optional[str]:
        """Fall back to a make/model → body_type map for common Chilean models."""
        haystack = " ".join(filter(None, [model, title])).lower()
        if not haystack:
            return None
        # Longer keys first so "grand cherokee" beats "cherokee" etc.
        for key in sorted(MODEL_BODY_TYPE, key=len, reverse=True):
            if re.search(rf"\b{re.escape(key)}\b", haystack):
                return MODEL_BODY_TYPE[key]
        return None

    def _extract_body_type(self, text: str) -> Optional[str]:
        text_lower = text.lower()
        # Keyword order matters: check most specific first
        if re.search(r"\bcamioneta\b|\bpick[- ]?up\b|\bdcab\b|doble\s*cab", text_lower):
            return "pickup"
        if re.search(r"\bfurg[oó]n\b|\bvan\b|\bminibus\b|\bminivan\b", text_lower):
            return "van"
        if re.search(r"\bhatchback\b|\bhatch\b|5\s*puertas", text_lower):
            return "hatchback"
        if re.search(r"\bstation\s*wagon\b|\bstation\b|\bwagon\b|\bsw\b", text_lower):
            return "station_wagon"
        if re.search(r"\bcoup[eé]\b", text_lower):
            return "coupe"
        if re.search(r"\bsed[aá]n\b|\blimusine\b|\blimousine\b|\b4\s*puertas\b", text_lower):
            return "sedan"
        if re.search(r"\bsuv\b|\btodo[- ]?terreno\b|\bcrossover\b", text_lower):
            return "suv"
        return None

    def _find_card_container(self, link_el):
        """Walk up until we hit a container that holds the card's price/year/km text."""
        node = link_el
        for _ in range(6):
            node = node.parent
            if node is None:
                return None
            text = node.get_text(" ", strip=True)
            if "$" in text and "km" in text.lower() and len(text) < 2000:
                return node
        return None

    def _extract_location_from_card(self, link_el) -> Optional[str]:
        parent = link_el
        if parent:
            text = parent.get_text(separator=" ", strip=True)
            regions = [
                "Santiago", "Valparaíso", "Antofagasta", "Concepción",
                "Temuco", "Villarrica", "Viña del Mar", "Rancagua",
                "Talca", "Iquique", "Arica", "Copiapó", "La Serena",
                "Osorno", "Puerto Montt", "Punta Arenas", "Coyhaique",
                "Los Ángeles", "Curicó", "Chillán", "Metropolitana",
                "Las Condes", "Providencia", "Hualpén", "Vitacura",
                "San Miguel",
            ]
            for region in regions:
                if region in text:
                    return region
        return None

    def _extract_seller_from_card(self, link_el) -> Optional[str]:
        """
        On list cards the seller's name appears just after the 'Añadir a favoritos'
        button label and before the car title. Skip UI chrome lines.
        """
        ignore = {"añadir a favoritos", "contactar ahora", "compara este anuncio",
                  "ver en centro", "leer más", "leer mas"}
        if not link_el:
            return None
        lines = [t.strip() for t in link_el.get_text("\n").split("\n") if t.strip()]
        for line in lines[:6]:
            low = line.lower()
            if any(p in low for p in ignore):
                continue
            if re.match(r"^\$|^\d{4}$|^km$|^\d+\s*km$", line):
                continue
            if len(line) < 3 or len(line) > 60:
                continue
            return line
        return None

    def _parse_make_model_from_slug(self, slug: str) -> tuple[Optional[str], Optional[str]]:
        known_makes = [
            "toyota", "chevrolet", "kia", "hyundai", "nissan", "ford",
            "suzuki", "peugeot", "mazda", "mitsubishi", "volkswagen",
            "ssangyong", "renault", "citroen", "chery", "subaru",
            "great-wall", "jeep", "mg", "jac", "fiat", "changan",
            "bmw", "mercedes-benz", "mercedes", "honda", "dodge",
            "mahindra", "maxus", "audi", "volvo", "haval", "ram",
            "geely", "daewoo", "daihatsu", "land-rover", "porsche",
            "skoda", "byd", "seat", "cupra", "livan",
        ]

        slug_lower = slug.lower()
        parts = slug_lower.split("-")

        for make in known_makes:
            make_parts = make.split("-")
            if parts[:len(make_parts)] == make_parts:
                make_clean = make.replace("-", " ").title()
                remaining = parts[len(make_parts):]
                model_parts = []
                for p in remaining[:3]:
                    if re.match(r"^\d{4}$", p) or p in ["diesel", "bencina", "manual", "automatica", "automatico"]:
                        break
                    model_parts.append(p)
                model_clean = " ".join(model_parts).title() if model_parts else None
                return make_clean, model_clean

        return None, None

    def _safe_int(self, value) -> Optional[int]:
        if value is None:
            return None
        try:
            return int(re.sub(r"[^\d]", "", str(value)))
        except (ValueError, TypeError):
            return None
