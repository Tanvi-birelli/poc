"""
Translator
----------
Translates Spanish title + description fields to English.

Two usage modes:

  1. Inline (default) — called by `pipeline.py` during scraping via
     `Translator().translate_listing(dict)`. Each listing is translated before
     it's written to the DB, so scrape → English is one step from the caller's
     perspective.

  2. Standalone CLI — backfills rows that were scraped before translation was
     wired up, or re-translates after changing templates/providers:

         python -m pipeline.translator                 # fill untranslated rows
         python -m pipeline.translator --limit 500
         python -m pipeline.translator --retranslate   # redo everything

Translation backend: deep-translator → GoogleTranslator (free public web API).
Rate-limited to ~1 req/sec to avoid temp IP bans.
"""

import argparse
import logging
import time
from typing import Optional

from deep_translator import GoogleTranslator
from pipeline.storage import Storage

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("Translator")

SRC = "es"
DEST = "en"
RATE_LIMIT_SECONDS = 1.0
MAX_CHARS_PER_CALL = 4500  # Google's web endpoint caps around 5000 chars


class Translator:
    """
    Stateless translation helper. Holds one GoogleTranslator instance and
    rate-limits calls. Used inline by the scraping pipeline and by the
    standalone backfill CLI below.
    """

    def __init__(self, rate_limit_seconds: float = RATE_LIMIT_SECONDS):
        self.rate_limit_seconds = rate_limit_seconds
        self.translator = GoogleTranslator(source=SRC, target=DEST)

    def translate_text(self, text: Optional[str]) -> Optional[str]:
        """Translate one string (None/empty passes through)."""
        if not text:
            return text
        text = text.strip()
        if not text:
            return None
        if len(text) <= MAX_CHARS_PER_CALL:
            time.sleep(self.rate_limit_seconds)
            return self.translator.translate(text)
        out_parts = []
        for chunk in _chunk_text(text, MAX_CHARS_PER_CALL):
            time.sleep(self.rate_limit_seconds)
            out_parts.append(self.translator.translate(chunk))
        return "\n".join(out_parts)

    def translate_listing(self, listing: dict) -> dict:
        """
        Translate title + description in place.
        Spanish stays primary in `title` / `description`; the English output
        goes into `title_en` / `description_en`. Skips if already translated.
        """
        if listing.get("title_en") or listing.get("description_en"):
            return listing

        es_title = listing.get("title")
        es_desc = listing.get("description")

        if es_title:
            try:
                listing["title_en"] = self.translate_text(es_title)
            except Exception as e:
                logger.warning(f"title translation failed: {e}")

        if es_desc:
            try:
                listing["description_en"] = self.translate_text(es_desc)
            except Exception as e:
                logger.warning(f"description translation failed: {e}")

        return listing


class TranslatorPipeline:

    def __init__(self):
        self.storage = Storage()
        self.translator_obj = Translator()
        self.translator = self.translator_obj.translator

    def run(self, limit: Optional[int] = None, retranslate: bool = False):
        if retranslate:
            with self.storage.conn.cursor() as cur:
                cur.execute(
                    "UPDATE car_listings SET title_en = NULL, description_en = NULL"
                )
                self.storage.conn.commit()
            logger.info("Cleared previous translations — will re-translate.")

        rows = self._fetch_untranslated(limit=limit)
        logger.info(f"Rows to translate: {len(rows)}")

        processed = 0
        for row in rows:
            listing_id, title, description = row["id"], row["title"], row["description"]
            try:
                new_title = self._translate(title) if title else None
                new_desc = self._translate(description) if description else None

                self._persist(
                    listing_id=listing_id,
                    title_en=new_title,
                    description_en=new_desc,
                )
                processed += 1
                if processed % 10 == 0:
                    logger.info(f"Translated {processed}/{len(rows)}")
            except Exception as e:
                logger.error(f"Translation failed for id={listing_id}: {e}")
                time.sleep(5)

        logger.info(f"Done. Translated {processed} rows.")

    def _fetch_untranslated(self, limit: Optional[int]) -> list[dict]:
        """Rows whose English translation hasn't been produced yet."""
        sql = """
            SELECT id, title, description
              FROM car_listings
             WHERE (title IS NOT NULL AND title_en IS NULL)
                OR (description IS NOT NULL AND description_en IS NULL)
             ORDER BY last_seen_at DESC
        """
        params: list = []
        if limit:
            sql += " LIMIT %s"
            params.append(limit)
        with self.storage.conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
        return [
            {"id": r[0], "title": r[1], "description": r[2]} for r in rows
        ]

    def _translate(self, text: str) -> str:
        """Translate one string, chunking if it exceeds the API char cap."""
        text = text.strip()
        if not text:
            return text
        if len(text) <= MAX_CHARS_PER_CALL:
            time.sleep(RATE_LIMIT_SECONDS)
            return self.translator.translate(text)

        # Chunk on paragraph boundaries to stay under the per-call limit.
        out_parts = []
        for chunk in _chunk_text(text, MAX_CHARS_PER_CALL):
            time.sleep(RATE_LIMIT_SECONDS)
            out_parts.append(self.translator.translate(chunk))
        return "\n".join(out_parts)

    def _persist(
        self,
        listing_id: int,
        title_en: Optional[str],
        description_en: Optional[str],
    ):
        with self.storage.conn.cursor() as cur:
            cur.execute(
                """
                UPDATE car_listings
                   SET title_en       = COALESCE(%s, title_en),
                       description_en = COALESCE(%s, description_en)
                 WHERE id = %s
                """,
                (title_en, description_en, listing_id),
            )
            self.storage.conn.commit()


def _chunk_text(text: str, max_chars: int) -> list[str]:
    """Break text into <=max_chars chunks on paragraph/newline boundaries."""
    if len(text) <= max_chars:
        return [text]
    chunks, current = [], ""
    for paragraph in text.splitlines(keepends=True):
        if len(current) + len(paragraph) > max_chars:
            if current:
                chunks.append(current)
            # If a single paragraph is bigger than the cap, hard-split it.
            while len(paragraph) > max_chars:
                chunks.append(paragraph[:max_chars])
                paragraph = paragraph[max_chars:]
            current = paragraph
        else:
            current += paragraph
    if current:
        chunks.append(current)
    return chunks


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Translate Yapo listings es → en")
    parser.add_argument("--limit", type=int, default=None,
                        help="Only translate the first N untranslated rows")
    parser.add_argument("--retranslate", action="store_true",
                        help="Clear previous translations and re-translate everything")
    args = parser.parse_args()

    TranslatorPipeline().run(limit=args.limit, retranslate=args.retranslate)
