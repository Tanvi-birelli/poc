"""
Backfill seller phone numbers for Yapo listings.

Two phases:
  Phase 1 — For listings missing seller_profile_id, fetch the detail page
            and extract it from the .contact_name href.
  Phase 2 — For unique seller_profile_ids missing seller_phone, call
            /cnad/GetContactPhone and update all their listings at once.
"""
import json
import logging
import os
import re
import time
import random

import psycopg2
import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)

BASE_URL = "https://www.yapo.cl"
PHONE_URL = f"{BASE_URL}/cnad/GetContactPhone"
Z_TOKEN = "LxNnu7B4ZDpkLK8h4tbeZuLxNnugBdZDpkLKh8dt25Zu"

DB_CONFIG = {
    "host":     os.getenv("DB_HOST", "localhost"),
    "port":     int(os.getenv("DB_PORT", "5432")),
    "dbname":   os.getenv("DB_NAME", "busko_poc"),
    "user":     os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", "postgres"),
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "es-CL,es;q=0.9,en;q=0.8",
    "Referer": "https://www.yapo.cl/",
}


# ── DB helpers ───────────────────────────────────────────────────────

def run_migrations(conn):
    with conn.cursor() as cur:
        cur.execute("ALTER TABLE car_listings ADD COLUMN IF NOT EXISTS seller_profile_id VARCHAR(50);")
        cur.execute("ALTER TABLE car_listings ADD COLUMN IF NOT EXISTS seller_phone VARCHAR(30);")
    conn.commit()


def get_listings_missing_profile_id(conn):
    with conn.cursor() as cur:
        cur.execute("""
            SELECT id, listing_url
            FROM car_listings
            WHERE seller_profile_id IS NULL
              AND source = 'yapo'
              AND is_active = TRUE
            ORDER BY last_seen_at DESC
        """)
        return cur.fetchall()


def update_profile_id(conn, listing_id, profile_id):
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE car_listings SET seller_profile_id = %s WHERE id = %s",
            (profile_id, listing_id),
        )
    conn.commit()


def get_sellers_without_phone(conn):
    with conn.cursor() as cur:
        cur.execute("""
            SELECT DISTINCT seller_profile_id
            FROM car_listings
            WHERE seller_profile_id IS NOT NULL
              AND seller_phone IS NULL
              AND source = 'yapo'
              AND is_active = TRUE
        """)
        return [row[0] for row in cur.fetchall()]


def update_phone_by_seller(conn, seller_profile_id, phone):
    with conn.cursor() as cur:
        cur.execute("""
            UPDATE car_listings
            SET seller_phone = %s
            WHERE seller_profile_id = %s
              AND source = 'yapo'
        """, (phone, seller_profile_id))
        count = cur.rowcount
    conn.commit()
    return count


# ── Phase 1: scrape seller_profile_id from detail pages ──────────────

def extract_profile_id(session, url):
    try:
        resp = session.get(url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "html.parser")
        el = soup.select_one(".contact_name")
        if el:
            href = el.get("href", "")
            m = re.search(r"/user/profile/id/(\d+)", href)
            if m:
                return m.group(1)
    except Exception as e:
        logger.debug(f"  failed: {e}")
    return None


def phase1_backfill_profile_ids(conn, session):
    rows = get_listings_missing_profile_id(conn)
    logger.info(f"Phase 1: {len(rows)} listings missing seller_profile_id")
    if not rows:
        return

    ok = 0
    for i, (lid, url) in enumerate(rows, 1):
        pid = extract_profile_id(session, url)
        if pid:
            update_profile_id(conn, lid, pid)
            ok += 1
        if i % 50 == 0 or i == len(rows):
            logger.info(f"  [{i}/{len(rows)}] extracted {ok} profile IDs so far")
        time.sleep(random.uniform(1.0, 2.0))

    logger.info(f"Phase 1 done — {ok}/{len(rows)} profile IDs saved.")


# ── Phase 2: fetch phones via API ────────────────────────────────────

def get_phone(session, seller_id):
    for action in ("see-phonebusiness1", "see-phonebusiness2"):
        try:
            resp = session.get(PHONE_URL, params={
                "z": Z_TOKEN,
                "adid": seller_id,
                "phoneaction": action,
            }, headers=HEADERS, timeout=10)
            if resp.status_code == 200:
                data = json.loads(resp.text)
                phone = data.get("content", "").strip()
                if phone:
                    return phone
        except Exception:
            continue
    return None


def phase2_backfill_phones(conn, session):
    sellers = get_sellers_without_phone(conn)
    logger.info(f"Phase 2: {len(sellers)} unique sellers without a phone number")
    if not sellers:
        return

    ok = 0
    for i, seller_id in enumerate(sellers, 1):
        phone = get_phone(session, seller_id)
        if phone:
            count = update_phone_by_seller(conn, seller_id, phone)
            logger.info(f"  [{i}/{len(sellers)}] {seller_id} → {phone} ({count} listings updated)")
            ok += 1
        else:
            logger.warning(f"  [{i}/{len(sellers)}] {seller_id} → no phone")

        time.sleep(random.uniform(1.0, 2.0))

    logger.info(f"Phase 2 done — {ok}/{len(sellers)} sellers got phone numbers.")


# ── Main ─────────────────────────────────────────────────────────────

def main():
    conn = psycopg2.connect(**DB_CONFIG)
    run_migrations(conn)

    session = requests.Session()

    phase1_backfill_profile_ids(conn, session)
    phase2_backfill_phones(conn, session)

    conn.close()
    logger.info("All done.")


if __name__ == "__main__":
    main()
