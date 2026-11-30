import html
import json
import logging
import os
import re
from urllib.parse import quote
import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

BASE_URL = "https://lofficielshop.tn/fr/1002-black-friday"
STATE_FILE = "seen_products.json"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

# Optional configuration via environment variables
MIN_DISCOUNT_PCT = int(os.environ.get("MIN_DISCOUNT_PCT", "0"))
MEGA_DEAL_PCT = int(os.environ.get("MEGA_DEAL_PCT", "50"))
IGNORE_OUT_OF_STOCK = os.environ.get("IGNORE_OUT_OF_STOCK", "false").lower() == "true"
TEST_ALERT = os.environ.get("TEST_ALERT", "false").lower() == "true"
TEST_QUERY = os.environ.get("TEST_QUERY", "").strip().lower()
WATCHLIST_KEYWORDS = [
    kw.strip().lower()
    for kw in os.environ.get("WATCHLIST_KEYWORDS", "").split(",")
    if kw.strip()
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8",
}


def create_session():
    """Create a requests Session with automatic retries for transient errors."""
    session = requests.Session()
    session.headers.update(HEADERS)
    retry = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def parse_price(price_str):
    """Parse a formatted price string like '1 199,000 TND' into a float, or None."""
    if not price_str:
        return None
    cleaned = re.sub(r"[^\d,.]", "", price_str).replace(",", ".")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def compute_discount_pct(price_str, regular_price_str):
    """Compute integer discount percentage from current and regular price strings."""
    cur = parse_price(price_str)
    reg = parse_price(regular_price_str)
    if cur is not None and reg is not None and reg > cur > 0:
        return round((reg - cur) / reg * 100)
    return None


def is_in_stock(stock_str):
    """Return True if the scraped stock label indicates the item is available."""
    if not stock_str:
        return False
    normalized = stock_str.strip().lower()
    return "en stock" in normalized


def load_seen_products():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logging.error(f"Error reading {STATE_FILE}: {e}")
    return {}


def save_seen_products(products):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(products, f, ensure_ascii=False, indent=2)


def build_alert_text(product, alert_type="new", old_price=None, discount_pct=None):
    """Format an HTML Telegram message for new products, price drops, or restocks."""
    title = html.escape(product["title"])
    price = html.escape(product["price"])
    url = html.escape(product["url"], quote=True)

    if alert_type == "price_drop":
        header = "📉 <b>Baisse de Prix Détectée !</b>"
    elif alert_type == "restock":
        header = "📦 <b>Retour en Stock Détecté !</b>"
    else:
        header = "🔥 <b>Nouveau Produit Black Friday Détecté !</b>"

    badges = []
    if discount_pct is not None and discount_pct >= MEGA_DEAL_PCT:
        badges.append(f"💎 <b>MEGA DEAL (-{discount_pct}%)</b>")
    if WATCHLIST_KEYWORDS and any(kw in product["title"].lower() for kw in WATCHLIST_KEYWORDS):
        badges.append("⭐ <b>WATCHLIST MATCH</b>")

    badge_line = f"{' | '.join(badges)}\n" if badges else ""

    text = (
        f"{header}\n"
        f"{badge_line}\n"
        f"🏷️ <b>Produit:</b> {title}\n\n"
        f"💰 <b>Prix Promo:</b> {price}\n"
    )
    if alert_type == "price_drop" and old_price:
        text += f"⏮️ <b>Prix Précédent:</b> <s>{html.escape(old_price)}</s>\n"
    if product.get("regular_price"):
        text += f"❌ <b>Ancien Prix:</b> <s>{html.escape(product['regular_price'])}</s>\n"

    if discount_pct is not None:
        remise_str = f"-{discount_pct}%"
        if product.get("discount"):
            remise_str += f" ({html.escape(product['discount'])})"
        text += f"📉 <b>Remise:</b> {remise_str}\n"
    elif product.get("discount"):
        text += f"📉 <b>Remise:</b> {html.escape(product['discount'])}\n"

    if product.get("stock"):
        text += f"\n📦 <b>Disponibilité:</b> {html.escape(product['stock'])}\n"

    primini_url = html.escape(f"https://primini.tn/?query={quote(product['title'])}", quote=True)
    text += (
        f"\n🔗 <a href='{url}'>👉 Voir sur l'Officiel Shop</a>\n\n"
        f"🔍 <a href='{primini_url}'>Comparer sur Primini</a>"
    )
    return text


