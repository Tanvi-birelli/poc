# Busko POC 2 — Technical Audit

## Architecture

```
Yapo.cl (requests + BS4)          Chileautos.cl (Selenium + UC)
         ↓                                  ↓
         └──────────┬───────────────────────┘
                    ↓
            normalizer.py
     (enum mapping, validation, feature extraction)
                    ↓
            storage.py
     (PostgreSQL + pgvector, UPSERT on source+source_id)
                    ↓
       ┌────────────┼────────────┐
       ↓            ↓            ↓
 translator.py  embedder.py  search_api.py
 (ES → EN)     (768-dim)    (FastAPI cosine search)
 (optional)    (separate)    (consumed by POC 3)
```

---

## Scraper Comparison

| | Yapo | Chileautos |
|---|---|---|
| Tech | requests + BeautifulSoup | SeleniumBase (undetected-chromedriver) |
| Rendering | SSR — no JS | JS-heavy — full browser |
| Bot protection | Low — UA rotation | DataDome — cookie persistence + re-challenge |
| Primary data source | JSON-LD schema.org/Car | `gallery_meta` JS object |
| Fallback data | DOM label/value panel | Key details + #details tab |
| Phone extraction | REST API (`/cnad/GetContactPhone`) | Base64 PNG → easyocr OCR |
| Listings/page | 30 | 12 |
| Rate limiting | 1.5–3.5s | 4–9s list, 1.5–3.5s detail |
| Error returns | `None` | `dict` with `"error"` key |
| Total listings | ~36k | Unknown |

---

## Phone Number Extraction

### Chileautos — Base64 Image OCR

The phone is rendered as a PNG embedded as base64 in the page HTML.

**Location:** `<h3 class="title-sm"><img src="data:image/png;base64,...">` (not `.phone-number img` as initially assumed — had to debug via saved HTML).

**OCR Pipeline:**
1. Extract base64 from `img[src*="base64"]` via JS (tries 5 selector candidates)
2. Decode → PIL Image → grayscale
3. Upscale 4× (LANCZOS) — small images confuse OCR
4. Invert if dark background (mean pixel < 128) — OCR needs black-on-white
5. Autocontrast + 10px white border
6. easyocr with `allowlist='0123456789+'`
7. Validate ≥8 digits

**What failed:**
- pytesseract — needs `tesseract` system binary, `brew install` failed (macOS 13 CLT too old)
- No preprocessing — OCR returned garbage on small dark-background images
- Wrong selector — `.phone-number img` didn't match actual DOM

**What worked:** easyocr (pure pip, no system binary) + proper preprocessing

### Yapo — Hidden REST API

The phone is behind a "Llamar" button that triggers JS → reCAPTCHA → AJAX.

**Discovery:** Browser Network tab revealed the actual API call.

**API:**
```
GET /cnad/GetContactPhone?z={Z_TOKEN}&adid={SELLER_ID}&phoneaction=see-phonebusiness1
→ {"content":"+56998725835"}
```

**Key finding:** The `z` token is STATIC — same value works for all sellers, all sessions, no reCAPTCHA needed. Plain `requests.get()` works.

**What failed:**
- `GET /cnad/GetContactPhone?adid=X` without `z` → 404
- Just `masterfp` from page as `z` → 404 (actual `z` is two tokens concatenated)
- Regex phone extraction from profile HTML → matched tracking IDs and ad IDs, not phones

**Backfill strategy:**
1. Phase 1: Visit listing detail pages → extract `seller_profile_id` from `.contact_name` href
2. Phase 2: Deduplicate sellers → one API call per unique seller → update ALL their listings
3. Result: ~5k API calls instead of ~36k page visits

---

## Database Design

**Table:** `car_listings` with 30+ columns

**Key decisions:**
- `UNIQUE (source, source_id)` — UPSERT deduplicates across re-scrapes
- `first_seen_at` frozen on INSERT, `last_seen_at` bumped every upsert
- `embedding` separate from scraping — model/template swappable without re-ingest
- `embedding_text` built at embed time (not scrape time) via `build_embedding_text()`
- `features JSONB` — catch-all for non-canonical seller fields

