"""
Storage
-------
PostgreSQL storage layer using psycopg2.
Handles: upsert, deduplication, embedding storage.
"""

import os
import time
import logging
import psycopg2
import psycopg2.extras
from psycopg2 import OperationalError, InterfaceError
from psycopg2.extras import Json
from dotenv import load_dotenv
load_dotenv()
logger = logging.getLogger(__name__)

DB_CONFIG = {
    "host":     os.getenv("DB_HOST", "localhost"),
    "port":     int(os.getenv("DB_PORT", "5432")),
    "dbname":   os.getenv("DB_NAME", "busko_poc"),
    "user":     os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", "postgres"),
}
print("DB CONFIG:", DB_CONFIG)
CREATE_EXTENSION = "CREATE EXTENSION IF NOT EXISTS vector;"

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS car_listings (
    id                  SERIAL PRIMARY KEY,
    source              VARCHAR(50)     NOT NULL,
    source_id           VARCHAR(100)    NOT NULL,
    listing_url         TEXT            NOT NULL,
    title               TEXT,       -- Spanish, primary (as Yapo serves)
    title_en            TEXT,       -- English translation (filled later)
    make                VARCHAR(100),
    model               VARCHAR(100),
    year                INTEGER,
    color               VARCHAR(50),
    odometer            INTEGER,
    mileage             NUMERIC,
    condition           VARCHAR(20)     DEFAULT 'used',
    fuel_type           VARCHAR(30),
    transmission        VARCHAR(20),
    drive_type          VARCHAR(10),
    body_type           VARCHAR(30),
    price               BIGINT,
    seller_name         VARCHAR(200),
    seller_type         VARCHAR(30),
    seller_phone        VARCHAR(30),
    seller_phone_b64    TEXT,
    seller_profile_id   VARCHAR(50),
    region              VARCHAR(100),
    city                VARCHAR(100),
    description         TEXT,       -- Spanish, primary
    description_en      TEXT,       -- English translation (filled later)
    features            JSONB,      -- extra seller-provided fields (Asientos, Techo, Chasis, etc.)
    embedding_text      TEXT,
    published_date      DATE,
    first_seen_at       TIMESTAMP       DEFAULT NOW(),  -- set on INSERT, never updated
    last_seen_at        TIMESTAMP       DEFAULT NOW(),  -- bumped on every re-scrape
    is_active           BOOLEAN         DEFAULT TRUE,
    embedding           VECTOR(768),
    UNIQUE (source, source_id)
);
"""

CREATE_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_listings_make_model ON car_listings(make, model);",
    "CREATE INDEX IF NOT EXISTS idx_listings_price ON car_listings(price);",
    "CREATE INDEX IF NOT EXISTS idx_listings_region ON car_listings(region);",
    "CREATE INDEX IF NOT EXISTS idx_listings_year ON car_listings(year);",
    "CREATE INDEX IF NOT EXISTS idx_listings_body_type ON car_listings(body_type);",
    "CREATE INDEX IF NOT EXISTS idx_listings_fuel_type ON car_listings(fuel_type);",
    "CREATE INDEX IF NOT EXISTS idx_listings_active ON car_listings(is_active);",
    """
    CREATE INDEX IF NOT EXISTS idx_listings_embedding
    ON car_listings
    USING ivfflat (embedding vector_cosine_ops)
    WITH (lists = 100);
    """,
]

LISTING_FIELDS = [
    "source", "source_id", "listing_url",
    "title", "title_en", "make", "model", "year", "color",
    "odometer", "mileage", "fuel_type", "transmission", "drive_type", "body_type",
    "price", "seller_name", "seller_type", "seller_phone", "seller_phone_b64", "seller_profile_id",
    "region", "city", "description", "description_en", "features", "embedding_text",
    "published_date", "is_active",
]


class Storage:

    def __init__(self):
        self.conn = None
        self._connect()
        self._initialize_db()

    def _connect(self):
        try:
            self.conn = psycopg2.connect(**DB_CONFIG)
            self.conn.autocommit = True
            logger.info(f"Connected to PostgreSQL: {DB_CONFIG['host']}:{DB_CONFIG['port']}/{DB_CONFIG['dbname']}")
        except Exception as e:
            logger.error(f"Failed to connect to PostgreSQL: {e}")
            raise

    def _ensure_connected(self):
        """Reopen the connection if it's None or has been closed by the server."""
        if self.conn is None or self.conn.closed:
            logger.warning("DB connection lost — reconnecting...")
            self._connect()

    def _run_with_retry(self, fn, *args, max_attempts: int = 3, **kwargs):
        """
        Execute `fn(*args, **kwargs)` and transparently retry on transient
        DB failures (server hangup, broken socket, container restart).

        On OperationalError / InterfaceError we reconnect and retry with
        exponential backoff (1s, 2s, 4s). After max_attempts we re-raise so
        the pipeline can decide to abort rather than silently looping.
        """
        last_exc = None
        for attempt in range(1, max_attempts + 1):
            try:
                self._ensure_connected()
                return fn(*args, **kwargs)
            except (OperationalError, InterfaceError) as e:
                last_exc = e
                # Force reconnect on next attempt
                try:
                    if self.conn and not self.conn.closed:
                        self.conn.close()
                except Exception:
                    pass
                self.conn = None
                if attempt == max_attempts:
                    logger.error(
                        f"DB call failed after {max_attempts} attempts: {e}"
                    )
                    raise
                backoff = 2 ** (attempt - 1)
                logger.warning(
                    f"DB call failed ({type(e).__name__}: {e}); "
                    f"reconnecting + retrying in {backoff}s "
                    f"(attempt {attempt}/{max_attempts})"
                )
                time.sleep(backoff)
        # Unreachable, but keeps type-checkers happy
        raise last_exc  # type: ignore[misc]

    # DDL migrations: ADD COLUMN IF NOT EXISTS for columns added after initial schema
    _MIGRATIONS = [
        "ALTER TABLE car_listings ADD COLUMN IF NOT EXISTS seller_phone VARCHAR(30);",
        "ALTER TABLE car_listings ADD COLUMN IF NOT EXISTS seller_phone_b64 TEXT;",
        "ALTER TABLE car_listings ADD COLUMN IF NOT EXISTS seller_profile_id VARCHAR(50);",
    ]

    def _initialize_db(self):
        with self.conn.cursor() as cur:
            cur.execute(CREATE_EXTENSION)
            cur.execute(CREATE_TABLE)
            for idx_sql in CREATE_INDEXES:
                try:
                    cur.execute(idx_sql)
                except Exception as e:
                    logger.warning(f"Index creation warning (may already exist): {e}")
                    self.conn.rollback()
            for migration_sql in self._MIGRATIONS:
                try:
                    cur.execute(migration_sql)
                except Exception as e:
                    logger.warning(f"Migration warning: {e}")
                    self.conn.rollback()
            self.conn.commit()
        logger.info("Database initialized successfully")

    # ------------------------------------------------------------------
    # Public DB methods — each is a thin wrapper around an `_*_impl` that
    # `_run_with_retry` invokes. If Postgres drops the connection mid-call,
    # the wrapper reconnects and retries up to 3× before bubbling the error.
    # ------------------------------------------------------------------

    def upsert_many(self, listings: list[dict]) -> tuple[int, int]:
        return self._run_with_retry(self._upsert_many_impl, listings)

    def _upsert_many_impl(self, listings: list[dict]) -> tuple[int, int]:
        saved = 0
        skipped = 0
        with self.conn.cursor() as cur:
            for listing in listings:
                try:
                    if self._upsert_one(cur, listing):
                        saved += 1
                    else:
                        skipped += 1
                except (OperationalError, InterfaceError):
                    # Connection-level failure — let the retry wrapper handle it
                    raise
                except Exception as e:
                    logger.error(f"Error upserting {listing.get('listing_url')}: {e}")
                    skipped += 1
        return saved, skipped

    def _upsert_one(self, cur, listing: dict) -> bool:
        fields = [f for f in LISTING_FIELDS if listing.get(f) is not None]
        values = [
            Json(listing[f]) if isinstance(listing[f], (dict, list)) else listing[f]
            for f in fields
        ]
        placeholders = ", ".join(["%s"] * len(fields))
        field_names = ", ".join(fields)

        # On conflict, update all scraped fields (except the identity pair)
        # plus bump last_seen_at. first_seen_at stays at its original INSERT value.
        update_fields = [f for f in fields if f not in ("source", "source_id")]
        update_parts = [f"{f} = EXCLUDED.{f}" for f in update_fields]
        update_parts.append("last_seen_at = NOW()")
        update_clause = ", ".join(update_parts)

        sql = f"""
            INSERT INTO car_listings ({field_names})
            VALUES ({placeholders})
            ON CONFLICT (source, source_id)
            DO UPDATE SET {update_clause}
            RETURNING id;
        """

        cur.execute(sql, values)
        result = cur.fetchone()
        return result is not None

    def update_listing(self, listing_id: int, data: dict):
        return self._run_with_retry(self._update_listing_impl, listing_id, data)

    def _update_listing_impl(self, listing_id: int, data: dict):
        fields = [f for f in data.keys() if f in LISTING_FIELDS and data[f] is not None]
        if not fields:
            return
        set_clause = ", ".join([f"{f} = %s" for f in fields])
        values = [
            Json(data[f]) if isinstance(data[f], (dict, list)) else data[f]
            for f in fields
        ] + [listing_id]
        with self.conn.cursor() as cur:
            cur.execute(
                f"UPDATE car_listings SET {set_clause} WHERE id = %s",
                values,
            )

    def update_embedding(
        self,
        listing_id: int,
        embedding: list[float],
        embedding_text: str | None = None,
    ):
        return self._run_with_retry(
            self._update_embedding_impl, listing_id, embedding, embedding_text
        )

    def _update_embedding_impl(
        self,
        listing_id: int,
        embedding: list[float],
        embedding_text: str | None,
    ):
        with self.conn.cursor() as cur:
            if embedding_text is not None:
                cur.execute(
                    "UPDATE car_listings SET embedding = %s, embedding_text = %s WHERE id = %s",
                    (embedding, embedding_text, listing_id),
                )
            else:
                cur.execute(
                    "UPDATE car_listings SET embedding = %s WHERE id = %s",
                    (embedding, listing_id),
                )

    def get_listings_without_description(self, limit: int = 1000) -> list[tuple]:
        return self._run_with_retry(
            self._get_listings_without_description_impl, limit
        )

    def _get_listings_without_description_impl(self, limit: int) -> list[tuple]:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, listing_url
                FROM car_listings
                WHERE description IS NULL AND is_active = TRUE
                ORDER BY last_seen_at DESC
                LIMIT %s
                """,
                (limit,),
            )
            return cur.fetchall()

    def get_listings_without_embedding(self, limit: int = 1000) -> list[dict]:
        return self._run_with_retry(
            self._get_listings_without_embedding_impl, limit
        )

    def _get_listings_without_embedding_impl(self, limit: int) -> list[dict]:
        """
        Return the raw fields needed to build embedding_text at embed time.
        Embedding text is NOT persisted at scrape time — the embedder builds it
        per row via `normalizer.build_embedding_text()` so the template/model
        can be swapped without a reingest.
        """
        fields = [
            "id", "body_type", "make", "model", "year",
            "fuel_type", "transmission", "drive_type",
            "odometer", "mileage", "price", "region", "city", "description",
        ]
        select = ", ".join(fields)
        with self.conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT {select}
                FROM car_listings
                WHERE embedding IS NULL
                  AND is_active = TRUE
                ORDER BY last_seen_at DESC
                LIMIT %s
                """,
                (limit,),
            )
            rows = cur.fetchall()
        return [dict(zip(fields, row)) for row in rows]

    def get_total_count(self) -> int:
        return self._run_with_retry(self._get_total_count_impl)

    def _get_total_count_impl(self) -> int:
        with self.conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM car_listings WHERE is_active = TRUE")
            return cur.fetchone()[0]

    def close(self):
        if self.conn:
            self.conn.close()
