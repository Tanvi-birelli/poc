# Busko POC 2 — Design & Working Document

## 1. Goal

Build a searchable database of Chilean used-car listings from multiple sources, with semantic vector search for POC 3 (buyer matching app) to consume.

## 2. Data Sources

### Yapo.cl
- **Type:** Server-side rendered classifieds site (Encuentra24 platform)
- **Scale:** ~36,000 used-car listings across ~1,210 pages
- **Access:** Plain HTTP — `requests` + BeautifulSoup, no browser needed
- **Bot protection:** Minimal — User-Agent rotation is sufficient
- **Data extraction:**
  - List page: price, year, km, fuel, transmission, location, seller name from card HTML
  - Detail page: JSON-LD `schema.org/Car` block (primary), DOM label/value panel (fallback), breadcrumb (region/city)
  - Seller profile ID: from `.contact_name` href → `/user/profile/id/{ID}`
  - Phone: REST API `GET /cnad/GetContactPhone?z={token}&adid={seller_id}` → `{"content":"+56..."}`
- **Key discovery:** The phone API accepts a static `z` fingerprint token — no reCAPTCHA, no session binding. One token works for all sellers forever (until they rotate it).

### Chileautos.cl
- **Type:** JavaScript-heavy dynamic site
- **Scale:** Unknown total, 12 listings per page
- **Access:** Selenium with undetected-chromedriver (SeleniumBase `uc=True`)
- **Bot protection:** DataDome — requires persisted Chrome profile for cookie continuity, visible browser re-challenge when blocked
- **Data extraction:**
  - List page: wait for `a[href*='/vehiculos/detalles/']` selector, extract URLs via JS
  - Detail page: wait for `gallery_meta` JS object → richest source (make, model, year, price, odometer, fuel, body, color, publish date)
  - Key details: `.key-details-item` elements (precio, kilometraje, transmisión, consumo_mixto)
  - Features: `#details .features-item` rows → JSONB
  - Description: `.comments p`
  - Phone: base64 PNG in `h3.title-sm img[src*="base64"]` → decode → OCR via easyocr

## 3. Pipeline Architecture

```
                    ┌──────────────┐     ┌──────────────────┐
                    │  Yapo.cl     │     │  Chileautos.cl   │
                    │  (requests)  │     │  (Selenium)      │
                    └──────┬───────┘     └────────┬─────────┘
                           │                      │
                           ↓                      ↓
                    ┌─────────────────────────────────────┐
                    │         raw dict per listing        │
                    │  {source, source_id, listing_url,   │
                    │   title, make, model, year, price,  │
                    │   odometer, fuel_type, description, │
                    │   seller_phone, features, ...}      │
                    └──────────────┬──────────────────────┘
                                   │
                                   ↓
                    ┌─────────────────────────────────────┐
                    │         normalizer.py               │
                    │  • Spanish → English enum mapping   │
                    │  • Validation (year, price, km)     │
                    │  • Fuel efficiency extraction       │
                    │  • Drive/body type inference        │
                    │  • Region inference from city       │
                    └──────────────┬──────────────────────┘
                                   │
                                   ↓
                    ┌─────────────────────────────────────┐
                    │         storage.py                  │
                    │  PostgreSQL + pgvector              │
                    │  • UPSERT on (source, source_id)   │
                    │  • first_seen_at frozen on INSERT   │
                    │  • last_seen_at bumped every pass   │
                    │  • Auto-retry on connection loss    │
                    └──────────────┬──────────────────────┘
                                   │
                    ┌──────────────┼──────────────────────┐
                    ↓              ↓                      ↓
             ┌────────────┐ ┌────────────┐ ┌──────────────────┐
             │ translator │ │  embedder  │ │ search_api.py    │
             │ ES → EN    │ │ 768-dim    │ │ FastAPI          │
             │ (optional) │ │ mpnet      │ │ POST /search     │
             │ 1 req/sec  │ │ (separate) │ │ cosine + filters │
             └────────────┘ └────────────┘ └──────────────────┘
```

### Pipeline Orchestration

**Yapo (`ScrapingPipeline`):**
1. Detect total pages from site pagination
2. Per page: scrape list → upsert stubs → scrape each detail → normalize → upsert enriched
3. Supports `--start-page` for crash recovery
4. Aborts after 3 consecutive DB failures

**Chileautos (`ChileAutosPipeline`):**
1. Start browser session → navigate to search page
2. Phase 1: collect all listing URLs from paginated search (waits for JS)
3. Upsert minimal stubs immediately
4. Phase 2: for each URL → scrape detail → normalize → upsert enriched
5. Saves after every listing (crash loses at most 1 record)
6. Handles DataDome blocks: detect → spawn visible browser → re-challenge → resume headless

