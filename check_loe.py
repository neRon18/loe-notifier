import hashlib
import json
import os
import re
import time
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_IDS = [cid.strip() for cid in os.environ["TELEGRAM_CHAT_IDS"].split(",") if cid.strip()]

API_URL = "https://api.loe.lviv.ua/api/menus?page=1&type=photo-grafic"
STATE_FILE = "state.json"

# Скільки верхніх/свіжих елементів брати, щоб не тягнути багаторічний архів
MAX_TOP_ITEMS = 4
MAX_TEXT_CHARS = 3500
MAX_IMAGES = 4

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
    "Referer": "https://poweron.loe.lviv.ua/",
}


def build_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=4,
        backoff_factor=1.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def clean_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    text = (
        raw_html.replace("</p>", "\n")
        .replace("</div>", "\n")
        .replace("</li>", "\n")
        .replace("</tr>", "\n")
        .replace("</td>", " | ")
        .replace("<br>", "\n")
        .replace("<br/>", "\n")
        .replace("<br />", "\n")
    )
    text = re.sub(r"<.*?>", "", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"')
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_image_url(img: str) -> str | None:
    if not img:
        return None
    img = img.strip()
    return img if img.startswith("http") else f"https://api.loe.lviv.ua{img}"


def is_obviously_old_archive(name: str, text: str) -> bool:
    """Відсікає старі архівні блоки з минулих років (наприклад, 2024 або початок 2026)."""
    combined = f"{name} {text[:200]}".lower()
    # Якщо у назві явно згадано 2024 або 2025 рік — це архів
    if re.search(r"\b202[45]\b", combined):
        return True
    # Якщо є дата формату DD.MM.2026 до вересня 2026 (за потреби підлаштуйте під поточний період)
    m = re.search(r"\b(\d{2})\.(\d{2})\.2026\b", combined)
    if m:
        month = int(m.group(2))
        if month < 10:
            return True
    return False


def extract_from_items(
    items: list,
    collected_texts: list,
    collected_images: list,
    summary: list,
    depth: int = 0,
):
    for item in items or []:
        if not isinstance(item, dict):
            continue

        item_id = item.get("id")
        name = (item.get("name") or "").strip()
        raw_html = item.get("rawHtml") or ""
        raw_mobile = item.get("rawMobileHtml") or ""
        desc = item.get("description") or ""
        img = normalize_image_url(item.get("imageUrl") or "")

        cleaned = clean_html(raw_html or raw_mobile or desc)
        old_flag = is_obviously_old_archive(name, cleaned)

        summary.append(
            f"d={depth} id={item_id} name={name!r} len={len(cleaned)} img={bool(img)} old={old_flag}"
        )

        if not old_flag:
            if cleaned:
                header = f"⚡ {name}\n" if name else ""
                collected_texts.append(f"{header}{cleaned}")
            if img and img not in collected_images and len(collected_images) < MAX_IMAGES:
                collected_images.append(img)

        children = item.get("children") or []
        if children and depth < 2:
            extract_from_items(children, collected_texts, collected_images, summary, depth + 1)


def download_image(session: requests.Session, url: str) -> bytes | None:
    try:
        r = session.get(url, headers=BROWSER_HEADERS, timeout=25)
        r.raise_for_status()
        content_type = (r.headers.get("Content-Type") or "").lower()
        if "text/html" in content_type or len(r.content) < 500:
            print(f"Пропущено не-зображення або надто малий файл: {url} ({content_type})")
            return None
        return r.content
    except Exception as exc:
        print(f"Не вдалося завантажити картинку {url}: {exc}")
        return None


def tg_post(session: requests.Session, method: str, data: dict = None, files: dict = None) -> bool:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    for attempt in range(1, 4):
        try:
            r = session.post(url, data=data, files=files, timeout=30)
            if r.ok:
                time.sleep(0.4)
                return True
            print(f"Telegram {method} помилка {r.status_code}: {r.text[:300]}")
            return False
        except Exception as exc:
            print(f"Telegram {method} спроба {attempt} обірвалась: {exc}")
            time.sleep(2 * attempt)
    return False


def send_to_recipient(session: requests.Session, chat_id: str, text: str, image_blobs: list):
    if text:
        chunks = [text[i : i + MAX_TEXT_CHARS] for i in range(0, len(text), MAX_TEXT_CHARS)]
        # Обмежуємо спам, якщо текст все одно величезний
        if len(chunks) > 3:
            chunks = chunks[:3] + ["⚠️ Частину тексту скорочено. Перевірте: https://poweron.loe.lviv.ua/"]
        for chunk in chunks:
            tg_post(session, "sendMessage", data={"chat_id": chat_id, "text": chunk})

    for idx, (url, blob) in enumerate(image_blobs):
        caption = "🔄 Графік відключень" if (idx == 0 and not text) else None
        if blob:
            ok = tg_post(
                session,
                "sendPhoto",
                data={"chat_id": chat_id, **({"caption": caption} if caption else {})},
                files={"photo": ("schedule.png", blob, "image/png")},
            )
            if ok:
                continue
        # Fallback: надіслати посилання текстом, якщо файл не завантажився
        tg_post(session, "sendMessage", data={"chat_id": chat_id, "text": f"🖼 Графік: {url}"})


def main():
    session = build_session()
    resp = session.get(API_URL, headers=BROWSER_HEADERS, timeout=25)
    resp.raise_for_status()
    data = resp.json()

    members = data.get("hydra:member", [])
    if not members:
        print("Не знайдено hydra:member у відповіді API.")
        return

    collected_texts = []
    collected_images = []
    summary = []

    for member in members:
        top_items = (member.get("menuItems") or [])[:MAX_TOP_ITEMS]
        extract_from_items(top_items, collected_texts, collected_images, summary, depth=0)

    print("Зведення:", " | ".join(summary))

    full_text = "\n\n".join(collected_texts).strip()
    if not full_text and not collected_images:
        print("Актуальних графіків немає (або все відфільтровано як архів).")
        return

    signature = hashlib.md5(
        json.dumps({"text": full_text, "images": collected_images}, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()

    last_signature = ""
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            last_signature = json.load(f).get("signature", "")

    if signature == last_signature:
        print("Змін немає.")
        return

    image_blobs = [(url, download_image(session, url)) for url in collected_images]

    header = "🔄 ОНОВЛЕННЯ ГРАФІКА ВІДКЛЮЧЕНЬ\n\n"
    footer = "\n\n🔗 https://poweron.loe.lviv.ua/"
    final_text = f"{header}{full_text}{footer}" if full_text else ""

    for cid in CHAT_IDS:
        send_to_recipient(session, cid, final_text, image_blobs)
        print(f"Оброблено отримувача {cid}")

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"signature": signature}, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
