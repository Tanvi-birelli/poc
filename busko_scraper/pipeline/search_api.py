"""
Unified Search API V3.0 - With Priority Field Filtering
------------------------------------------------------
summary → embedding → vector search (get top 50) → priority filters → top 5 results
"""

import os
import psycopg2
import psycopg2.extras
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Optional, Dict, Any
from sentence_transformers import SentenceTransformer
from dotenv import load_dotenv

load_dotenv()

# Load model once
model = SentenceTransformer("paraphrase-multilingual-mpnet-base-v2")

DB_CONFIG = {
    "host":     os.getenv("DB_HOST", "localhost"),
    "port":     int(os.getenv("DB_PORT", "5432")),
    "dbname":   os.getenv("DB_NAME", "busko_poc"),
    "user":     os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", "postgres"),
}

app = FastAPI(title="BUSKO Unified Search API", version="3.0.0")


# ---------------- REQUEST ---------------- #

class SearchRequest(BaseModel):
    summary: str  # Spanish summary for embedding
    car_json: Dict[str, Any]  # Full extracted car state with priority_fields
    top_k: int = 5
    vector_recall: int = 50  # How many to fetch before priority filtering


# ---------------- RESPONSE ---------------- #

class ListingResult(BaseModel):
    listing_id: int
    make: Optional[str] = None
    model: Optional[str] = None
    year: Optional[int] = None
    price: Optional[int] = None
    odometer: Optional[int] = None
    mileage: Optional[float] = None
    fuel_type: Optional[str] = None
    transmission: Optional[str] = None
    drive_type: Optional[str] = None
    body_type: Optional[str] = None
    region: Optional[str] = None
    city: Optional[str] = None
    description: Optional[str] = None
    listing_url: str
    source: str
    seller_name: Optional[str] = None
    seller_type: Optional[str] = None
    similarity_score: float
    priority_match_score: Optional[float] = None  # How many priority fields matched


class SearchResponse(BaseModel):
    results: list[ListingResult]
    total_after_hard_filters: int   # cars surviving SQL WHERE (brand, budget, etc.)
    total_after_soft_filters: int   # cars surviving Python post-filter (use_case, passengers, features)
    total_returned: int             # final top_k results returned
    query_info: dict


# ---------------- PRIORITY FILTER ENGINE (STRICT MODE) ---------------- #

def apply_priority_filters(car: dict, car_json: Dict[str, Any]) -> tuple[bool, float]:
    """
    Apply priority field filters to a single car listing.
    STRICT MODE: ALL priority fields must match for inclusion.
    Returns: (should_include, match_score)
    """
    priority_fields = car_json.get('priority_fields', [])
    
    # If no priority fields, include all cars
    if not priority_fields:
        return True, 1.0
    


    match_score = 0
    total_priority_fields = len(priority_fields)
    
    for field in priority_fields:
        field_matched = False
        
        if field == 'brand':
            user_brands = car_json.get('brand', [])
            car_make = car.get('make')
            if user_brands and car_make:
                if car_make.lower() in [b.lower() for b in user_brands]:
                    field_matched = True
                    
        elif field == 'budget':
            user_budget = car_json.get('budget')
            car_price = car.get('price')
            if user_budget and car_price:
                if car_price <= user_budget:
                    field_matched = True
                    
        elif field == 'fuel_type':
            user_fuels = car_json.get('fuel_type', [])
            car_fuel = car.get('fuel_type')
            if user_fuels and car_fuel:
                if car_fuel.lower() in [f.lower() for f in user_fuels]:
                    field_matched = True
                    
        elif field == 'transmission':
            user_trans = car_json.get('transmission', [])
            car_trans = car.get('transmission')
            if user_trans and car_trans:
                if car_trans.lower() in [t.lower() for t in user_trans]:
                    field_matched = True
                    
        elif field == 'body_type':
            user_bodies = car_json.get('body_type', [])
            car_body = car.get('body_type')
            if user_bodies and car_body:
                if car_body.lower() in [b.lower() for b in user_bodies]:
                    field_matched = True
                    
        elif field == 'model':
            user_models = car_json.get('model', [])
            car_model = car.get('model')
            print(f"   🔍 Model check: user_models={user_models}, car_model='{car_model}'")
            if user_models and car_model:
                car_model_str = str(car_model).strip().lower()
                for user_model in user_models:
                    user_model_str = str(user_model).strip().lower()
                    if user_model_str == car_model_str or user_model_str in car_model_str or car_model_str in user_model_str:
                        field_matched = True
                        print(f"      ✅ Model matched: '{user_model_str}' in '{car_model_str}'")
                        break
            elif not user_models:
                field_matched = True
                print("⚠️ No user_models, defaulting to True")
                    
        elif field == 'year':
            user_years = car_json.get('year', [])
            car_year = car.get('year')
            if user_years and car_year:
                for y in user_years:
                    if y - 2 <= car_year <= y + 2:
                        field_matched = True
                        break
                        
        elif field == 'color':
            user_colors = car_json.get('color', [])
            car_color = car.get('color')
            if user_colors and car_color:
                if car_color.lower() in [c.lower() for c in user_colors]:
                    field_matched = True
            else:
                field_matched = True
                
        elif field == 'use_case':
            field_matched = True
            
        elif field == 'passengers':
            field_matched = True
        
        if field_matched:
            match_score += 1
        else:
            return False, 0.0
    
    if total_priority_fields > 0:
        final_score = match_score / total_priority_fields
    else:
        final_score = 1.0
    
    return True, final_score
