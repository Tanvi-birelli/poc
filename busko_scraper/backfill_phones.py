"""
Backfill seller phone numbers for existing chileautos listings.
Queries DB for rows missing seller_phone, visits each listing URL,
extracts the base64 phone image, OCRs it, and saves to DB.
"""
import logging
import random
import re
import sys
import time

import psycopg2
from dotenv import load_dotenv
import os

from scrapers.chileautos_scraper import ChileAutosScraper, _ocr_phone_from_b64

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)

DB_CONFIG = {
    "host":     os.getenv("DB_HOST", "localhost"),
    "port":     int(os.getenv("DB_PORT", "5432")),
    "dbname":   os.getenv("DB_NAME", "busko_poc"),
    "user":     os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", "postgres"),
}


def get_listings_without_phone(conn):
    with conn.cursor() as cur:
        cur.execute("""
            SELECT id, listing_url
            FROM car_listings
            WHERE seller_phone IS NULL
              AND source = 'chileautos'
              AND is_active = TRUE
            ORDER BY last_seen_at DESC
        """)
        return cur.fetchall()


def save_phone(conn, listing_id, phone, phone_b64):
    with conn.cursor() as cur:
        cur.execute("""
            UPDATE car_listings
            SET seller_phone = %s, seller_phone_b64 = %s
            WHERE id = %s
        """, (phone, phone_b64, listing_id))
    conn.commit()


def main():
    conn = psycopg2.connect(**DB_CONFIG)
    rows = get_listings_without_phone(conn)
    logger.info(f"Found {len(rows)} listings without a phone number.")

    if not rows:
        logger.info("Nothing to do.")
        return

    scraper = ChileAutosScraper()
    scraper.start_session()

    ok = 0
    failed = 0

    try:
        for i, (listing_id, url) in enumerate(rows, 1):
            logger.info(f"[{i}/{len(rows)}] {url}")
            try:
                scraper.driver.get(url)
                scraper._human_like_behavior()
                time.sleep(random.uniform(2, 4))

                phone_b64 = scraper._extract_seller_phone_b64()
                phone = _ocr_phone_from_b64(phone_b64)

                if phone:
                    save_phone(conn, listing_id, phone, phone_b64)
                    logger.info(f"  saved: {phone}")
                    ok += 1
                else:
                    logger.warning(f"  no phone found")
                    failed += 1

            except Exception as e:
                logger.error(f"  error: {e}")
                failed += 1

    finally:
        scraper.quit()
        conn.close()

    logger.info(f"Done — {ok} saved, {failed} failed/missing.")


if __name__ == "__main__":
    main()
