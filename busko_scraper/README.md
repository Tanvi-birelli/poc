# BUSKO — POC 2: Chilean Car Universe

> **Teammates / POC 3:** to skip the long scrape, restore the snapshot in
> [`data/yapo_listings.sql.gz`](data/yapo_listings.sql.gz) — see the
> **Quick start with the shared snapshot** section right after Setup.

Scrapes real car listings from Yapo.cl (and eventually Chileautos.cl),
normalizes the data, stores it in PostgreSQL + pgvector, and generates
vector embeddings for semantic search. Exposes a FastAPI search endpoint
for POC 3 to query.

## Project Structure

```
busko_scraper/
├── scrapers/
│   ├── base_scraper.py       # Shared: rate limiting, retry, UA rotation
│   └── yapo_scraper.py       # Yapo list + detail page scrapers
├── pipeline/
│   ├── normalizer.py         # Raw → canonical schema + embedding text
│   ├── storage.py            # PostgreSQL upsert + pgvector storage
│   ├── embedder.py           # Batch embedding generation
│   ├── pipeline.py           # Main orchestrator
│   └── search_api.py         # FastAPI search endpoint for POC 3
├── config/
│   └── .env.example
└── requirements.txt
```

## Quick start with the shared snapshot

If you don't want to wait the ~30h for a fresh full scrape, use the snapshot
of **659 already-scraped Yapo listings** (649 with full descriptions, no
translations or embeddings yet) committed to this repo at
[`data/yapo_listings.sql.gz`](data/yapo_listings.sql.gz).

### 1. Spin up Postgres with pgvector

```bash
docker run -d \
  --name busko-postgres \
  -e POSTGRES_DB=busko_poc \
  -e POSTGRES_USER=$USER \
  -e POSTGRES_PASSWORD=postgres \
  -p 5433:5432 \
  pgvector/pgvector:pg16
```

> The snapshot was taken with `POSTGRES_USER=$USER` (the laptop user). If you
> use a different DB user, edit the `\restrict` line at the top of the dump
> or recreate the role: `CREATE ROLE myuser WITH SUPERUSER LOGIN;`

### 2. Configure env

```bash
cd busko_scraper
cp config/.env.example config/.env
# Edit DB_USER, DB_PASSWORD, DB_PORT to match your container
```

### 3. Install Python deps + create the schema

```bash
python -m venv ../venv && source ../venv/bin/activate
pip install -r requirements.txt

# This creates the car_listings table + pgvector extension
python -c "from pipeline.storage import Storage; Storage()"
```

### 4. Load the snapshot

```bash
gunzip -c data/yapo_listings.sql.gz | \
  docker exec -i busko-postgres psql -U $DB_USER -d busko_poc
```

### 5. Verify it loaded correctly

```bash
docker exec busko-postgres psql -U $DB_USER -d busko_poc -c "
  SELECT
    COUNT(*)                                       AS total_rows,
    COUNT(description)                             AS with_description,
    COUNT(seller_name)                             AS with_seller,
    COUNT(features)                                AS with_features,
    COUNT(*) FILTER (WHERE body_type IS NOT NULL)  AS classified_body_type,
    MIN(first_seen_at)                             AS oldest_first_seen,
    MAX(last_seen_at)                              AS newest_last_seen
  FROM car_listings;
"
```

Expected output:
```
 total_rows | with_description | with_seller | with_features | classified_body_type
------------+------------------+-------------+---------------+----------------------
        659 |              649 |         649 |           171 |                  503
```

Sanity-check a real row:
```bash
docker exec busko-postgres psql -U $DB_USER -d busko_poc -c "
  SELECT make, model, year, price, body_type, fuel_type, region, city,
         LEFT(description, 80) AS desc_preview, features
    FROM car_listings
   WHERE listing_url = 'https://www.yapo.cl/autos-usados/bmw-420i-coupe-aut-2020/32166689';
"
```
Should show: BMW 420i, year 2020, body_type=coupe, fuel_type=gasoline,
region=Región Metropolitana, plus a `features` JSONB with `tamano_del_motor`,
`asientos`, `techo`, etc.

### 6. (Optional) translate + embed

```bash
# Add English title_en / description_en columns (uses deep-translator, ~1 req/sec)
python -m pipeline.translator                    # all rows, takes ~30 min for 659
python -m pipeline.translator --limit 20         # quick test on 20 rows first

# Generate 768-dim vectors with paraphrase-multilingual-mpnet-base-v2
# (downloads ~420 MB on first run; embeds 659 rows in <1 min on CPU)
python -m pipeline.embedder
```

Verify embeddings:
```bash
docker exec busko-postgres psql -U $DB_USER -d busko_poc -c "
  SELECT COUNT(*) total, COUNT(embedding) embedded FROM car_listings;
"
# Expect: embedded == total
```

### 7. Start the search API for POC 3

```bash
uvicorn pipeline.search_api:app --host 0.0.0.0 --port 8001 --reload
```

Then in another terminal, sanity-check the contract POC 3 will use:
```bash
curl http://localhost:8001/health
# {"status":"ok","total_listings":659}
```

Quick end-to-end search test (uses the embedder helper to generate a query
vector for "camioneta diesel 4x4 para el campo"):
```bash
python -c "
from pipeline.embedder import EmbeddingGenerator
import requests, json
gen = EmbeddingGenerator()
qv = gen.embed_single('camioneta diesel 4x4 para el campo')
r = requests.post('http://localhost:8001/api/v1/cars/search', json={
    'query_vector': qv,
    'top_k': 5,
    'filters': {'fuel_type': 'diesel', 'body_type': 'pickup'}
})
for hit in r.json()['results']:
    print(f\"{hit['similarity_score']:.3f}  {hit['make']} {hit['model']} {hit['year']}  CLP {hit['price']:,}\")
"
```

If you see 5 ranked diesel pickups, the whole pipeline is working.

## Run

```bash
# Scrape
python -m pipeline.pipeline --source yapo --pages 50 --skip-details

# Embed
python -m pipeline.embedder --batch-size 64

# Serve API
uvicorn pipeline.search_api:app --host 0.0.0.0 --port 8001 --reload
```

## POC 2 ↔ POC 3 Contract

| Item | Value |
|------|-------|
| Embedding model | `paraphrase-multilingual-mpnet-base-v2` |
| Dimensions | 768 |
| Endpoint | `POST /api/v1/cars/search` |
| Similarity | Cosine via pgvector `<=>` |
| Text format | See `normalizer.build_embedding_text()` |

POC 3 must use the same model and text format when embedding the buyer's
confirmed need JSON.