def send_telegram_alert(session, product, alert_type="new", old_price=None, discount_pct=None):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        logging.warning("Telegram credentials not configured. Notification skipped.")
        return

    text = build_alert_text(product, alert_type=alert_type, old_price=old_price, discount_pct=discount_pct)
    image_url = product.get("image_url")

    if image_url:
        photo_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendPhoto"
        photo_payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "photo": image_url,
            "caption": text,
            "parse_mode": "HTML",
        }
        try:
            res = session.post(photo_url, json=photo_payload, timeout=15)
            res.raise_for_status()
            logging.info(f"Telegram photo alert ({alert_type}) sent for: {product['title']} (ID: {product['id']})")
            return
        except Exception as e:
            logging.warning(f"sendPhoto failed for ID {product['id']} ({e}); falling back to sendMessage.")

    msg_url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    msg_payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    try:
        res = session.post(msg_url, json=msg_payload, timeout=15)
        res.raise_for_status()
        logging.info(f"Telegram text alert ({alert_type}) sent for: {product['title']} (ID: {product['id']})")
    except Exception as e:
        logging.error(f"Failed to send Telegram message: {e}")


def scrape_all_black_friday_products(session):
    """
    Scrapes the Black Friday category sorted by newest additions (date_add.desc),
    automatically following pagination across all available pages.
    """
    all_products = {}
    page = 1
    max_pages = 10  # Safety limit

    while page <= max_pages:
        url = f"{BASE_URL}?order=product.date_add.desc&page={page}"
        logging.info(f"Scanning page {page}: {url}")

        try:
            response = session.get(url, timeout=20)
            response.raise_for_status()
        except Exception as e:
            logging.error(f"Failed to fetch page {page}: {e}")
            break

        soup = BeautifulSoup(response.text, "html.parser")
        articles = soup.select("article.product-miniature, [data-id-product]")

        if not articles:
            logging.info(f"No products found on page {page}. Stopping pagination.")
            break

        page_count = 0
        for item in articles:
            prod_id = item.get("data-id-product")

            title_elem = item.select_one("a.product_name, .product-title a, h3 a")
            price_elem = item.select_one(".price, .price-sale")
            reg_price_elem = item.select_one(".regular-price")
            discount_elem = item.select_one(".discount-amount, .product-flag .discount")
            stock_elem = item.select_one(".availability span")
            img_elem = item.select_one(".product-thumbnail img")

            if not title_elem:
                continue

            url_prod = title_elem.get("href", "").strip()
            title = title_elem.get("title") or title_elem.get_text(strip=True)
            price = price_elem.get_text(strip=True).replace("\xa0", " ") if price_elem else "N/A"
            regular_price = reg_price_elem.get_text(strip=True).replace("\xa0", " ") if reg_price_elem else None
            discount = discount_elem.get_text(strip=True).replace("\xa0", " ") if discount_elem else None
            stock = stock_elem.get_text(strip=True) if stock_elem else None
            image_url = img_elem.get("data-full-size-image-url") or img_elem.get("data-src") if img_elem else None

            key = str(prod_id) if prod_id else url_prod

            if key and url_prod and key not in all_products:
                all_products[key] = {
                    "id": key,
                    "title": title,
                    "price": price,
                    "regular_price": regular_price,
                    "discount": discount,
                    "stock": stock,
                    "url": url_prod,
                    "image_url": image_url,
                }
                page_count += 1

        logging.info(f"Found {page_count} products on page {page}.")

        next_link = soup.select_one('a[rel="next"]:not(.disabled), .pagination a.next:not(.disabled)')
        next_href = next_link.get("href", "").strip() if next_link else ""
        if not next_link or not next_href or next_href.startswith("#") or next_href.startswith("javascript:"):
            logging.info("Reached last page.")
            break

        page += 1

    return all_products