## 4. Database Schema

```sql
car_listings (
    -- Identity
    id              SERIAL PRIMARY KEY,
    source          VARCHAR(50) NOT NULL,    -- 'yapo' or 'chileautos'
    source_id       VARCHAR(100) NOT NULL,   -- listing ID from source
    listing_url     TEXT NOT NULL,
    UNIQUE (source, source_id),

    -- Vehicle
    title           TEXT,                    -- Spanish
    title_en        TEXT,                    -- English (filled by translator)
    make            VARCHAR(100),
    model           VARCHAR(100),
    year            INTEGER,
    color           VARCHAR(50),
    body_type       VARCHAR(30),             -- sedan, pickup, suv, van, hatchback, coupe, station_wagon
    condition       VARCHAR(20) DEFAULT 'used',

    -- Specs
    odometer        INTEGER,                 -- km driven
    mileage         NUMERIC,                 -- km/L fuel efficiency
    fuel_type       VARCHAR(30),             -- diesel, gasoline, electric, hybrid, gas
    transmission    VARCHAR(20),             -- manual, automatic
    drive_type      VARCHAR(10),             -- 4x4, 4x2

    -- Pricing & Location
    price           BIGINT,                  -- CLP
    region          VARCHAR(100),
    city            VARCHAR(100),

    -- Content
    description     TEXT,                    -- Spanish
    description_en  TEXT,                    -- English
    features        JSONB,                   -- extra seller fields (seats, engine, doors, etc.)

    -- Seller
    seller_name     VARCHAR(200),
    seller_type     VARCHAR(30),             -- dealer, individual, verified_individual
    seller_phone    VARCHAR(30),
    seller_phone_b64 TEXT,                   -- chileautos: raw base64 source
    seller_profile_id VARCHAR(50),           -- yapo: profile ID for phone API

    -- Temporal
    published_date  DATE,
    first_seen_at   TIMESTAMP DEFAULT NOW(), -- frozen on INSERT
    last_seen_at    TIMESTAMP DEFAULT NOW(), -- bumped on every UPSERT
    is_active       BOOLEAN DEFAULT TRUE,

    -- Embeddings
    embedding_text  TEXT,                    -- text passed to model (built at embed time)
    embedding       VECTOR(768)              -- cosine-normalized
)
```

**Indexes:** make/model, price, region, year, body_type, fuel_type, is_active, IVFFlat on embedding (100 lists)

## 5. Normalization Rules

### Enum Mappings (Spanish → English)

| Field | Spanish | Canonical English |
|-------|---------|-------------------|
| fuel_type | bencina, gasolina, nafta | gasoline |
| fuel_type | diesel | diesel |
| fuel_type | eléctrico, electrico | electric |
| fuel_type | híbrido, hibrido | hybrid |
| transmission | automática, automático, cvt | automatic |
| transmission | manual, mecánica | manual |
| body_type | camioneta, pick-up | pickup |
| body_type | furgón, van, minivan | van |
| body_type | sedán | sedan |
| body_type | todo terreno, crossover | suv |
| seller_type | agencia, profesional | dealer |
| seller_type | particular | individual |
| seller_type | verificado | verified_individual |

### Validation

| Field | Rule |
|-------|------|
| year | 1970 – current_year+1 |
| price | > 100,000 CLP |
| odometer | 0 – 999,999 km |
| mileage (km/L) | 3 – 40 |

### Inference

- **Body type:** regex on title/description for keywords (camioneta, SUV, sedán, etc.), fallback to 100+ model→body_type lookup dict
- **Drive type:** regex for 4x4, 4wd, awd, tracción total, fwd, rwd
- **Fuel efficiency:** extracted from free text ("12 km/L", "consumo 6.5 L/100km" → converted, "rinde 14 km por litro", "100 km con 7 litros" → division)
- **Region:** inferred from city name via hardcoded mapping (Santiago → Región Metropolitana, etc.)

## 6. Embedding & Search Contract (POC 3)

| Item | Value |
|------|-------|
| Model | `paraphrase-multilingual-mpnet-base-v2` |
| Dimensions | 768, cosine-normalized |
| Endpoint | `POST /api/v1/cars/search` |
| Distance | pgvector `<=>` cosine |

### Embedding Text Format

```
{body_type} {make} {model} {year}.
{fuel_type} {transmission} {drive_type}.
{odometer} kilometros.
rendimiento {mileage} km por litro.
precio {price} pesos.
{region or city}.
{description}
```

Joined with `. ` — model tokenizer auto-truncates at 512 tokens.

**POC 3 must construct buyer query text in the same format and embed with the same model.**

### Search API Request

