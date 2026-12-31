import hashlib
import json
import os
import re
import requests

# Беремо налаштування із секретів GitHub
BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
# Список Chat ID через кому (наприклад: "12345678,87654321")
CHAT_IDS = [cid.strip() for cid in os.environ["TELEGRAM_CHAT_IDS"].split(",") if cid.strip()]

API_URL = "https://api.loe.lviv.ua/api/menus?page=1&type=photo-grafic"
STATE_FILE = "state.json"


def clean_html(raw_html: str) -> str:
    """Прибирає HTML-теги, залишаючи акуратний текст для Telegram."""
    if not raw_html:
        return ""
    text = (
        raw_html.replace("</p>", "\n")
        .replace("<br>", "\n")
        .replace("<br/>", "\n")
        .replace("<br />", "\n")
    )
    text = re.sub(r"<.*?>", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_image_url(img: str) -> str | None:
    """Перетворює відносний шлях зображення на повний URL."""
    if not img:
        return None
    return img if img.startswith("http") else f"https://api.loe.lviv.ua{img}"


def send_telegram_message(chat_id: str, text: str, image_url: str | None = None):
    """Надсилає повідомлення та/або картинку в Telegram."""
    if image_url:
        photo_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
        if text and len(text) <= 1024:
            r = requests.post(photo_url, data={"chat_id": chat_id, "photo": image_url, "caption": text})
            if r.ok:
                return
        else:
            caption = "🔄 ОНОВЛЕННЯ ГРАФІКА ВІДКЛЮЧЕНЬ\n🔗 https://poweron.loe.lviv.ua/"
            r = requests.post(photo_url, data={"chat_id": chat_id, "photo": image_url, "caption": caption})
            if r.ok and not text:
                return

    if not text:
        return

    msg_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    for i in range(0, len(text), 4000):
        chunk = text[i : i + 4000]
        requests.post(msg_url, data={"chat_id": chat_id, "text": chunk})


def main():
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json",
    }
    response = requests.get(API_URL, headers=headers, timeout=20)
    response.raise_for_status()
    data = response.json()

    members = data.get("hydra:member", [])
    if not members:
        print("Не знайдено даних у відповіді API. Ключі верхнього рівня:", list(data.keys()))
        return

    items = members[0].get("menuItems", [])
    if not items:
        print("Не знайдено menuItems. Ключі першого елемента hydra:member:", list(members[0].keys()))
        return

    parts = []
    image_url = None
    for item in items:
        name = item.get("name", "")
        raw_html = item.get("rawHtml", "")
        if raw_html:
            cleaned = clean_html(raw_html)
            if cleaned:
                header = f"⚡ {name}\n" if name else ""
                parts.append(f"{header}{cleaned}")
        if not image_url:
            image_url = normalize_image_url(
                item.get("imageUrl") or item.get("image") or item.get("photoUrl") or ""
            )

    full_text = "\n\n".join(parts)
    if not full_text and not image_url:
        print("Текст і зображення графіка порожні. Ключі першого елемента:", list(items[0].keys()))
        print("Приклад першого елемента:", json.dumps(items[0], ensure_ascii=False)[:1000])
        return

    signature = hashlib.md5(f"{full_text}|{image_url}".encode("utf-8")).hexdigest()

    last_signature = ""
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            last_signature = json.load(f).get("signature", "")

    if signature == last_signature:
        print("Змін немає. Графік такий самий, як і минулого разу.")
        return

    final_message = (
        f"🔄 ОНОВЛЕННЯ ГРАФІКА ВІДКЛЮЧЕНЬ\n\n{full_text}\n\n🔗 Джерело: https://poweron.loe.lviv.ua/"
        if full_text
        else ""
    )
    for cid in CHAT_IDS:
        send_telegram_message(cid, final_message, image_url)
        print(f"Надіслано користувачу {cid}")

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"signature": signature}, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
