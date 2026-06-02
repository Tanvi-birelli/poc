"""
Enhanced Chileautos Scraper with stealth techniques.
"""

import json
import logging
import random
import re
import time
import unicodedata
from typing import Optional, List, Dict

from seleniumbase import Driver
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
import curl_cffi.requests as curl_req

logger = logging.getLogger(__name__)

BASE_URL = "https://www.chileautos.cl"
SEARCH_URL = "https://www.chileautos.cl/vehiculos/"
PAGE_SIZE = 12

# ------------------------------------------------------------------
# Helpers (same as before)
# ------------------------------------------------------------------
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

# ------------------------------------------------------------------
# Stealth Scraper
# ------------------------------------------------------------------
class ChileAutosStealthScraper:
    def __init__(self, proxy_list: Optional[List[str]] = None, headless: bool = False):
        self.proxy_list = proxy_list or []
        self.current_proxy_idx = 0
        self.headless = headless
        self.driver = None
        self.chrome_profile = "chrome_profile_stealth"

    def _get_next_proxy(self) -> Optional[str]:
        if not self.proxy_list:
            return None
        proxy = self.proxy_list[self.current_proxy_idx % len(self.proxy_list)]
        self.current_proxy_idx += 1
        return proxy

    def _human_like_behavior(self):
        """Simulate human interaction: random scroll, mouse movement, pause."""
        try:
            # Random scroll
            scroll_y = random.randint(100, 800)
            self.driver.execute_script(f"window.scrollBy(0, {scroll_y});")
            time.sleep(random.uniform(0.5, 1.5))
            # Random mouse move to a random element
            elements = self.driver.find_elements(By.CSS_SELECTOR, "a, div, button")
            if elements:
                el = random.choice(elements)
                ActionChains(self.driver).move_to_element(el).perform()
                time.sleep(random.uniform(0.3, 0.8))
        except Exception:
            pass

    def start_session(self):
        """Launch browser with optional proxy and stealth settings."""
        proxy = self._get_next_proxy() if self.proxy_list else None
        driver_kwargs = {
            "uc": True,
            "headless": self.headless,
            "user_data_dir": self.chrome_profile,
        }
        if proxy:
            driver_kwargs["proxy"] = proxy
            logger.info(f"Using proxy: {proxy}")
        self.driver = Driver(**driver_kwargs)
        logger.info("Browser launched (visible).")
        # Warm-up: go to homepage, scroll, wait
        self.driver.get(BASE_URL)
        self._human_like_behavior()
        time.sleep(random.uniform(2, 4))
        logger.info("Session ready.")

    def quit(self):
        if self.driver:
            self.driver.quit()

    def _is_blocked(self) -> bool:
        try:
            html = self.driver.page_source.lower()
            return "you have been blocked" in html or "captcha" in html
        except:
            return False

    def collect_listing_urls(self, max_pages: int = 2) -> List[str]:
        """Collect up to `max_pages` of listing URLs."""
        urls = []
        for page in range(max_pages):
            offset = page * PAGE_SIZE
            page_url = f"{SEARCH_URL}?offset={offset}"
            logger.info(f"Listing page {page+1}: {page_url}")
            self.driver.get(page_url)
            self._human_like_behavior()
            time.sleep(random.uniform(2, 4))

            # Get all detail links
            anchors = self.driver.find_elements(By.CSS_SELECTOR, "a[href*='/vehiculos/detalles/']")
            for a in anchors:
                href = a.get_attribute("href")
                if href and href not in urls:
                    urls.append(href.split("?")[0].rstrip("/") + "/")
            logger.info(f"Found {len(urls)} unique URLs so far")
            if self._is_blocked():
                logger.error("Block detected! Stopping collection.")
                break
        return urls[:20]  # limit to first 20 for test

    def scrape_detail(self, url: str) -> Dict:
        self.driver.get(url)
        self._human_like_behavior()
        time.sleep(random.uniform(2, 5))

        # Try to extract gallery_meta
        meta = self.driver.execute_script("return typeof gallery_meta !== 'undefined' ? gallery_meta : null;") or {}
        title = self.driver.title
        # Simple extraction for test
        return {
            "url": url,
            "title": title,
            "make": meta.get("make"),
            "model": meta.get("model"),
            "year": meta.get("year"),
            "price": meta.get("price"),
        }

    def test_run(self, max_pages=1, max_listings=5):
        """Quick test: collect a few URLs and scrape them."""
        self.start_session()
        try:
            urls = self.collect_listing_urls(max_pages=max_pages)
            logger.info(f"Collected {len(urls)} URLs. Scraping first {max_listings}...")
            results = []
            for i, url in enumerate(urls[:max_listings]):
                logger.info(f"Scraping {i+1}/{min(max_listings, len(urls))}: {url}")
                data = self.scrape_detail(url)
                results.append(data)
                # Save incrementally
                with open("test_output.json", "w") as f:
                    json.dump(results, f, indent=2)
            logger.info(f"Done. Saved {len(results)} listings to test_output.json")
        finally:
            self.quit()

# ------------------------------------------------------------------
# Quick test with curl_cffi to check IP block before browser launch
# ------------------------------------------------------------------
def check_ip_blocked():
    try:
        resp = curl_req.get(BASE_URL, impersonate="chrome110", timeout=10)
        if "you have been blocked" in resp.text.lower():
            print("IP is blocked by DataDome. You need a proxy or VPN.")
            return True
        else:
            print("IP seems clean. Proceeding with browser.")
            return False
    except Exception as e:
        print(f"Check failed: {e}")
        return False

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    
    # Optional: provide a list of free proxies (e.g., from Webshare)
    # proxy_list = ["http://user:pass@ip:port", ...]
    proxy_list = []  # empty = no proxy
    
    if not check_ip_blocked():
        scraper = ChileAutosStealthScraper(proxy_list=proxy_list, headless=False)
        scraper.test_run(max_pages=1, max_listings=3)
    else:
        print("Blocked IP – try using a VPN or a proxy list.")