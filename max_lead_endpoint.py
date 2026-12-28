"""
Подключение приёма заявок с MAX Mini App (https://ufakvartira.github.io/igosti-miniapp/)
в уже работающий бот @id771001284350_bot (main.py на Bothost).

Зависимости: только стандартная библиотека Python + requests (уже есть в requirements.txt).
Новых ботов в MAX создавать НЕ нужно.

Как подключить в main.py:
1. Скопируйте этот файл рядом с main.py (в репозиторий Ufakvartira/max-contract-bot).
2. В main.py в самом начале main() (перед основным циклом polling) добавьте 2 строки:
       from max_lead_endpoint import start_lead_server
       start_lead_server()
3. Убедитесь, что в переменных окружения Bothost заданы:
       MAX_BOT_TOKEN       (уже есть)
       MAX_ADMIN_USER_ID   (уже есть, например 102548514)
       LEAD_PORT           (опционально, по умолчанию берётся PORT или 8080)
       ALLOWED_ORIGIN      (опционально, по умолчанию https://ufakvartira.github.io)
4. После деплоя возьмите HTTPS-адрес вашего сервиса на Bothost и впишите в index.html:
       const LEAD_ENDPOINT = 'https://<ваш-адрес-на-bothost>/lead';
"""

import html
import json
import os
import re
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List

import requests
import urllib3

_raw_origins = os.getenv(
    "ALLOWED_ORIGIN",
    "https://app.igosti.ru,https://ufakvartira.github.io,https://igosti.ru",
)
ALLOWED_ORIGINS = {o.strip().rstrip("/") for o in _raw_origins.split(",") if o.strip()}
MAX_BOT_TOKEN = os.getenv("MAX_BOT_TOKEN") or os.getenv("BOT_TOKEN", "")
MAX_ADMIN_USER_ID = os.getenv("MAX_ADMIN_USER_ID") or os.getenv("ADMIN_USER_ID", "102548514")
LEAD_PORT = int(os.getenv("LEAD_PORT") or os.getenv("PORT") or "8080")
MAX_API_BASE = os.getenv("MAX_API_BASE", "https://platform-api2.max.ru").rstrip("/")
VERIFY_SSL = os.getenv("VERIFY_SSL", "0").strip().lower() in {"1", "true", "yes"}
if not VERIFY_SSL:
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# Простая защита от спама: не более 5 заявок за 10 минут с одного IP
_RATE_LIMIT: Dict[str, List[float]] = defaultdict(list)
_RATE_LOCK = threading.Lock()


def _is_rate_limited(ip: str, limit: int = 5, window_sec: int = 600) -> bool:
    now = time.time()
    with _RATE_LOCK:
        hits = [t for t in _RATE_LIMIT[ip] if now - t < window_sec]
        if len(hits) >= limit:
            _RATE_LIMIT[ip] = hits
            return True
        hits.append(now)
        _RATE_LIMIT[ip] = hits
        return False


def _clean(val, max_len: int = 300) -> str:
    text = str(val or "").strip()
    text = re.sub(r"\s+", " ", text)
    return text[:max_len]


def _send_max_admin_message(text: str) -> None:
    if not MAX_BOT_TOKEN or not MAX_ADMIN_USER_ID:
        raise RuntimeError("Не заданы MAX_BOT_TOKEN или MAX_ADMIN_USER_ID")
    url = f"{MAX_API_BASE}/messages"
    params = {"user_id": MAX_ADMIN_USER_ID}
    headers = {
        "Authorization": MAX_BOT_TOKEN,
        "Content-Type": "application/json",
    }
    payload = {"text": text}
    resp = requests.post(url, params=params, headers=headers, json=payload, timeout=12, verify=VERIFY_SSL)
    if not resp.ok:
        raise RuntimeError(f"MAX API HTTP {resp.status_code}: {resp.text[:200]}")


