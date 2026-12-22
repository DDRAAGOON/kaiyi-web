#!/usr/bin/env python3
"""يبعت إشعار لكل خبر جديد على الموقع، بنسخة عربي ونسخة إنجليزي.

- بيقرا الأخبار من نفس الـAPI اللي التطبيق بيقرا منه (WordPress REST).
- بيقارن بآخر أخبار اتبعتت (tool/push_state.json) فمايبعتش نفس الخبر مرتين.
- بيبعت رسالة FCM لكل لغة على موضوعها: all_ar / all_en.

المفتاح: مسار ملف حساب الخدمة في FCM_CREDENTIALS، أو محتواه في
FCM_SERVICE_ACCOUNT. المفتاح عمره ما بيتحفظ في الريبو.
"""
import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from html import unescape
import re

PROJECT_ID = "kaiyi-app"
API = "https://kaiyimotorsegypt.com/wp-json/wp/v2/posts"
PAGES_API = "https://kaiyimotorsegypt.com/wp-json/wp/v2/pages"
STATE_PATH = os.environ.get("PUSH_STATE", "tool/push_state.json")
SCOPE = "https://www.googleapis.com/auth/firebase.messaging"

LANGUAGES = {
    "ar": {
        "topic": "all_ar",
        "title": "كايي موتورز إيجيبت",
        "lang": "ar",
        "model_prefix": "موديل جديد: ",
        "price_text": "{name}: السعر بقى {price}",
    },
    "en": {
        "topic": "all_en",
        "title": "Kaiyi Motors Egypt",
        "lang": "en",
        "model_prefix": "New model: ",
        "price_text": "{name}: now {price}",
    },
}

MODEL_SLUGS = {
    "kaiyi-x3-pro", "kaiyi-x7", "kaiyi-x7-i-dm", "kaiyi-e5",
    "e-qute-04", "e04", "kaiyi-e04", "kaiyi-e-qute-04",
}

MODEL_CODE = re.compile(r"^[A-Z]{1,3}[\s-]*(?:QUTE[\s-]*)?\d{1,3}\b")


def clean(text):
    text = re.sub(r"<[^>]+>", "", text or "")
    text = unescape(text)
    text = text.split(" | ")[0]
    return re.sub(r"\s+", " ", text).strip()


def title_of(page):
    title = page.get("title")
    if isinstance(title, dict):
        return title.get("rendered", "")
    return title or ""


def is_model_page(slug, title):
    s = (slug or "").strip().lower()
    if s in MODEL_SLUGS or s.startswith("kaiyi-"):
        return True
    t = (title or "").strip().upper()
    return bool(MODEL_CODE.match(t) or MODEL_CODE.match(s.upper()))


