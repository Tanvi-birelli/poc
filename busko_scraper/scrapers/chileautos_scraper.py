"""
Chileautos Scraper - Used Cars Only + Key Details Extraction
"""
import base64
import io
import json
import logging
import random
import re
import time
import unicodedata
from typing import Optional

import numpy as np
import easyocr
from PIL import Image, ImageOps

# Initialised once — loading the model is expensive
_ocr_reader = None

def _get_ocr_reader():
    global _ocr_reader
    if _ocr_reader is None:
        _ocr_reader = easyocr.Reader(['en'], gpu=False)
    return _ocr_reader

from seleniumbase import Driver
from selenium.webdriver.common.action_chains import ActionChains
from selenium.common.exceptions import WebDriverException


logger = logging.getLogger(__name__)

BASE_URL   = "https://www.chileautos.cl"
SEARCH_URL = "https://www.chileautos.cl/vehiculos/autos-veh%C3%ADculo/usado-tipo/"   # <-- only used cars
PAGE_SIZE  = 12

# ---------- Enum maps (unchanged) ----------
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

# ---------- Helpers ----------
def _slug(s: str) -> str:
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

def _extract_id_from_url(url: str) -> Optional[str]:
    m = re.search(r"/((?:GI|CP|CL)-AD-\d+)/?$", url)
    return m.group(1) if m else None

def _infer_transmission_from_text(*texts: Optional[str]) -> Optional[str]:
    blob = " ".join([t for t in texts if t]).lower()
    if not blob:
        return None
    if re.search(r"\d+at\b|\bat\b|\bcvt\b|autom[aá]ti[co|ca]|\bauto\b|\bautomatic\b|transmisi[oó]n\s*autom[aá]tica", blob):
        return "automatic"
    if re.search(r"\d*mt\b|\bmanual\b|mec[aá]nica|\bm/t\b|transmisi[oó]n\s*manual", blob):
        return "manual"
    return None

def _infer_drive_type_from_text(*texts: Optional[str]) -> Optional[str]:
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

# ---------- Phone OCR ----------
def _ocr_phone_from_b64(b64_str: str) -> Optional[str]:
    if not b64_str:
        return None
    try:
        if "base64," in b64_str:
            b64_str = b64_str.split("base64,", 1)[1]
        img = Image.open(io.BytesIO(base64.b64decode(b64_str.strip()))).convert("L")

        # upscale
        w, h = img.size
        img = img.resize((w * 4, h * 4), Image.LANCZOS)

        # invert if dark background
        if np.array(img).mean() < 128:
            img = ImageOps.invert(img)

        img = ImageOps.autocontrast(img)
        arr = np.array(img)

        results = _get_ocr_reader().readtext(arr, allowlist='0123456789+', detail=0)
        text = re.sub(r"[^\d+]", "", "".join(results))
        return text if len(text) >= 8 else None
    except Exception as e:
        logger.debug(f"OCR failed: {e}")
        return None