def _format_lead_text(data: dict) -> str:
    lead_type = _clean(data.get("type"), 40)
    name = _clean(data.get("name"), 120)
    phone = _clean(data.get("phone"), 40)
    apt = _clean(data.get("apartment"), 120)
    check_in = _clean(data.get("checkIn"), 20)
    check_out = _clean(data.get("checkOut"), 20)
    guests = _clean(data.get("guests"), 10)
    loyalty = _clean(data.get("loyalty"), 20)
    note = _clean(data.get("note"), 500)

    if lead_type == "callback":
        lines = [
            "📞 Новая заявка на обратный звонок (Mini App)",
            f"Имя: {name}",
            f"Телефон: {phone}",
        ]
        if note:
            lines.append(f"Пожелания: {note}")
        return "\n".join(lines)

    lines = [
        "🏠 Новая заявка на подбор / бронь (Mini App)",
        f"Квартира: {apt or 'Любая свободная'}",
    ]
    if check_in or check_out:
        lines.append(f"Даты: {check_in} → {check_out}")
    if guests:
        lines.append(f"Гостей: {guests}")
    if loyalty and loyalty != "0":
        lines.append(f"Лояльность: −{loyalty}%")
    lines.append(f"Имя: {name}")
    lines.append(f"Телефон: {phone}")
    if note:
        lines.append(f"Комментарий: {note}")
    lines.append("")
    lines.append("После подтверждения дат отправьте гостю персональную ссылку в «Гид гостя».")
    return "\n".join(lines)


class LeadRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        print(f"[LEAD] {self.address_string()} - {format % args}", flush=True)

    def _set_cors(self, origin: str) -> None:
        clean = (origin or "").rstrip("/")
        if clean and clean in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", clean)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS, GET")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, status: int, body: dict, origin: str = "") -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._set_cors(origin)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self) -> None:
        origin = self.headers.get("Origin", "")
        self.send_response(204)
        self._set_cors(origin)
        self.end_headers()

    def do_GET(self) -> None:
        if self.path.startswith("/health"):
            self._send_json(200, {"ok": True}, self.headers.get("Origin", ""))
            return
        self._send_json(404, {"ok": False, "error": "not_found"}, self.headers.get("Origin", ""))

    def do_POST(self) -> None:
        origin = self.headers.get("Origin", "")
        if self.path != "/lead":
            self._send_json(404, {"ok": False, "error": "not_found"}, origin)
            return

        if origin and origin.rstrip("/") not in ALLOWED_ORIGINS:
            self._send_json(403, {"ok": False, "error": "forbidden_origin"}, origin)
            return

        client_ip = (
            self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            or self.client_address[0]
        )
        if _is_rate_limited(client_ip):
            self._send_json(429, {"ok": False, "error": "too_many_requests"}, origin)
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 8192:
                self._send_json(400, {"ok": False, "error": "bad_length"}, origin)
                return
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send_json(400, {"ok": False, "error": "invalid_json"}, origin)
            return

        name = _clean(payload.get("name"), 120)
        phone = _clean(payload.get("phone"), 40)
        if len(name) < 2 or len(re.sub(r"\D", "", phone)) < 10:
            self._send_json(400, {"ok": False, "error": "name_or_phone_required"}, origin)
            return

        try:
            text = _format_lead_text(payload)
            _send_max_admin_message(text)
            self._send_json(200, {"ok": True}, origin)
        except Exception as exc:
            print(f"[LEAD ERROR] {html.escape(str(exc))}", flush=True)
            self._send_json(500, {"ok": False, "error": "send_failed"}, origin)


def start_lead_server(port: int = LEAD_PORT) -> threading.Thread:
    server = ThreadingHTTPServer(("0.0.0.0", port), LeadRequestHandler)
    t = threading.Thread(target=server.serve_forever, name="max-lead-server", daemon=True)
    t.start()
    print(f"[LEAD] Listening on 0.0.0.0:{port}/lead (origins={sorted(ALLOWED_ORIGINS)})", flush=True)
    return t


if __name__ == "__main__":
    start_lead_server()
    threading.Event().wait()