def should_alert(info, discount_pct):
    """Apply optional discount threshold and stock filters."""
    if IGNORE_OUT_OF_STOCK and not is_in_stock(info.get("stock")):
        return False
    if MIN_DISCOUNT_PCT > 0 and (discount_pct is None or discount_pct < MIN_DISCOUNT_PCT):
        return False
    return True


def main():
    seen = load_seen_products()
    session = create_session()
    current = scrape_all_black_friday_products(session)
    logging.info(f"Total products found across all pages: {len(current)}.")

    if not current:
        logging.error("Scraped 0 products. Possible site block or layout change.")
        raise SystemExit(1)

    if TEST_ALERT:
        sample = None
        if TEST_QUERY:
            sample = next(
                (
                    (info, compute_discount_pct(info.get("price"), info.get("regular_price")))
                    for info in current.values()
                    if TEST_QUERY in info.get("title", "").lower()
                ),
                None,
            )
        if not sample:
            sample = next(
                (
                    (info, compute_discount_pct(info.get("price"), info.get("regular_price")))
                    for info in current.values()
                    if info.get("image_url")
                    and (compute_discount_pct(info.get("price"), info.get("regular_price")) or 0) >= MEGA_DEAL_PCT
                ),
                None,
            )
        if not sample:
            first_info = next(iter(current.values()))
            sample = (first_info, compute_discount_pct(first_info.get("price"), first_info.get("regular_price")))
        info, discount_pct = sample
        logging.info(f"TEST_ALERT enabled: sending sample Telegram alert for {info['title']} (ID: {info['id']})")
        send_telegram_alert(session, info, alert_type="new", discount_pct=discount_pct)
        return

    if not seen:
        logging.info("Initializing database with existing products (first run).")
        save_seen_products(current)
        return

    state_changed = False
    alerts_sent = 0

    for prod_id, info in current.items():
        discount_pct = compute_discount_pct(info.get("price"), info.get("regular_price"))

        if prod_id not in seen:
            if should_alert(info, discount_pct):
                logging.info(f"🚨 BRAND NEW PRODUCT DETECTED: {info['title']} (ID: {prod_id})")
                send_telegram_alert(session, info, alert_type="new", discount_pct=discount_pct)
                alerts_sent += 1
            seen[prod_id] = info
            state_changed = True
            continue

        prev = seen[prod_id]
        old_price_str = prev.get("price")
        new_price_str = info.get("price")
        old_price = parse_price(old_price_str)
        new_price = parse_price(new_price_str)

        was_in_stock = is_in_stock(prev.get("stock"))
        now_in_stock = is_in_stock(info.get("stock"))

        if old_price is not None and new_price is not None and new_price < old_price:
            if should_alert(info, discount_pct):
                logging.info(f"📉 PRICE DROP: {info['title']} ({old_price_str} -> {new_price_str})")
                send_telegram_alert(
                    session,
                    info,
                    alert_type="price_drop",
                    old_price=old_price_str,
                    discount_pct=discount_pct,
                )
                alerts_sent += 1
            seen[prod_id] = info
            state_changed = True
        elif not was_in_stock and now_in_stock:
            if should_alert(info, discount_pct):
                logging.info(f"📦 RESTOCK: {info['title']} (ID: {prod_id})")
                send_telegram_alert(session, info, alert_type="restock", discount_pct=discount_pct)
                alerts_sent += 1
            seen[prod_id] = info
            state_changed = True
        elif info != prev:
            # Keep stored price/stock up to date silently (e.g., price increase or out-of-stock)
            seen[prod_id] = info
            state_changed = True

    if state_changed:
        save_seen_products(seen)
        logging.info(f"Database updated ({alerts_sent} alerts sent). Total seen products: {len(seen)}.")
    else:
        logging.info("Scan completed: No changes detected. Zero spam sent.")


if __name__ == "__main__":
    main()
