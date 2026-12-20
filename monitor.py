# -*- coding: utf-8 -*-
"""
Ustoz AI Shop Monitor (oynasiz variant) - GitHub Actions uchun.
ustoz.ai/shop dagi yangi tovarlarni tekshiradi; nomida "Apple Watch" bo'lsa Eskiz orqali SMS yuboradi.
Faqat standart kutubxona. Holat state.json faylida saqlanadi.
"""
import gzip
import http.client
import json
import os
import re
import ssl
import sys
import time
import urllib.parse
import urllib.request
import zlib
from html import unescape
from urllib.parse import urlsplit

HOST = "ustoz.ai"
SHOP_PATH = "/shop"
STATE_FILE = "state.json"
APOS = re.compile("[\u2018\u2019\u02bb\u02bc`'\u00b4]")


def load_state(path):
    """(holat, buzilganmi) qaytaradi"""
    if not os.path.exists(path):
        return {}, False
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("dict emas")
        return data, False
    except (json.JSONDecodeError, ValueError) as e:
        print("state.json buzilgan, qaytadan boshlanadi:", e)
        return {}, True


def save_state(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)   # atomik: yarim yozilgan fayl qolmaydi


def norm(s):
    """kichik harf, barcha apostrof turlari olib tashlanadi, bo'shliqlar yagonalashtiriladi"""
    return re.sub(r"\s+", " ", APOS.sub("", s.lower())).strip()


DEFAULT_KEYWORDS = "apple watch, Yandex Stantsiya mini, 17 pro max, umra, uzum bank, ustoz coin"
KEYWORDS = [norm(k) for k in os.environ.get("KEYWORDS", DEFAULT_KEYWORDS).split(",") if k.strip()]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "uz,ru,en;q=0.8",
    "Accept-Encoding": "gzip, deflate",
}

COMMENT = re.compile(r"<!--.*?-->", re.S)
SCRIPT = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)
TAG = re.compile(r"<[^>]+>")
A_RE = re.compile(r'<a\b[^>]*?href="[^"]*?/shop/([0-9a-f]{8}-[0-9a-f-]{27})[^"]*"[^>]*>(.*?)</a>', re.S | re.I)
PRICE_RE = re.compile(r"(\d+(?:[ \u00a0\u202f]\d{3})*)\s*coin\b", re.I)
STOCK_RE = re.compile(
    r"(?:Mavjud|Qoldi|Omborda|В\s+наличии)\s*:?\s*(\d(?:[\d \u00a0\u202f]*\d)?)\s*(?:dona|ta|sht|шт|штук|pcs)?\b",
    re.I)


def text_of(html):
    h = COMMENT.sub("", html)
    h = SCRIPT.sub(" ", h)
    h = TAG.sub(" ", h)
    return unescape(re.sub(r"\s+", " ", h)).strip()


