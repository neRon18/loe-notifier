import hashlib
import json
import os
import re
import requests

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_IDS = [cid.strip() for cid in os.environ["TELEGRAM_CHAT_IDS"].split(",") if cid.strip()]

API_URL = "https://api.loe.lviv.ua/api/menus?page=1&type=photo-grafic"
STATE_FILE = "state.json"


def clean_html(raw_html: str) -> str:
    """Прибирає HTML-теги, залишаючи акуратний текст для Telegram."""
    if not raw_html:
        return ""
    text = (
        raw_html.replace("</p>", "\n")
        .replace("</div>", "\n")
        .replace("</li>", "\n")
        .replace("<br>", "\n")
        .replace("<br/>", "\n")
        .replace("<br />", "\n")
    )
    text = re.sub(r"<.*?>", "", text)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_image_url(img: str) -> str | None:
    """Перетворює відносний шлях зображення на повний URL."""
    if not img:
        return None
    return img if img.startswith("http") else f"https://api.loe.lviv.ua{img}"


def extract_from_items(items: list, collected_texts: list, collected_images: list, summary: list):
    """Рекурсивно збирає тексти та зображення з menuItems і children."""
    for item in items or []:
        if not isinstance(item, dict):
            continue

        item_id = item.get("id")
        name = (item.get("name") or "").strip()
        raw_html = item.get("rawHtml") or ""
        raw_mobile = item.get("rawMobileHtml") or ""
        desc = item.get("description") or ""
        img = normalize_image_url(item.get("imageUrl") or "")

        text_source = raw_html or raw_mobile or desc
        cleaned = clean_html(text_source)

        summary.append(
            f"id={item_id} name={name!r} text_len={len(cleaned)} img={bool(img)}"
        )

        if cleaned:
            header = f"⚡ {name}\n" if name else ""
            collected_texts.append(f"{header}{cleaned}")

        if img and img not in collected_images:
            collected_images.append(img)

        children = item.get("children") or []
        if children:
            extract_from_items(children, collected_texts, collected_images, summary)


def send_telegram_message(chat_id: str, text: str, images: list):
    """Надсилає повідомлення та/або картинки в Telegram."""
    msg_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    photo_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"

    if text:
        for i in range(0, len(text), 4000):
            chunk = text[i : i + 4000]
            requests.post(msg_url, data={"chat_id": chat_id, "text": chunk}, timeout=20)

    for idx, img_url in enumerate(images):
        caption = "🔄 ОНОВЛЕННЯ ГРАФІКА ВІДКЛЮЧЕНЬ" if (idx == 0 and not text) else None
        payload = {"chat_id": chat_id, "photo": img_url}
        if caption:
            payload["caption"] = caption
        requests.post(photo_url, data=payload, timeout=20)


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
        print("Не знайдено даних у відповіді API.")
        return

    collected_texts = []
    collected_images = []
    summary = []

    for member in members:
        extract_from_items(member.get("menuItems", []), collected_texts, collected_images, summary)

    print("Зведення по елементах:", " | ".join(summary))

    full_text = "\n\n".join(collected_texts)
    if not full_text and not collected_images:
        print("Усі елементи порожні (графіки наразі не опубліковані в цьому меню API).")
        return

    payload_for_hash = json.dumps(
        {"text": full_text, "images": collected_images}, ensure_ascii=False, sort_keys=True
    )
    signature = hashlib.md5(payload_for_hash.encode("utf-8")).hexdigest()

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
        send_telegram_message(cid, final_message, collected_images)
        print(f"Надіслано користувачу {cid}")

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"signature": signature}, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