```json
POST /api/v1/cars/search
{
  "summary": "camioneta diesel 4x4 para el campo",
  "car_json": {
    "budget": 10000000,
    "body_type": ["pickup"],
    "year": [2018]
  },
  "top_k": 5
}
```

Filters extracted from `car_json`: max_price from budget, body_type exact match, year ±2 range.

## 7. Backfill Scripts

### backfill_phones.py (Chileautos)
- Queries DB for chileautos listings with `seller_phone IS NULL`
- Opens each URL in browser
- Extracts base64 image → easyocr → phone number
- Updates `seller_phone` + `seller_phone_b64` per listing

### backfill_yapo_phones.py (Yapo)
- **Phase 1:** Queries listings with `seller_profile_id IS NULL`, fetches each detail page, extracts profile ID from `.contact_name` href
- **Phase 2:** Gets unique sellers with `seller_phone IS NULL`, calls `/cnad/GetContactPhone` API once per seller, updates ALL their listings
- Auto-runs DB migrations on start

## 8. CLI Usage

```bash
# Yapo: scrape 50 pages with detail enrichment
python -m pipeline.pipeline --source yapo --pages 50

# Yapo: resume from page 30 (after crash)
python -m pipeline.pipeline --source yapo --pages 50 --start-page 30

# Yapo: list pages only (fast, no details)
python -m pipeline.pipeline --source yapo --pages all --skip-details

# Yapo: scrape + inline translate
python -m pipeline.pipeline --source yapo --pages 10 --translate

# Chileautos: scrape 5 pages
python -m pipeline.pipeline --source chileautos --pages 5

# Translate (separate, all untranslated rows)
python -m pipeline.translator
python -m pipeline.translator --limit 20

# Embed (separate, all unembedded rows)
python -m pipeline.embedder
python -m pipeline.embedder --batch-size 32

# Backfill phones
python backfill_yapo_phones.py
python backfill_phones.py

# Search API
uvicorn pipeline.search_api:app --host 0.0.0.0 --port 8001 --reload

# Debug
python debug_first_detail.py
python debug_first_detail.py "https://www.chileautos.cl/vehiculos/detalles/..."
python test_phone_ocr.py
```

## 9. Dependencies

### Python (requirements.txt)
```
requests, beautifulsoup4, lxml          # Yapo scraping
seleniumbase                            # Chileautos scraping (MISSING from file)
psycopg2-binary, pgvector               # PostgreSQL + vector storage
sentence-transformers                   # Embedding generation
fastapi, uvicorn, pydantic              # Search API
deep-translator                         # Translation (MISSING from file)
python-dotenv                           # Config
Pillow, easyocr                         # Phone OCR (Chileautos)
```

### System
- PostgreSQL 16 with pgvector extension (Docker recommended)
- Python 3.13

### External Services
- yapo.cl — scraping target
- chileautos.cl — scraping target (DataDome protected)
- Google Translate — translation backend (via deep-translator)

## 10. Environment Variables (.env)

```
DB_HOST=localhost
DB_PORT=5432
DB_NAME=busko_poc
DB_USER=postgres
DB_PASSWORD=postgres
```

## 11. File Map

```
busko_scraper/
├── scrapers/
│   ├── __init__.py              # Exports YapoScraper, ChileAutosScraper
│   ├── base_scraper.py          # HTTP client: UA rotation, rate limit, retry
│   ├── yapo_scraper.py          # Yapo: list + detail scraping (requests+BS4)
│   └── chileautos_scraper.py    # Chileautos: Selenium, DataDome, phone OCR
├── pipeline/
│   ├── __init__.py
│   ├── pipeline.py              # Orchestrator: ScrapingPipeline + ChileAutosPipeline
│   ├── normalizer.py            # Raw → canonical schema, enum maps, validation
│   ├── storage.py               # PostgreSQL upsert, migrations, retry logic
│   ├── embedder.py              # Batch embedding (mpnet 768-dim)
│   ├── translator.py            # ES→EN translation (Google Translate)
│   └── search_api.py            # FastAPI search endpoint
├── backfill_phones.py           # Chileautos phone backfill (OCR)
├── backfill_yapo_phones.py      # Yapo phone backfill (API, 2-phase)
├── debug_first_detail.py        # Chileautos debug tool
├── test_phone_ocr.py            # OCR test script
├── data/
│   └── yapo_listings.sql.gz     # Pre-scraped snapshot (659 listings)
├── chrome_profile/              # Chileautos browser state (gitignored)
├── requirements.txt
├── .env.example
├── .gitignore
├── README.md                    # Setup + quick start + API contract
├── TECHNICAL_AUDIT.md           # Code quality audit findings
└── DESIGN_DOC.md                # This file
```