def half(s):
    w = s.split()
    n = len(w)
    if n and n % 2 == 0 and w[: n // 2] == w[n // 2:]:
        return " ".join(w[: n // 2])
    return s


def get(path):
    last = None
    for attempt in range(3):
        try:
            for _ in range(4):
                c = http.client.HTTPSConnection(HOST, timeout=25, context=ssl.create_default_context())
                c.request("GET", path, headers=HEADERS)
                r = c.getresponse()
                data = r.read()
                c.close()
                if r.status in (301, 302, 303, 307, 308):
                    loc = urlsplit(r.getheader("Location") or "")
                    if loc.netloc and re.sub(r"^www\.", "", loc.netloc.lower()) != HOST:
                        raise RuntimeError("Begona domenga yo'naltirildi")
                    path = (loc.path or "/") + (("?" + loc.query) if loc.query else "")
                    continue
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}")
                enc = (r.getheader("Content-Encoding") or "").lower()
                if enc == "gzip":
                    data = gzip.decompress(data)
                elif enc == "deflate":
                    data = zlib.decompress(data)
                return data.decode("utf-8", "replace")
            raise RuntimeError("Juda ko'p yo'naltirish")
        except Exception as e:
            last = e
            time.sleep(2 * (attempt + 1))
    raise last


def parse_list(html):
    items, seen = {}, set()
    for m in A_RE.finditer(html):
        pid = m.group(1)
        if pid in seen:
            continue
        seen.add(pid)
        txt = text_of(m.group(2))
        pm = PRICE_RE.search(txt)
        name = half(txt[: pm.start()].strip()) if pm else half(txt)
        items[pid] = name
    return items


def detail(pid, fallback):
    """(nom, miqdor) qaytaradi. Sahifa o'qilmasa (fallback, None, False)."""
    try:
        html = COMMENT.sub("", get(f"{SHOP_PATH}/{pid}"))
        m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S | re.I)
        name = (text_of(m.group(1)) if m else "") or fallback
        sm = STOCK_RE.search(text_of(html))
        stock = int(re.sub(r"\D", "", sm.group(1))) if sm else 0   # topilmasa = tugagan deb olinadi
        return name, stock, True
    except Exception as e:
        print("Sahifa o'qilmadi:", pid, e)
        return fallback, None, False


# ------------------------------------------------------------------ Eskiz SMS
ESKIZ = "https://notify.eskiz.uz/api"


def eskiz_post(path, fields, token=None):
    req = urllib.request.Request(ESKIZ + path, data=urllib.parse.urlencode(fields).encode())
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.load(r)


def send_sms(text):
    token = eskiz_post("/auth/login", {
        "email": os.environ["ESKIZ_EMAIL"],
        "password": os.environ["ESKIZ_PASSWORD"],
    })["data"]["token"]
    res = eskiz_post("/message/sms/send", {
        "mobile_phone": os.environ["MY_PHONE"],
        "message": text,
        "from": os.environ.get("SMS_FROM", "4546"),
    }, token)
    print("SMS javobi:", res)
    return True


# ------------------------------------------------------------------ asosiy
def matches(name):
    n = norm(name)
    return any(k in n for k in KEYWORDS)


def main():
    items = parse_list(get(SHOP_PATH))
    if not items:
        print("Mahsulotlar topilmadi - to'xtatildi")
        return 1

    old, corrupt = load_state(STATE_FILE)
    # fayl yo'q yoki buzilgan bo'lsa - birinchi ishga tushirish (SMS spam bo'lmasligi uchun)
    first_run = corrupt or not os.path.exists(STATE_FILE)
    if not first_run:
        old = {k: (v if isinstance(v, dict) else {"name": v, "stock": None}) for k, v in old.items()}
        if len(items) < len(old) * 0.6:
            print("Ro'yxat to'liq yuklanmadi - to'xtatildi")
            return 1

    print(f"Jami: {len(items)}, birinchi ishga tushirish: {first_run}")
    state = {}
    alerts = []   # (pid, sabab, nom, miqdor)

    for pid, lname in items.items():
        prev = old.get(pid)
        is_new = prev is None and not first_run
        # faqat kuzatiladigan (yoki yangi) tovarlarning sahifasi ochiladi
        if matches(lname) or is_new:
            name, stock, ok = detail(pid, lname)
            if not ok:                       # o'qilmadi - eski holat saqlanadi
                if prev:
                    state[pid] = prev
                continue
        else:
            state[pid] = {"name": lname, "stock": prev["stock"] if prev else None}
            continue

        state[pid] = {"name": name, "stock": stock}
        if first_run or not matches(name):
            continue
        old_stock = (prev or {}).get("stock") or 0
        if is_new:
            alerts.append((pid, "yangi", name, stock))
        elif stock > old_stock:
            alerts.append((pid, "miqdor oshdi", name, stock))
        print(f"  {name}: {old_stock} -> {stock}")

    if alerts:
        names = ", ".join(f"{n} ({s} dona)" for _, _, n, s in alerts)
        template = os.environ.get("SMS_TEXT", "Bu Eskiz dan test")
        text = template.format(name=names)
        try:
            send_sms(text)
        except Exception as e:
            print("SMS yuborilmadi:", e)
            for pid, *_ in alerts:           # keyingi safar qayta uriniladi
                if pid in old:
                    state[pid] = old[pid]
                else:
                    state.pop(pid, None)

    save_state(STATE_FILE, state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