# ---------- Main Scraper ----------
class ChileAutosScraper:
    def __init__(
        self,
        search_url: str = SEARCH_URL,
        page_size: int = PAGE_SIZE,
        poll_interval: float = 0.3,
        timeout: float = 60.0,
        page_delay_min: float = 4.0,
        page_delay_max: float = 9.0,
        detail_delay_min: float = 1.5,
        detail_delay_max: float = 3.5,
        block_wait: float = 120.0,
        max_block_retries: int = 3,
        chrome_profile: str = "chrome_profile",
    ):
        self.search_url       = search_url
        self.page_size        = page_size
        self.poll_interval    = poll_interval
        self.timeout          = timeout
        self.page_delay_min   = page_delay_min
        self.page_delay_max   = page_delay_max
        self.detail_delay_min = detail_delay_min
        self.detail_delay_max = detail_delay_max
        self.block_wait        = block_wait
        self.max_block_retries = max_block_retries
        self.chrome_profile    = chrome_profile
        self.driver            = None
        self._headless         = True

    def _human_like_behavior(self):
        try:
            scroll_y = random.randint(100, 800)
            self.driver.execute_script(f"window.scrollBy(0, {scroll_y});")
            time.sleep(random.uniform(0.3, 1.0))
            elements = self.driver.find_elements("css selector", "a, div, button")
            if elements:
                el = random.choice(elements)
                ActionChains(self.driver).move_to_element(el).perform()
                time.sleep(random.uniform(0.2, 0.6))
            self.driver.execute_script("window.blur();")
        except Exception:
            pass

    def start_session(self):
        self._headless = True
        self.driver = Driver(uc=True, headless=True, user_data_dir=self.chrome_profile)
        logger.info("Browser launched in headless mode (no window).")

        self.driver.get(BASE_URL)
        self._wait_for(lambda: self.driver.execute_script("return document.readyState") == "complete",
                       timeout=30, label="homepage load")
        self._human_like_behavior()
        time.sleep(random.uniform(2, 4))

        logger.info(f"Navigating to search page: {self.search_url}")
        self.driver.get(self.search_url)
        self._human_like_behavior()
        time.sleep(random.uniform(2, 4))

        logger.info("Waiting for listing cards...")
        ready = self._wait_for(
            lambda: self.driver.execute_script(
                "return document.querySelector(\"a[href*='/vehiculos/detalles/']\") !== null"
            ),
            timeout=300,
            label="search page cards on startup",
        )
        if ready:
            logger.info("Session ready — listing cards visible.")
        else:
            logger.warning("Listing cards not visible after 5 min. Proceeding anyway.")

    def quit(self):
        if self.driver:
            self.driver.quit()
            self.driver = None

    def _is_blocked(self) -> bool:
        try:
            html_snippet = self.driver.execute_script(
                "return document.body ? document.body.innerHTML.slice(0, 3000) : '';"
            ) or ""
            lower = html_snippet.lower()
            signals = ("you have been blocked", "has been blocked", "captcha",
                       "access denied", "ray id", "verificando que eres humano",
                       "behaviour of the browser")
            robot_blocked = "robot" in lower and (
                "no soy un robot" in lower or "not a robot" in lower
                or "cloudflare" in lower
            )
            matched = [s for s in signals if s in lower]
            if matched or robot_blocked:
                logger.warning(f"Block signals detected: {matched or ['robot+context']}")
                return True
            return False
        except Exception:
            return False

    def _recover_from_block(self, attempt: int = 1, blocked_url: str = None):
        if self._headless:
            self._auto_refresh_datadome_cookie(attempt)
        else:
            wait = min(self.block_wait * (1.5 ** (attempt - 1)), 300)
            logger.warning(f"Block detected (attempt {attempt}) — waiting {wait:.0f}s...")
            time.sleep(wait)
            logger.info("Resuming after block wait.")

    def _auto_refresh_datadome_cookie(self, attempt: int = 1):
        logger.warning(f"DataDome re-challenge (attempt {attempt}) — spawning visible browser...")
        try:
            self.driver.quit()
        except:
            pass
        self.driver = None

        refresh_driver = None
        success = False
        try:
            refresh_driver = Driver(uc=True, headless=False, user_data_dir=self.chrome_profile)
            refresh_driver.get(self.search_url)
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                try:
                    if refresh_driver.execute_script(
                        "return document.querySelector(\"a[href*='/vehiculos/detalles/']\") !== null"
                    ):
                        success = True
                        break
                except:
                    pass
                time.sleep(2)
        except Exception as e:
            logger.warning(f"Visible browser refresh failed: {e}")
        finally:
            if refresh_driver:
                refresh_driver.quit()

        if success:
            logger.info("Cookie refreshed automatically.")
        else:
            logger.warning("Cookie refresh uncertain.")

        time.sleep(2)
        self._headless = True
        self.driver = Driver(uc=True, headless=True, user_data_dir=self.chrome_profile)
        logger.info("Headless driver restarted with fresh cookie.")

    def _debug_page_state(self, url: str):
        try:
            title = self.driver.title
            current_url = self.driver.current_url
            sample_hrefs = self.driver.execute_script("""
                return [...new Set(
                    Array.from(document.querySelectorAll('a[href]'))
                         .map(a => a.getAttribute('href'))
                         .filter(h => h && h.startsWith('/'))
                )].slice(0, 10);
            """) or []
            html_snippet = self.driver.execute_script(
                "return document.body ? document.body.innerHTML.slice(0, 400) : '';"
            ) or ""
            blocked = self._is_blocked()
            logger.warning(
                f"\n{'='*60}\nDEBUG — page did not load expected cards\n"
                f"  Requested : {url}\n  Landed on : {current_url}\n"
                f"  Page title: {title}\n  Blocked?  : {blocked}\n"
                f"  Sample hrefs: {sample_hrefs}\n"
                f"  HTML preview: {html_snippet[:300]!r}\n{'='*60}"
            )
        except Exception as e:
            logger.warning(f"Debug inspection failed: {e}")

    def _wait_for(self, condition_fn, timeout: Optional[float] = None, label: str = "") -> bool:
        deadline = time.monotonic() + (timeout or self.timeout)
        while time.monotonic() < deadline:
            try:
                if condition_fn():
                    return True
            except Exception:
                pass
            time.sleep(self.poll_interval)
        logger.warning(f"Timed out waiting for: {label or 'condition'}")
        return False

    # ---------- Phase 1 ----------
    def collect_listing_urls(self, max_pages: Optional[int] = None, start_page: int = 0) -> list[dict]:
        seen: set[str] = set()
        stubs: list[dict] = []
        page = start_page
        pages_done = 0

        while True:
            if max_pages is not None and pages_done >= max_pages:
                logger.info(f"Reached max_pages={max_pages}, stopping collection.")
                break

            offset = page * self.page_size
            page_url = f"{self.search_url}?offset={offset}"
            logger.info(f"List page {page + 1} (offset={offset}): {page_url}")

            page_loaded = False
            for attempt in range(1, self.max_block_retries + 1):
                try:
                    self.driver.get(page_url)
                except WebDriverException as e:
                    logger.warning(f"Driver error on list page: {e}. Restarting...")
                    self.quit()
                    self.start_session()
                    continue

                self._human_like_behavior()
                time.sleep(random.uniform(2, 5))

                found = self._wait_for(
                    lambda: self.driver.execute_script(
                        "return document.querySelector(\"a[href*='/vehiculos/detalles/']\") !== null"
                    ),
                    timeout=30,
                    label=f"list page {page + 1} cards (attempt {attempt})",
                )

                if found:
                    page_loaded = True
                    break

                if self._is_blocked():
                    if attempt < self.max_block_retries:
                        self._recover_from_block(attempt=attempt, blocked_url=page_url)
                    else:
                        logger.error(f"Still blocked after {self.max_block_retries} retries on page {page + 1}")
                        return stubs
                else:
                    self._debug_page_state(page_url)
                    return stubs

            if not page_loaded:
                return stubs

            raw_hrefs: list[str] = self.driver.execute_script("""
                return Array.from(
                    document.querySelectorAll("a[href*='/vehiculos/detalles/']")
                ).map(a => a.href);
            """) or []

            new_count = 0
            for href in raw_hrefs:
                href = href.split("?")[0].split("#")[0].rstrip("/") + "/"
                if href not in seen:
                    seen.add(href)
                    source_id = _extract_id_from_url(href)
                    stubs.append({
                        "source": "chileautos",
                        "source_id": source_id,
                        "listing_url": href,
                        "is_active": True,
                    })
                    new_count += 1

            logger.info(f"  +{new_count} new URLs (total: {len(stubs)})")

            if new_count == 0:
                logger.info("No new URLs — reached last page.")
                break

            page += 1
            pages_done += 1

            delay = random.uniform(self.page_delay_min, self.page_delay_max)
            logger.debug(f"Waiting {delay:.1f}s before next list page...")
            time.sleep(delay)

        return stubs

    # ---------- Phase 2 ----------
    def scrape_detail_page(self, url: str) -> dict:
        for attempt in range(1, self.max_block_retries + 1):
            try:
                self.driver.get(url)
            except WebDriverException as e:
                logger.warning(f"Driver error on detail page: {e}. Restarting driver...")
                self.quit()
                self.start_session()
                continue

            self._human_like_behavior()
            time.sleep(random.uniform(2, 4))

            ready = self._wait_for(
                lambda: self.driver.execute_script(
                    "return typeof gallery_meta !== 'undefined' && gallery_meta !== null"
                ),
                timeout=60,
                label=f"gallery_meta (attempt {attempt})",
            )

            if ready:
                break

            if self._is_blocked():
                if attempt < self.max_block_retries:
                    self._recover_from_block(attempt=attempt, blocked_url=url)
                else:
                    logger.error(f"Still blocked after {self.max_block_retries} retries: {url}")
                    return {"url": url, "source": "chileautos", "error": "blocked"}
            else:
                logger.warning(f"gallery_meta never appeared on {url}. Attempting fallback extraction.")
                return self._fallback_extract(url)

        phone_b64 = self._extract_seller_phone_b64()
        raw = {
            "url":              url,
            "title":            self._extract_title(),
            "gallery_meta":     self._extract_gallery_meta(),
            "detalles":         self._extract_tab_items("#details"),
            "key_details":      self._extract_key_details(),
            "description":      self._extract_description(),
            "seller_phone_b64": phone_b64,
            "seller_phone":     _ocr_phone_from_b64(phone_b64),
        }
        logger.debug(
            f"gallery_meta={len(raw['gallery_meta'])} | detalles={len(raw['detalles'])} "
            f"| key_details={len(raw['key_details'])} | desc={'yes' if raw['description'] else 'no'} "
            f"| phone={'yes' if raw['seller_phone'] else 'no'}"
        )
        return self._normalize(raw, url)

    def _fallback_extract(self, url: str) -> dict:
        """Extract as much as possible from HTML when gallery_meta is missing."""
        try:
            title = self._extract_title() or ""
            parts = title.split()
            make = parts[0] if parts else None
            model = parts[1] if len(parts) > 1 else None
            year_match = re.search(r"\b(19|20)\d{2}\b", title)
            year = int(year_match.group(0)) if year_match else None

            # Try key_details as fallback source
            key_details = self._extract_key_details()
            price = _safe_int(key_details.get("precio")) if "precio" in key_details else None
            odometer = _safe_int(key_details.get("kilometraje")) if "kilometraje" in key_details else None
            transmission = key_details.get("transmisión")
            fuel_type = key_details.get("combustible")

            return {
                "url": url,
                "source": "chileautos",
                "source_id": _extract_id_from_url(url),
                "title": title,
                "make": make,
                "model": model,
                "year": year,
                "price": price,
                "odometer": odometer,
                "transmission": _map_enum(transmission, TRANSMISSION_MAP),
                "fuel_type": _map_enum(fuel_type, FUEL_MAP),
                "condition": "used",
                "is_active": True,
            }
        except Exception as e:
            return {"url": url, "source": "chileautos", "error": f"fallback_failed: {e}"}

    def _extract_key_details(self) -> dict:
        """
        Extract specs from the key-details-wrapper (below the image gallery).
        Returns dict with normalized keys like 'kilometraje', 'transmisión', 'combustible', 'consumo_mixto'.
        """
        out = {}
        try:
            items = self.driver.find_elements("css selector", ".key-details-item")
            for item in items:
                try:
                    title_elem = item.find_element("css selector", ".key-details-item-title")
                    caption_elem = item.find_element("css selector", ".key-details-item-caption")
                    value = title_elem.text.strip()
                    label = caption_elem.text.strip()
                    if value and label:
                        out[_slug(label)] = value
                except:
                    continue
        except Exception as e:
            logger.debug(f"Key details extraction failed: {e}")
        return out

    def _extract_seller_phone_b64(self) -> Optional[str]:
        """
        Return the raw base64 string from the obfuscated phone-number image.
        Tries multiple known selectors in order.
        """
        try:
            src = self.driver.execute_script("""
                var selectors = [
                    'h3.title-sm img[src*="base64"]',
                    '.seller-info img[src*="base64"]',
                    '.phone-number img[src*="base64"]',
                    '.contact-content img[src*="base64"]',
                    '.dealer-connect img[src*="base64"]'
                ];
                for (var i = 0; i < selectors.length; i++) {
                    var img = document.querySelector(selectors[i]);
                    if (img) return img.getAttribute('src');
                }
                return null;
            """)
            if src and "base64," in src:
                return src
            return None
        except Exception as e:
            logger.debug(f"seller phone b64 extraction failed: {e}")
            return None

    # ---------- DOM extractors ----------
    def _extract_gallery_meta(self) -> dict:
        try:
            meta = self.driver.execute_script(
                "return (typeof gallery_meta !== 'undefined') ? gallery_meta : null;"
            )
            return meta or {}
        except Exception:
            return {}

    def _extract_tab_items(self, tab_selector: str) -> dict:
        out = {}
        try:
            rows = self.driver.find_elements("css selector", f"{tab_selector} .features-item")
        except Exception:
            return out
        for row in rows:
            try:
                name_el = row.find_element("css selector", ".features-item-name")
                val_el  = row.find_element("css selector", ".features-item-value")
                name = (name_el.get_attribute("textContent") or "").strip()
                value = (val_el.get_attribute("textContent") or "").strip()
                if name and value:
                    out[_slug(name)] = value
            except Exception:
                continue
        return out

    def _extract_description(self) -> Optional[str]:
        try:
            el = self.driver.find_element("css selector", ".comments p")
            text = (el.get_attribute("textContent") or "").strip()
            return text or None
        except Exception:
            return None

    def _extract_title(self) -> Optional[str]:
        try:
            return self.driver.find_element("css selector", "h1").text.strip()
        except Exception:
            return None

    # ---------- Normalization ----------
    def _normalize(self, raw: dict, url: str) -> dict:
        meta = raw.get("gallery_meta") or {}
        detalles = raw.get("detalles") or {}
        key_details = raw.get("key_details") or {}
        description = raw.get("description")

        source_id = meta.get("networkid") or _extract_id_from_url(url)

        out = {
            "source": "chileautos",
            "source_id": source_id,
            "listing_url": url,
            "title": raw.get("title"),
        }

        # make / model / year
        out["make"]  = meta.get("make") or detalles.get("marca")
        out["model"] = meta.get("model") or detalles.get("modelo")
        year = meta.get("year") or detalles.get("ano") or detalles.get("ano_modelo")
        out["year"] = _safe_int(year)

        # price
        price_raw = key_details.get("precio") or meta.get("price") or detalles.get("precio")
        out["price"] = _safe_int(price_raw)

        # odometer
        odometer_raw = key_details.get("kilometraje") or meta.get("odometermin") or detalles.get("kilometros")
        out["odometer"] = _safe_int(odometer_raw)

        # fuel type
        fuel_raw = key_details.get("combustible") or meta.get("fuelType") or detalles.get("combustible")
        out["fuel_type"] = _map_enum(fuel_raw, FUEL_MAP)

        # transmission
        trans_raw = (key_details.get("transmisión") or
                     meta.get("gearType") or meta.get("genericGearType") or
                     detalles.get("transmision") or detalles.get("caja_de_cambios"))
        out["transmission"] = (
            _map_enum(trans_raw, TRANSMISSION_MAP) or
            _infer_transmission_from_text(raw.get("title"), meta.get("badge"), description)
        )

        # drive type
        drive_raw = key_details.get("tracción") or detalles.get("drive_type") or detalles.get("traccion")
        out["drive_type"] = (
            _map_enum(drive_raw, DRIVE_TYPE_MAP) or
            _infer_drive_type_from_text(raw.get("title"), meta.get("badge"))
        )

        # body type
        out["body_type"] = _map_enum(meta.get("bodystyle"), BODY_TYPE_MAP)

        # color
        out["color"] = detalles.get("color") or meta.get("colour") or None

        # location
        out["region"] = meta.get("state") or detalles.get("region")
        out["city"]   = detalles.get("comuna")

        # seller
        out["seller_type"] = _map_enum(meta.get("contentGroup3"), SELLER_TYPE_MAP)
        out["seller_name"]      = None
        out["seller_phone_b64"] = raw.get("seller_phone_b64")
        out["seller_phone"]     = raw.get("seller_phone")

        # description / condition
        out["description"] = description
        adtype = (meta.get("adtype") or "").strip().lower()
        out["condition"] = "used" if adtype == "usado" else "new" if adtype == "nuevo" else None

        # published date
        pub = (meta.get("publishdate") or "")[:10]
        out["published_date"] = pub if pub and pub != "0001-01-01" else None

        # features
        features = {}
        body_raw = detalles.get("body")
        if body_raw:
            features["body_raw"] = body_raw
            m = re.search(r"(\d+)\s*door", body_raw, re.I)
            if m:
                features["doors"] = int(m.group(1))
            m = re.search(r"(\d+)\s*seat", body_raw, re.I)
            if m:
                features["seats"] = int(m.group(1))

        # consumption from key_details
        consumption = key_details.get("consumo_mixto")
        if consumption:
            features["consumption"] = consumption

        for key in ("color_interior", "litros_motor", "cilindros", "cilindrada",
                    "puertas", "version", "id_version", "iniciales",
                    "ano_modelo", "pais", "tipo_vehiculo", "tipo_categoria",
                    "estado_de_los_datos"):
            if key in detalles and detalles[key] and key not in features:
                features[key] = detalles[key]

        if meta.get("badge") and "version" not in features:
            features["version"] = meta["badge"]

        out["features"] = features or None
        out["is_active"] = True
        return out

    # ---------- Convenience run ----------
    def run(self, urls: Optional[list] = None, max_pages: Optional[int] = None, out_path: str = "chileautos_output.json") -> list[dict]:
        if urls is None:
            logger.info("Phase 1: collecting listing stubs…")
            urls = self.collect_listing_urls(max_pages=max_pages)
            logger.info(f"Collected {len(urls)} URLs.")

        results = []
        for i, item in enumerate(urls, 1):
            url = item["listing_url"] if isinstance(item, dict) else item
            logger.info(f"[{i}/{len(urls)}] {url}")
            try:
                data = self.scrape_detail_page(url)
                results.append(data)
            except Exception as e:
                logger.error(f"Failed: {url} — {e}")
                results.append({"url": url, "error": str(e)})

        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2, ensure_ascii=False)
        logger.info(f"Saved {len(results)} listings to {out_path}")
        return results


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    scraper = ChileAutosScraper()
    print("\n⚠️  Solve CAPTCHA once if shown on the homepage.\n")
    scraper.start_session()
    try:
        results = scraper.run(max_pages=2, out_path="chileautos_output.json")
    finally:
        scraper.quit()
    print(f"\n💾 Done — {len(results)} listings")