def fetch_models(lang, per_page=100):
    query = urllib.parse.urlencode(
        {"lang": lang, "per_page": per_page, "_fields": "id,slug,title,link,modified"}
    )
    req = urllib.request.Request(
        f"{PAGES_API}?{query}",
        headers={"User-Agent": "kaiyi-push/1.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        pages = json.load(r)
    return [p for p in pages if is_model_page(p.get("slug", ""), title_of(p))]


PRICE_TRIM = re.compile(
    r'elementor-price-list-title"[^>]*>\s*([^<]+?)\s*</span>[\s\S]{0,600}?'
    r'elementor-price-list-price"[^>]*>\s*([^<]+?)\s*</span>',
    re.I,
)
PRICE_FALLBACK = re.compile(
    r'(\d{1,3}(?:,\d{3})+)\s*(جنيه مصري|ج\.م|EGP|LE)', re.I
)


def fetch_page_content(page_id, lang):
    query = urllib.parse.urlencode({"_fields": "id,content", "context": "view"})
    req = urllib.request.Request(
        f"{PAGES_API}/{page_id}?{query}",
        headers={"User-Agent": "kaiyi-push/1.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=40) as r:
        page = json.load(r)
    content = page.get("content") or {}
    return content.get("rendered", "") if isinstance(content, dict) else ""


def price_of(html):
    match = PRICE_TRIM.search(html)
    if match:
        price = clean(match.group(2))
        if price:
            return price
    text = unescape(re.sub(r"<[^>]+>", " ", html))
    fallback = PRICE_FALLBACK.search(text)
    return fallback.group(0).strip() if fallback else None


def fetch_posts(lang, per_page=10):
    query = urllib.parse.urlencode(
        {
            "lang": lang,
            "per_page": per_page,
            "orderby": "date",
            "order": "desc",
            "_fields": "id,date,title,excerpt,link",
        }
    )
    # الموقع بيرفض أي طلب من غير User-Agent (406).
    req = urllib.request.Request(
        f"{API}?{query}",
        headers={"User-Agent": "kaiyi-push/1.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def access_token(service_account):
    """JWT لمفتاح حساب الخدمة، من غير أي مكتبة خارجية (openssl بيكفي)."""
    now = int(time.time())
    header = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claim = b64url(
        json.dumps(
            {
                "iss": service_account["client_email"],
                "scope": SCOPE,
                "aud": "https://oauth2.googleapis.com/token",
                "iat": now,
                "exp": now + 3600,
            },
            separators=(",", ":"),
        ).encode()
    )
    signing_input = f"{header}.{claim}".encode()
    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as f:
        f.write(service_account["private_key"])
        key_path = f.name
    try:
        signature = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", key_path],
            input=signing_input,
            capture_output=True,
            check=True,
        ).stdout
    finally:
        os.unlink(key_path)
    assertion = f"{header}.{claim}.{b64url(signature)}"
    body = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        }
    ).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=body)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["access_token"]


def load_service_account():
    raw = os.environ.get("FCM_SERVICE_ACCOUNT")
    if raw:
        return json.loads(raw)
    path = os.environ.get("FCM_CREDENTIALS") or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if path and os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    raise SystemExit(
        "مفيش مفتاح حساب خدمة: حط JSON في FCM_SERVICE_ACCOUNT أو مساره في FCM_CREDENTIALS"
    )


def send(token, topic, title, body, link=None):
    message = {
        "message": {
            "topic": topic,
            "notification": {"title": title, "body": body},
            "android": {
                "priority": "high",
                "notification": {
                    "channel_id": "kaiyi_channel",
                    "sound": "default",
                    "default_sound": True,
                    "default_vibrate_timings": True,
                    "notification_priority": "PRIORITY_MAX",
                },
            },
            "data": {"type": "news", **({"link": link} if link else {})},
        }
    }
    req = urllib.request.Request(
        f"https://fcm.googleapis.com/v1/projects/{PROJECT_ID}/messages:send",
        data=json.dumps(message).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def load_state():
    if not os.path.exists(STATE_PATH):
        return None
    with open(STATE_PATH) as f:
        return json.load(f)


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH) or ".", exist_ok=True)
    with open(STATE_PATH, "w") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", choices=["ar", "en"], help="يبعت رسالة تجربة بلغة واحدة")
    args = parser.parse_args()

    token = access_token(load_service_account())

    if args.test:
        cfg = LANGUAGES[args.test]
        body = "موديلات 2027 وصلت المعرض. احجز تجربة قيادة من التطبيق." if args.test == "ar" \
            else "2027 models have arrived at the showroom. Book a test drive in the app."
        print("sent", send(token, cfg["topic"], cfg["title"], body))
        return

    state = load_state()
    if state is None:
        # أول تشغيل: بنسجّل الموجود من غير ما نبعت أرشيف قديم.
        state = {"sent": {"ar": [], "en": []}}
        for code, cfg in LANGUAGES.items():
            state["sent"][code] = [str(p["id"]) for p in fetch_posts(cfg["lang"])]
            models = fetch_models(cfg["lang"])
            state["sent"][f"models_{code}"] = [str(p["id"]) for p in models]
            state.setdefault("prices", {})[code] = {
                p.get("slug", ""): {
                    "modified": p.get("modified"),
                    "price": price_of(fetch_page_content(p["id"], cfg["lang"])),
                }
                for p in models
            }
        save_state(state)
        print("seeded", {k: len(v) for k, v in state["sent"].items()})
        return

    changed = False
    for code, cfg in LANGUAGES.items():
        sent_ids = state["sent"].setdefault(code, [])
        for post in fetch_posts(cfg["lang"]):
            pid = str(post["id"])
            if pid in sent_ids:
                continue
            headline = clean(post["title"]["rendered"])
            if not headline:
                continue
            result = send(token, cfg["topic"], cfg["title"], headline, post.get("link"))
            print("pushed", code, pid, headline, result.get("name"))
            sent_ids.insert(0, pid)
            changed = True
        del sent_ids[200:]

        model_ids = state["sent"].setdefault(f"models_{code}", [])
        for page in fetch_models(cfg["lang"]):
            pid = str(page["id"])
            if pid in model_ids:
                continue
            name = clean(title_of(page))
            if not name:
                continue
            body = cfg["model_prefix"] + name
            result = send(token, cfg["topic"], cfg["title"], body, page.get("link"))
            print("pushed model", code, pid, body, result.get("name"))
            model_ids.insert(0, pid)
            changed = True
        del model_ids[200:]

        prices = state.setdefault("prices", {}).setdefault(code, {})
        for page in fetch_models(cfg["lang"]):
            slug = page.get("slug", "")
            modified = page.get("modified")
            record = prices.get(slug)
            if record is not None and record.get("modified") == modified:
                continue
            price = price_of(fetch_page_content(page["id"], cfg["lang"]))
            if record is None:
                prices[slug] = {"modified": modified, "price": price}
                continue
            if price is None:
                prices[slug] = {"modified": modified, "price": None}
                continue
            if record.get("price") != price:
                name = clean(title_of(page))
                if name:
                    body = cfg["price_text"].format(name=name, price=price)
                    result = send(token, cfg["topic"], cfg["title"], body, page.get("link"))
                    print("pushed price", code, page["id"], body, result.get("name"))
                    changed = True
            prices[slug] = {"modified": modified, "price": price}

    if changed:
        save_state(state)
        print("state saved")
    else:
        print("nothing new")


if __name__ == "__main__":
    main()