**Embedding contract (shared with POC 3):**
- Model: `paraphrase-multilingual-mpnet-base-v2`
- Dimensions: 768, cosine normalized
- Text format: `"{body_type} {make} {model} {year}. {fuel} {transmission} {drive}. {odometer} kilometros. precio {price} pesos. {region}. {description}"`

---

## DRY Violations

| # | Issue | Files |
|---|-------|-------|
| 1 | Enum maps (FUEL_MAP etc.) duplicated | chileautos_scraper.py + normalizer.py |
| 2 | DB_CONFIG copy-pasted | storage.py + both backfill scripts |
| 3 | `_safe_int()` defined 3 times | chileautos_scraper + normalizer + yapo_scraper |
| 4 | `_slug()` / `_slugify_feature_key()` duplicated | both scrapers |
| 5 | HEADERS dict copy-pasted | both backfill scripts |

**Fix:** Extract shared utilities into `scrapers/utils.py` and `pipeline/config.py`.

---

## Bugs

| # | Bug | Severity | Fix |
|---|-----|----------|-----|
| 1 | `print("DB CONFIG:", DB_CONFIG)` leaks credentials to stdout | **Critical** | Remove the print |
| 2 | Year validation hardcoded to 2026 | **High** | Use `datetime.now().year + 1` |
| 3 | No index on `seller_profile_id` | **High** | Add index in migrations |
| 4 | Double normalization for Chileautos | **Medium** | Remove `_normalize()` from scraper, let pipeline normalizer handle it |
| 5 | `autocommit=True` + manual `commit()` | **Medium** | Pick one — autocommit or explicit transactions |
| 6 | `mileage` vs `odometer` naming collision | **Medium** | Rename normalizer's fallback key, add validation |
| 7 | `seller_phone_b64` stores full data URI prefix | **Low** | Strip prefix before storing |
| 8 | IVFFlat index on empty table | **Low** | Create after first embed batch |
| 9 | `condition` never set for Yapo | **Low** | Explicitly set `condition='used'` in yapo scraper |
| 10 | Translation chunks can split mid-word | **Low** | Add sentence-boundary fallback |
| 11 | `is_active` never set to False | **Design** | Need staleness threshold + periodic re-scrape |

---

## Missing from requirements.txt

```
seleniumbase>=4.0.0      # chileautos_scraper.py
deep-translator>=1.11.0  # translator.py
numpy>=1.24.0            # phone OCR (transitive via easyocr but should be explicit)
```

---

## Git Status

**Not committed (should be):**
- `scrapers/chileautos_scraper.py`
- `backfill_phones.py`
- `backfill_yapo_phones.py`
- `debug_first_detail.py`
- `test_phone_ocr.py`

**Should be gitignored (generated):**
- `debug_first_detail.html`
- `debug_phone_image.png`
- `ocr_step_*.png`
- `chileautos_output.json`

---

## Production Readiness Gaps

| # | Gap | Effort |
|---|-----|--------|
| 1 | Missing deps in requirements.txt | 5 min |
| 2 | Chileautos scraper not in git | 5 min |
| 3 | Z_TOKEN hardcoded — should be .env | 2 min |
| 4 | DB credential print statement | 1 min |
| 5 | No pytest suite | Medium |
| 6 | No CI/CD | Medium |
| 7 | No DB migration numbering | Medium |
| 8 | No delisting detection | Medium |
| 9 | Translation rate (1 req/sec) needs batch approach | Medium |
| 10 | Search API has no auth or rate limiting | Medium |
| 11 | No health check endpoint | Small |
| 12 | No logging to file | Small |
| 13 | Chrome profile hardcoded path | Small |
| 14 | Embedding model not swappable without code change | Small |
| 15 | Error handling inconsistent between scrapers | Small |

---

## Quick Wins (< 30 min total)

1. Remove `print("DB CONFIG:")` from storage.py
2. Add missing deps to requirements.txt
3. Commit chileautos scraper + backfill scripts to git
4. Move Z_TOKEN to .env
5. Add `seller_profile_id` index to migrations
6. Fix year validation to `datetime.now().year + 1`
7. Add generated files to .gitignore
