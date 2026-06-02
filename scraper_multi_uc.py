import time
import json
import re
import random

import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

from bs4 import BeautifulSoup


# =========================
# DRIVER (STEALTH)
# =========================
def setup_driver():
    options = uc.ChromeOptions()
    options.add_argument("--start-maximized")

    # persist session (VERY IMPORTANT)
    options.add_argument("--user-data-dir=./chrome_profile")

    driver = uc.Chrome(options=options)
    return driver


# =========================
# HUMAN BEHAVIOR
# =========================
def human_delay(a=3, b=7):
    time.sleep(random.uniform(a, b))


def human_scroll(driver):
    driver.execute_script("window.scrollTo(0, document.body.scrollHeight/3);")
    time.sleep(random.uniform(1, 2))

    driver.execute_script("window.scrollTo(0, document.body.scrollHeight/2);")
    time.sleep(random.uniform(1, 2))

    driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
    time.sleep(random.uniform(2, 3))


# =========================
# HELPERS
# =========================
def clean_text(text):
    return re.sub(r"\s+", " ", text.strip())


def normalize_key(text):
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    text = text.replace("-", "_").replace(" ", "_")
    text = re.sub(r"_+", "_", text)
    return text


def extract_number(text):
    if not text:
        return None
    nums = re.sub(r"[^\d]", "", text)
    return int(nums) if nums else None


# =========================
# BLOCK DETECTION
# =========================
def is_blocked(driver):
    return "blocked" in driver.page_source.lower()


# =========================
# PARSERS
# =========================
def parse_basic_info(soup):
    data = {}

    try:
        title = soup.select_one("h1").get_text()
        data["title"] = clean_text(title)

        parts = data["title"].split()
        if len(parts) >= 3:
            data["make"] = parts[0]
            data["model"] = parts[1]
            data["year"] = parts[2]

    except:
        pass

    try:
        price = soup.select_one(".features-item-value-precio").get_text()
        data["price"] = clean_text(price)
        data["price_clp"] = extract_number(price)
    except:
        pass

    return data


def parse_key_details(soup):
    data = {}

    for item in soup.select(".key-details-item"):
        try:
            value = clean_text(item.select_one(".key-details-item-title").get_text())
            label = clean_text(item.select_one(".key-details-item-caption").get_text())

            key = normalize_key(label)
            data[key] = value

            if "kilometraje" in key:
                data["mileage_km"] = extract_number(value)

            if "transmision" in key:
                data["transmission"] = value

            if "combustible" in key:
                data["fuel"] = value

        except:
            continue

    return data


def parse_location(soup):
    data = {}

    for row in soup.select(".features-item"):
        try:
            key = clean_text(row.select_one(".features-item-name").get_text())
            val = clean_text(row.select_one(".features-item-value").get_text())

            k = normalize_key(key)

            if "region" in k:
                data["region"] = val

            if "comuna" in k:
                data["comuna"] = val

        except:
            continue

    return data


def parse_description(soup):
    try:
        return clean_text(soup.select_one(".comments p").get_text())
    except:
        return None


def parse_specifications(html):
    soup = BeautifulSoup(html, "html.parser")
    result = {}

    sections = soup.select(".features-group")

    for section in sections:
        section_title = clean_text(section.get_text())
        section_key = normalize_key(section_title)

        target_id = section.get("data-target", "").replace("#", "")
        content = soup.find(id=target_id)

        if not content:
            continue

        section_data = {}

        for item in content.select(".features-item"):
            try:
                name = clean_text(item.select_one(".features-item-name").get_text())
                value = clean_text(item.select_one(".features-item-value").get_text())

                if "-" in name:
                    name = name.split("-", 1)[1]

                key = normalize_key(name)
                section_data[key] = value

            except:
                continue

        if section_data:
            result[section_key] = section_data

    return result


# =========================
# SCRAPE SINGLE
# =========================
def scrape_listing(driver, url):
    print(f"\n🔎 Opening: {url}")

    driver.get(url)

    # wait page load
    WebDriverWait(driver, 15).until(
        EC.presence_of_element_located((By.TAG_NAME, "body"))
    )

    # detect block
    if is_blocked(driver):
        print("🚫 BLOCKED! Waiting to recover...")
        time.sleep(20)
        return None

    human_scroll(driver)

    html = driver.page_source
    soup = BeautifulSoup(html, "html.parser")

    data = {"url": url}

    data.update(parse_basic_info(soup))
    data.update(parse_key_details(soup))
    data.update(parse_location(soup))

    data["description"] = parse_description(soup)
    data["specs"] = parse_specifications(html)

    return data


# =========================
# MULTI RUNNER
# =========================
def run():
    driver = setup_driver()

    print("⚠️ Solve CAPTCHA once if shown...\n")
    time.sleep(15)

    urls = [
        "https://www.chileautos.cl/vehiculos/detalles/jac-t8-2024-2-0-luxury-4x2-mt/GI-AD-871660/",
        "https://www.chileautos.cl/vehiculos/detalles/2018-toyota-rav4-2-0-cvt-auto-lujo/CL-AD-20092079/"
    ]

    results = []

    for url in urls:
        try:
            human_delay(5, 10)

            data = scrape_listing(driver, url)

            if data:
                results.append(data)
                print("✅ Scraped:", data.get("title"))

        except Exception as e:
            print("❌ Error:", e)

    driver.quit()

    with open("multi_listings.json", "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)

    print("\n💾 Saved to multi_listings.json")


# =========================
if __name__ == "__main__":
    run()