import hashlib
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_IDS = [cid.strip() for cid in os.environ["TELEGRAM_CHAT_IDS"].split(",") if cid.strip()]

API_URL = "https://api.loe.lviv.ua/api/menus?page=1&type=photo-grafic"
STATE_FILE = "state.json"

MAX_TOP_ITEMS = 3
MAX_IMAGES = 2
MAX_MESSAGE_CHARS = 3500

KYIV_TZ = timezone(timedelta(hours=2))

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
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    deduped = []
    for line in lines:
        if not deduped or deduped[-1] != line:
            deduped.append(line)
    return "\n".join(deduped)


def normalize_image_url(img: str) -> str | None:
    if not img:
        return None
    img = img.strip()
    return img if img.startswith("http") else f"https://api.loe.lviv.ua{img}"


def extract_dates(text: str, default_year: int) -> list:
    found = []
    for d, m, y in re.findall(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b", text):
        try:
            found.append(datetime(int(y), int(m), int(d)).date())
        except ValueError:
            pass
    if not found:
        for d, m in re.findall(r"\b(\d{1,2})\.(\d{1,2})\b", text):
            try:
                found.append(datetime(default_year, int(m), int(d)).date())
            except ValueError:
                pass
    return found


def is_old_item(name: str, cleaned_text: str) -> bool:
    now_kyiv = datetime.now(KYIV_TZ).date()
    cutoff = now_kyiv - timedelta(days=1)

    combined = f"{name} {cleaned_text[:300]}".lower()
    if re.search(r"\b202[0-5]\b", combined):
        return True

    dates = extract_dates(f"{name} {cleaned_text[:200]}", now_kyiv.year)
    if dates:
        latest_date = max(dates)
        if latest_date < cutoff:
            return True

    return False


def extract_menu_containers(data) -> list:
    """Нормалізує відповідь API (dict Hydra або list) до списку меню-об'єктів."""
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        members = data.get("hydra:member")
        if isinstance(members, list):
            return [x for x in members if isinstance(x, dict)]
        if isinstance(data.get("menuItems"), list):
            return [data]
    return []


def extract_from_items(
    items: list,
    collected_texts: list,
    collected_images: list,
    summary: list,
    depth: int = 0,
):
    if not isinstance(items, list):
        return

    for item in items:
        if not isinstance(item, dict):
            continue

        item_id = item.get("id")
        name = (item.get("name") or "").strip()
        raw_html = item.get("rawHtml") or ""
        raw_mobile = item.get("rawMobileHtml") or ""
        desc = item.get("description") or ""
        img = normalize_image_url(item.get("imageUrl") or "")

        cleaned = clean_html(raw_html or raw_mobile or desc)
        old_flag = is_old_item(name, cleaned)

        summary.append(
            f"d={depth} id={item_id} name={name!r} len={len(cleaned)} img={bool(img)} old={old_flag}"
        )

        if not old_flag:
            if cleaned:
                header = f"⚡ {name}\n" if name else ""
                collected_texts.append(f"{header}{cleaned}")
            if img and img not in collected_images and len(collected_images) < MAX_IMAGES:
                collected_images.append(img)

        children = item.get("children")
        if isinstance(children, list) and children and depth < 1:
            extract_from_items(children, collected_texts, collected_images, summary, depth + 1)


def download_image(session: requests.Session, url: str) -> bytes | None:
    try:
        r = session.get(url, headers=BROWSER_HEADERS, timeout=25)
        r.raise_for_status()
        content_type = (r.headers.get("Content-Type") or "").lower()
        if "text/html" in content_type or len(r.content) < 500:
            print(f"Пропущено не-зображення: {url} ({content_type})")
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
        if len(text) > MAX_MESSAGE_CHARS:
            text = (
                text[:MAX_MESSAGE_CHARS].rsplit("\n", 1)[0]
                + "\n\n✂️ Повний текст не вмістився. Перевірте: https://poweron.loe.lviv.ua/"
            )
        tg_post(session, "sendMessage", data={"chat_id": chat_id, "text": text})

    for idx, (url, blob) in enumerate(image_blobs):
        caption = "🔄 Актуальний графік" if (idx == 0 and not text) else None
        if blob:
            ok = tg_post(
                session,
                "sendPhoto",
                data={"chat_id": chat_id, **({"caption": caption} if caption else {})},
                files={"photo": ("schedule.png", blob, "image/png")},
            )
            if ok:
                continue
        tg_post(session, "sendMessage", data={"chat_id": chat_id, "text": f"🖼 Графік: {url}"})


def main():
    session = build_session()
    resp = session.get(API_URL, headers=BROWSER_HEADERS, timeout=25)
    resp.raise_for_status()
    data = resp.json()

    containers = extract_menu_containers(data)
    if not containers:
        print(f"Неочікуваний формат відповіді API ({type(data).__name__}): {str(data)[:500]}")
        return

    collected_texts = []
    collected_images = []
    summary = []

    for container in containers:
        menu_items = container.get("menuItems")
        if isinstance(menu_items, list):
            extract_from_items(menu_items[:MAX_TOP_ITEMS], collected_texts, collected_images, summary, depth=0)
        else:
            extract_from_items([container], collected_texts, collected_images, summary, depth=0)

    print("Зведення:", " | ".join(summary))

    full_text = "\n\n".join(collected_texts).strip()
    if not full_text and not collected_images:
        print("Актуальних графіків на поточну дату немає.")
        return

    signature = hashlib.md5(
        json.dumps(
            {"text": full_text, "images": collected_images},
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()

    last_signature = ""
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            last_signature = json.load(f).get("signature", "")

    if signature == last_signature:
        print("Змін немає.")
        return

    image_blobs = [(url, download_image(session, url)) for url in collected_images]
    final_text = f"🔄 ОНОВЛЕННЯ ГРАФІКА ВІДКЛЮЧЕНЬ\n\n{full_text}\n\n🔗 https://poweron.loe.lviv.ua/"

    for cid in CHAT_IDS:
        send_to_recipient(session, cid, final_text, image_blobs)
        print(f"Оброблено отримувача {cid}")

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"signature": signature}, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
