import time
import json
from seleniumbase import Driver


URL = "https://www.chileautos.cl/vehiculos/detalles/jac-t8-2024-2-0-luxury-4x2-mt/GI-AD-871660/"


# =========================
# TITLE PARSER
# =========================
def parse_title_fields(title):
    parts = title.split()

    year = None
    make = None
    model = None

    if parts and parts[0].isdigit():
        year = parts[0]
        make = parts[1] if len(parts) > 1 else None
        model = parts[2] if len(parts) > 2 else None
    else:
        make = parts[0] if len(parts) > 0 else None
        model = parts[1] if len(parts) > 1 else None

        for p in parts:
            if p.isdigit() and len(p) == 4:
                year = p
                break

    return make, model, year


# =========================
# FEATURES (price, region, comuna)
# =========================
def parse_features(driver):
    data = {}

    rows = driver.find_elements("css selector", ".features-item")

    for row in rows:
        try:
            key = row.find_element("css selector", ".features-item-name").text.lower()
            value = row.find_element("css selector", ".features-item-value").text.strip()

            if "precio" in key:
                data["price"] = value

            elif "región" in key or "region" in key:
                data["region"] = value

            elif "comuna" in key:
                data["comuna"] = value

        except:
            continue

    return data


# =========================
# KEY DETAILS
# =========================
def parse_key_details(driver, data):
    items = driver.find_elements("css selector", ".key-details-item")

    for item in items:
        try:
            label = item.find_element("css selector", ".key-details-item-caption").text.lower()
            value = item.find_element("css selector", ".key-details-item-title").text.strip()

            if "kilometraje" in label:
                data["mileage"] = value

            elif "combustible" in label:
                data["fuel"] = value

            elif "transmisión" in label or "transmision" in label:
                data["transmission"] = value

        except:
            continue

    return data


# =========================
# SPECIFICATIONS (FIXED)
# =========================
def parse_specifications(driver):
    specs = {}

    try:
        rows = driver.find_elements("css selector", "#specifications .features-item")

        for row in rows:
            try:
                key_el = row.find_element("css selector", ".features-item-name span")
                val_el = row.find_element("css selector", ".features-item-value")

                key = key_el.get_attribute("innerText").strip().lower()
                value = val_el.get_attribute("innerText").strip()

                if not key or not value:
                    continue

                key = key.replace(" ", "_")

                specs[key] = value

            except:
                continue

    except:
        pass

    return specs


# =========================
# COMMENTS
# =========================
def parse_comments(driver):
    try:
        return driver.find_element("css selector", ".comments p").text.strip()
    except:
        return None


# =========================
# NORMALIZATION (🔥 NEW)
# =========================
def normalize_data(data):
    specs = data.get("specs", {})

    # fallback from specs
    if not data.get("fuel"):
        data["fuel"] = specs.get("fueltype")

    if not data.get("transmission"):
        data["transmission"] = specs.get("genericgeartype")

    # promote useful specs
    data["body_type"] = specs.get("bodystyle")
    data["doors"] = specs.get("puertas")

    # numeric normalization
    if data.get("price"):
        data["price_clp"] = int(
            data["price"]
            .replace("$", "")
            .replace("CLP", "")
            .replace(".", "")
            .replace(",", "")
        )

    if data.get("mileage"):
        data["mileage_km"] = int(
            data["mileage"]
            .lower()
            .replace("km", "")
            .replace(".", "")
            .replace(",", "")
        )

    # clean comuna formatting
    if data.get("comuna"):
        data["comuna"] = data["comuna"].title()

    return data


# =========================
# MAIN
# =========================
def main():
    driver = Driver(
        uc=True,
        headless=False,
        user_data_dir="chrome_profile"
    )

    print("\n⚠️ Solve CAPTCHA once if shown...\n")

    driver.get("https://www.chileautos.cl")
    time.sleep(8)

    print("✅ Session ready")

    print(f"\n🔎 Opening: {URL}")
    driver.get(URL)
    time.sleep(5)

    data = {
        "url": URL,
        "title": None,
        "price": None,
        "make": None,
        "model": None,
        "year": None,
        "mileage": None,
        "fuel": None,
        "transmission": None,
        "region": None,
        "comuna": None,
        "description": None,
        "specs": {}
    }

    # title
    try:
        data["title"] = driver.find_element("css selector", "h1").text.strip()
    except:
        pass

    # features
    data.update(parse_features(driver))

    # key details
    data = parse_key_details(driver, data)

    # specs
    data["specs"] = parse_specifications(driver)

    # comments
    data["description"] = parse_comments(driver)

    # parse title
    if data["title"]:
        make, model, year = parse_title_fields(data["title"])
        data["make"] = make
        data["model"] = model
        data["year"] = year

    # 🔥 normalize
    data = normalize_data(data)

    print("\n✅ FINAL RESULT:\n")
    print(json.dumps(data, indent=2, ensure_ascii=False))

    with open("single_listing.json", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

    print("\n💾 Saved to single_listing.json")

    driver.quit()


if __name__ == "__main__":
    main()