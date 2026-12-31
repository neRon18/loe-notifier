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
    text = raw_html.replace("</p>", "\n").replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n")
    text = re.sub(r"<.*?>", "", text)
    # Прибираємо зайві порожні рядки
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def send_telegram_message(chat_id: str, text: str, image_url: str = None):
    """Надсилає повідомлення (та картинку, якщо є) в Telegram."""
    if image_url:
        photo_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
        # Telegram обмежує підпис до фото 1024 символами
        if len(text) <= 1024:
            r = requests.post(photo_url, data={"chat_id": chat_id, "photo": image_url, "caption": text})
            if r.ok:
                return
        else:
            requests.post(photo_url, data={"chat_id": chat_id, "photo": image_url})

    # Якщо тексту багато або немає фото — шлемо текстовим повідомленням
    msg_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    # Розбиваємо, якщо текст довший за ліміт Telegram (4096 символів)
    for i in range(0, len(text), 4000):
        chunk = text[i:i + 4000]
        requests.post(msg_url, data={"chat_id": chat_id, "text": chunk})


def main():
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json",
    }
    response = requests.get(API_URL, headers=headers, timeout=20)
    response.raise_for_status()
    data = response.json()

    # Витягуємо потрібні блоки (зазвичай у hydra:member -> menuItems)
    members = data.get("hydra:member", [])
    if not members:
        print("Не знайдено даних у відповіді API.")
        return

    items = members[0].get("menuItems", [])
    if not items:
        print("Не знайдено menuItems.")
        return

    # Збираємо актуальний текст і перше знайдене зображення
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
        if not image_url and item.get("imageUrl"):
            img = item["imageUrl"]
            image_url = img if img.startswith("http") else f"https://api.loe.lviv.ua{img}"

    full_text = "\n\n".join(parts)
    if not full_text:
        print("Текст графіка порожній.")
        return

    # Рахуємо хеш, щоб точно виявити будь-яку зміну в тексті або картинці
    signature = hashlib.md5(f"{full_text}|{image_url}".encode("utf-8")).hexdigest()

    last_signature = ""
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            last_signature = json.load(f).get("signature", "")

    if signature == last_signature:
        print("Змін немає. Графік такий самий, як і минулого разу.")
        return

    # Є оновлення — надсилаємо всім отримувачам!
    final_message = f"🔄 ОНОВЛЕННЯ ГРАФІКА ВІДКЛЮЧЕНЬ\n\n{full_text}\n\n🔗 Джерело: https://poweron.loe.lviv.ua/"
    for cid in CHAT_IDS:
        send_telegram_message(cid, final_message, image_url)
        print(f"Надіслано користувачу {cid}")

    # Зберігаємо новий стан
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"signature": signature}, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()