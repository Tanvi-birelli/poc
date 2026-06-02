"""
Debug script: load the first listing detail page from chileautos,
save the full HTML, and print a full extraction snapshot including
the new seller phone (raw base64 + OCR'd number).
"""
import base64
import logging
import random
import sys
import time

from scrapers.chileautos_scraper import (
    ChileAutosScraper,
    _ocr_phone_from_b64,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)

# Optionally pass a direct URL as argv[1] to skip the listing-collection phase:
#   python debug_first_detail.py https://www.chileautos.cl/vehiculos/detalles/...
DIRECT_URL = sys.argv[1] if len(sys.argv) > 1 else None

scraper = ChileAutosScraper()
scraper.start_session()

try:
    if DIRECT_URL:
        first_url = DIRECT_URL
        logger.info(f"Using provided URL: {first_url}")
    else:
        logger.info("Collecting listing URLs from page 1...")
        stubs = scraper.collect_listing_urls(max_pages=1)
        if not stubs:
            logger.error("No listing URLs found — site may be blocking or selector changed.")
            sys.exit(1)
        first_url = stubs[0]["listing_url"]
        logger.info(f"First listing URL: {first_url}")

    # --- Navigate to detail page ---
    logger.info("Navigating to detail page...")
    scraper.driver.get(first_url)
    scraper._human_like_behavior()
    time.sleep(random.uniform(3, 5))
    scraper._wait_for(
        lambda: scraper.driver.execute_script("return document.readyState") == "complete",
        timeout=30,
        label="detail page readyState",
    )

    # --- Save full HTML ---
    html = scraper.driver.execute_script("return document.documentElement.outerHTML;")
    out_path = "debug_first_detail.html"
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    logger.info(f"Saved HTML ({len(html):,} chars) → {out_path}")

    # --- Extraction snapshot ---
    title        = scraper._extract_title()
    gallery_meta = scraper._extract_gallery_meta()
    key_details  = scraper._extract_key_details()
    detalles     = scraper._extract_tab_items("#details")
    phone_b64    = scraper._extract_seller_phone_b64()
    phone_ocr    = _ocr_phone_from_b64(phone_b64)

    sep = "-" * 60
    print(sep)
    print(f"  URL         : {first_url}")
    print(f"  title       : {title}")
    print(f"  gallery_meta: {gallery_meta}")
    print(f"  key_details : {key_details}")
    print(f"  detalles    : {detalles}")
    print(sep)
    print("  PHONE EXTRACTION")
    if phone_b64:
        # Show only first 80 chars of the b64 so terminal doesn't flood
        preview = phone_b64[:80] + ("…" if len(phone_b64) > 80 else "")
        print(f"  seller_phone_b64 (preview) : {preview}")
        # Save the decoded image for manual inspection
        try:
            raw_bytes = base64.b64decode(phone_b64.split("base64,", 1)[1].strip())
            with open("debug_phone_image.png", "wb") as img_f:
                img_f.write(raw_bytes)
            logger.info("Saved decoded phone image → debug_phone_image.png")
        except Exception as e:
            logger.warning(f"Could not save phone image: {e}")
    else:
        print("  seller_phone_b64           : NOT FOUND (check selector)")
    print(f"  seller_phone (OCR)         : {phone_ocr or 'NOT EXTRACTED'}")
    print(sep)

finally:
    scraper.quit()
    logger.info("Done — browser closed.")