# ---------------- MAIN ENDPOINT ---------------- #

@app.post("/api/v1/cars/search", response_model=SearchResponse)
def search_cars(request: SearchRequest):

    if request.top_k < 1 or request.top_k > 50:
        raise HTTPException(status_code=400, detail="top_k must be between 1 and 50")

    try:
        # 1. Generate embedding from Spanish summary
        query_vec = model.encode(
            request.summary,
            normalize_embeddings=True
        ).tolist()

        priority_fields = request.car_json.get('priority_fields', [])

        # 2. Two paths depending on whether priority fields are present:
        #
        #    a) No priority fields → similarity search across full table,
        #       capped by vector_recall for performance. No hard filtering.
        #
        #    b) Priority fields present → SQL WHERE pre-filters guarantee only
        #       valid cars are returned, so no LIMIT is applied. All matching
        #       cars are ranked by similarity and top_k are returned.
        sql_conditions, sql_params = _build_sql_filters(request.car_json)

        if not priority_fields:
            # No priority fields — similarity search across full table, capped by vector_recall
            sql_candidates = _run_vector_search(
                query_vec, limit=request.vector_recall
            )
            for c in sql_candidates:
                c['priority_match_score'] = 1.0
            sql_candidates.sort(key=lambda x: x.get('similarity_score', 0), reverse=True)
            soft_filtered = sql_candidates
            final_results = sql_candidates[:request.top_k]
        else:
            # Priority fields present — SQL pre-filters hard constraints, no LIMIT
            sql_candidates = _run_vector_search(
                query_vec,
                extra_conditions=sql_conditions, extra_params=sql_params,
                limit=None
            )

            # Python post-filter handles fields with no DB column (use_case, passengers, features)
            soft_filtered = []
            for candidate in sql_candidates:
                should_include, priority_score = apply_priority_filters(candidate, request.car_json)
                if should_include:
                    candidate['priority_match_score'] = priority_score
                    soft_filtered.append(candidate)

            soft_filtered.sort(
                key=lambda x: (x.get('priority_match_score', 0), x.get('similarity_score', 0)),
                reverse=True
            )
            final_results = soft_filtered[:request.top_k]

        # 3. Convert to response format
        results = [ListingResult(**dict(row)) for row in final_results]

        return SearchResponse(
            results=results,
            total_after_hard_filters=len(sql_candidates),
            total_after_soft_filters=len(soft_filtered),
            total_returned=len(final_results),
            query_info={
                "summary": request.summary,
                "priority_fields": priority_fields,
                "vector_recall": request.vector_recall if not priority_fields else "all_matched",
                "embedding_model": "paraphrase-multilingual-mpnet-base-v2",
                "filter_mode": "priority_sql" if priority_fields else "similarity_only"
            }
        )

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ---------------- SQL FILTER BUILDER ---------------- #

def _build_sql_filters(car_json: Dict[str, Any]) -> tuple[list[str], list]:
    """
    Build SQL WHERE conditions from priority_fields in car_json.

    Only fields listed in priority_fields are pushed into the SQL query so the
    vector search is pre-filtered to guaranteed matches before ranking.

    Fields with no direct DB column (use_case, passengers, features) are left
    for the Python post-filter in apply_priority_filters.

    Returns: (conditions, params) ready to inject into the vector search query.
    """
    priority_fields = car_json.get("priority_fields", [])
    conditions = []
    params = []

    for field in priority_fields:
        if field == "brand":
            brands = [b.lower() for b in car_json.get("brand", []) if b]
            if brands:
                conditions.append("LOWER(make) = ANY(%s)")
                params.append(brands)

        elif field == "budget":
            budget = car_json.get("budget")
            if budget:
                conditions.append("price <= %s")
                params.append(budget)

        elif field == "fuel_type":
            fuels = [f.lower() for f in car_json.get("fuel_type", []) if f]
            if fuels:
                conditions.append("LOWER(fuel_type) = ANY(%s)")
                params.append(fuels)

        elif field == "transmission":
            trans = [t.lower() for t in car_json.get("transmission", []) if t]
            if trans:
                conditions.append("LOWER(transmission) = ANY(%s)")
                params.append(trans)

        elif field == "body_type":
            bodies = [b.lower() for b in car_json.get("body_type", []) if b]
            if bodies:
                conditions.append("LOWER(body_type) = ANY(%s)")
                params.append(bodies)

        elif field == "model":
            models = [m.lower() for m in car_json.get("model", []) if m]
            if models:
                conditions.append("LOWER(model) = ANY(%s)")
                params.append(models)

        elif field == "year":
            years = [y for y in car_json.get("year", []) if y]
            if years:
                # Mirror the ±2 tolerance used in the Python post-filter
                min_year = min(years) - 2
                max_year = max(years) + 2
                conditions.append("year BETWEEN %s AND %s")
                params.extend([min_year, max_year])

        elif field == "color":
            colors = [c.lower() for c in car_json.get("color", []) if c]
            if colors:
                conditions.append("LOWER(color) = ANY(%s)")
                params.append(colors)

        elif field == "drive_type":
            drives = [d.lower() for d in car_json.get("drive_type", []) if d]
            if drives:
                conditions.append("LOWER(drive_type) = ANY(%s)")
                params.append(drives)

        # use_case, passengers, features have no direct DB column —
        # they stay handled by apply_priority_filters in Python.

    return conditions, params


# ---------------- VECTOR SEARCH ---------------- #

def _run_vector_search(query_vector, extra_conditions=None, extra_params=None, limit=None):
    """Get top N candidates from vector similarity search, pre-filtered by priority fields.

    limit=None  → no LIMIT clause (used when SQL pre-filters already constrain the result set)
    limit=N     → LIMIT N (used for full-table similarity search with no priority filters)
    """
    vector_str = "[" + ",".join(str(v) for v in query_vector) + "]"

    where_clause = "is_active = TRUE AND embedding IS NOT NULL"
    if extra_conditions:
        where_clause += " AND " + " AND ".join(extra_conditions)

    limit_clause = f"LIMIT {int(limit)}" if limit is not None else ""

    sql = f"""
        SELECT
            id AS listing_id,
            make, model, year, price, odometer, mileage,
            fuel_type, transmission, drive_type, body_type,
            region, city, description, listing_url, source,
            seller_name, seller_type,
            color,
            1 - (embedding <=> %s::vector) AS similarity_score
        FROM car_listings
        WHERE {where_clause}
        ORDER BY embedding <=> %s::vector
        {limit_clause};
    """

    # params layout: [vector for SELECT] + [priority filter values] + [vector for ORDER BY]
    all_params = [vector_str] + (extra_params or []) + [vector_str]

    conn = psycopg2.connect(**DB_CONFIG)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, all_params)
            rows = cur.fetchall()
    finally:
        conn.close()

    return [dict(row) for row in rows]


# ---------------- HEALTH ---------------- #

@app.get("/health")
def health():
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM car_listings WHERE is_active = TRUE")
            count = cur.fetchone()[0]
        conn.close()
        return {"status": "ok", "total_listings": count}
    except Exception as e:
        raise HTTPException(status_code=503, detail=str(e))


# ---------------- TEST ENDPOINT ---------------- #

@app.post("/api/v1/cars/test-priority")
def test_priority_filter(request: SearchRequest):
    """
    Test endpoint to see how priority filtering works without DB
    """
    priority_fields = request.car_json.get('priority_fields', [])
    
    return {
        "summary": request.summary,
        "priority_fields": priority_fields,
        "car_json_keys": list(request.car_json.keys()),
        "filters_to_apply": priority_fields
    }