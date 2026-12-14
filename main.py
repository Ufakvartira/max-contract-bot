#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Готовый чат-бот для MAX (Long Polling) для заполнения договора найма квартиры гостем.
Гость выбирает квартиру (или переходит по диплинку), вводит:
  1. ФИО полностью
  2. Дату заезда
  3. Дату выезда
  4. Сервис бронирования (Авито, Суточно.ру, Островок, Циан или другой)
  5. Стоимость проживания с сервиса бронирования
После подтверждения бот формирует заполненный PDF-договор с правилами проживания
и отправляет его гостю (и опционально администратору).

Установка зависимостей:
    pip install requests reportlab

Запуск:
    1) Укажите BOT_TOKEN (токен бота MAX из раздела Чат-боты -> Настройки).
    2) При необходимости укажите ADMIN_USER_ID (ваш user_id в MAX для копий договоров).
    3) Запустите: python max_contract_bot.py
"""

import os
import re
import time
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
import urllib3
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from reportlab.lib import colors

# ==============================================================================
# НАСТРОЙКИ БОТА (заполните перед запуском)
# ==============================================================================
# На Bothost токен подставляется автоматически из поля "Bot Token" в панели управления.
# Для локального запуска на ПК задайте переменную окружения MAX_BOT_TOKEN или впишите токен вместо "".
BOT_TOKEN = os.getenv("BOT_TOKEN") or os.getenv("MAX_BOT_TOKEN") or ""
ADMIN_USER_ID = os.getenv("MAX_ADMIN_USER_ID", "102548514")  # Например: "123456789" (необязательно)

API_BASE = "https://platform-api2.max.ru"
# Для platform-api2.max.ru требуется корневой сертификат Минцифры (Russian Trusted Root CA).
# Если он ещё не добавлен в систему/certifi, оставьте False; после установки сертификата поставьте True.
VERIFY_SSL = False
OUTPUT_DIR = Path("./generated_contracts")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# Данные Наймодателя
LANDLORD = {
    "name": "Индивидуальный предприниматель Канунников Владимир Сергеевич",
    "short_name": "ИП Канунников В.С.",
    "inn": "771001284350",
    "phone": "89273379436",
    "checkin_time": "14:00",
    "checkout_time": "12:00",
}

# Список квартир (поддерживаются диплинки ?start=apt_1 ... ?start=apt_5)
APARTMENTS: Dict[str, Dict[str, str]] = {
    "1": {
        "title": "Жквартира",
        "address": "г. Уфа, ул. Пархоменко, д. 156Ж, кв. 92",
    },
    "2": {
        "title": "Жстудия",
        "address": "г. Уфа, ул. Пархоменко, д. 156Ж, кв. 92",
    },
    "3": {
        "title": "Квартира на Ибрагимова",
        "address": "г. Уфа, б-р Ибрагимова, д. 90/2, кв. 476",
    },
    "4": {
        "title": "Черника",
        "address": "г. Уфа, ул. Пархоменко, д. 156А, кв. 4",
    },
    "5": {
        "title": "Оливка",
        "address": "г. Уфа, ул. Пархоменко, д. 156А, кв. 4",
    },
}

BOOKING_SOURCES = ["Авито", "Суточно.ру", "Островок", "Циан", "Напрямую", "Другой сервис"]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("max_contract_bot")

# Простое хранилище состояний диалога в памяти: {user_id: {...}}
USER_SESSIONS: Dict[int, Dict[str, Any]] = {}


# ==============================================================================
# ПОИСК КИРИЛЛИЧЕСКОГО ШРИФТА ДЛЯ PDF
# ==============================================================================
def register_cyrillic_fonts() -> tuple[str, str]:
    """Ищет системный TTF-шрифт с поддержкой кириллицы (Windows / Linux / macOS)."""
    candidates = [
        # Windows
        (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\arialbd.ttf"),
        (r"C:\Windows\Fonts\calibri.ttf", r"C:\Windows\Fonts\calibrib.ttf"),
        # Linux
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ),
        (
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ),
        # macOS
        (
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        ),
    ]
    for regular_path, bold_path in candidates:
        if os.path.exists(regular_path):
            pdfmetrics.registerFont(TTFont("DocFont", regular_path))
            if os.path.exists(bold_path):
                pdfmetrics.registerFont(TTFont("DocFont-Bold", bold_path))
                return "DocFont", "DocFont-Bold"
            return "DocFont", "DocFont"
    # Если системных шрифтов нет (например, в Docker-контейнере Bothost), скачиваем DejaVuSans локально
    fonts_dir = Path(__file__).resolve().parent / "fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)
    reg_local = fonts_dir / "DejaVuSans.ttf"
    bold_local = fonts_dir / "DejaVuSans-Bold.ttf"
    base_url = "https://cdn.jsdelivr.net/npm/dejavu-fonts-ttf@2.37.3/ttf"
    if not reg_local.exists():
        r = requests.get(f"{base_url}/DejaVuSans.ttf", timeout=30)
        r.raise_for_status()
        reg_local.write_bytes(r.content)
    if not bold_local.exists():
        r = requests.get(f"{base_url}/DejaVuSans-Bold.ttf", timeout=30)
        r.raise_for_status()
        bold_local.write_bytes(r.content)
    pdfmetrics.registerFont(TTFont("DocFont", str(reg_local)))
    pdfmetrics.registerFont(TTFont("DocFont-Bold", str(bold_local)))
    return "DocFont", "DocFont-Bold"


FONT_REGULAR, FONT_BOLD = register_cyrillic_fonts()


# ==============================================================================
# ГЕНЕРАЦИЯ ЗАПОЛНЕННОГО PDF-ДОГОВОРА
# ==============================================================================
def build_contract_pdf(data: Dict[str, Any], out_path: Path, signed: bool = False) -> Path:
    """Создаёт заполненный PDF-договор найма жилого помещения с правилами проживания."""
    apt = APARTMENTS[data["apt_id"]]
    contract_date = datetime.now().strftime("%d.%m.%Y")

    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "TitleRu",
        parent=styles["Normal"],
        fontName=FONT_BOLD,
        fontSize=12.5,
        leading=15,
        alignment=1,
        spaceAfter=4,
    )
    subtitle_style = ParagraphStyle(
        "SubRu",
        parent=styles["Normal"],
        fontName=FONT_REGULAR,
        fontSize=9.5,
        leading=12,
        alignment=1,
        textColor=colors.HexColor("#444444"),
        spaceAfter=8,
    )
    h_style = ParagraphStyle(
        "HeadingRu",
        parent=styles["Normal"],
        fontName=FONT_BOLD,
        fontSize=10,
        leading=13,
        spaceBefore=6,
        spaceAfter=3,
    )
    p_style = ParagraphStyle(
        "BodyRu",
        parent=styles["Normal"],
        fontName=FONT_REGULAR,
        fontSize=9.2,
        leading=12.2,
        spaceAfter=3,
    )
    table_label = ParagraphStyle(
        "TblLabel",
        parent=p_style,
        fontName=FONT_BOLD,
        fontSize=8.8,
        leading=11,
        spaceAfter=0,
    )
    table_val = ParagraphStyle(
        "TblVal",
        parent=p_style,
        fontName=FONT_REGULAR,
        fontSize=8.8,
        leading=11,
        spaceAfter=0,
    )

    story: List[Any] = []
    story.append(
        Paragraph(
            f"ДОГОВОР КРАТКОСРОЧНОГО НАЙМА ЖИЛОГО ПОМЕЩЕНИЯ ({apt['title']})",
            title_style,
        )
    )
    story.append(Paragraph(f"г. Уфа &nbsp;&nbsp;&nbsp;|&nbsp;&nbsp;&nbsp; {contract_date}", subtitle_style))

    # Таблица основных параметров бронирования
    summary_rows = [
        [
            Paragraph("Наймодатель:", table_label),
            Paragraph(
                f"{LANDLORD['name']}, ИНН {LANDLORD['inn']}, тел. {LANDLORD['phone']}",
                table_val,
            ),
        ],
        [
            Paragraph("Наниматель (Гость):", table_label),
            Paragraph(
                f"{data['full_name']}<br/>Паспорт: {data.get('passport', '—')}",
                table_val,
            ),
        ],
        [
            Paragraph("Объект найма:", table_label),
            Paragraph(f"{apt['address']} ({apt['title']})", table_val),
        ],
        [
            Paragraph("Заезд / Выезд:", table_label),
            Paragraph(
                f"Заезд: {data['checkin_date']} с {LANDLORD['checkin_time']} &nbsp;|&nbsp; "
                f"Выезд: {data['checkout_date']} до {LANDLORD['checkout_time']}",
                table_val,
            ),
        ],
        [
            Paragraph("Сервис бронирования:", table_label),
            Paragraph(data["booking_source"], table_val),
        ],
        [
            Paragraph("Стоимость проживания:", table_label),
            Paragraph(f"{data['price']} руб.", table_val),
        ],
    ]

    summary_table = Table(summary_rows, colWidths=[48 * mm, 130 * mm])
    summary_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F3F5F8")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(summary_table)
    story.append(Spacer(1, 5))

    sections = [
        (
            "1. ПРЕДМЕТ ДОГОВОРА И СРОК НАЙМА",
            [
                f"1.1. Наймодатель предоставляет Нанимателю за плату во временное владение и пользование "
                f"для временного проживания жилое помещение, расположенное по адресу: {apt['address']} "
                f"(далее — «Квартира»), а Наниматель обязуется своевременно вносить плату и соблюдать условия договора.",
                f"1.2. Срок найма: с {data['checkin_date']} (время заезда с {LANDLORD['checkin_time']}) "
                f"по {data['checkout_date']} (расчётный час выезда до {LANDLORD['checkout_time']}).",
                "1.3. Ранний заезд и поздний выезд согласовываются с Наймодателем заранее при наличии возможности.",
            ],
        ),
        (
            "2. ПОРЯДОК РАСЧЁТОВ",
            [
                f"2.1. Общая стоимость проживания за весь период найма по бронированию через сервис "
                f"«{data['booking_source']}» составляет {data['price']} рублей.",
                "2.2. Оплата производится в порядке и сроки, предусмотренные условиями бронирования. "
                "При необходимости Наймодатель вправе запросить страховой депозит за сохранность имущества, "
                "который возвращается после выезда и проверки квартиры.",
            ],
        ),
        (
            "3. ПРАВА, ОБЯЗАННОСТИ И ПРАВИЛА ПРОЖИВАНИЯ",
            [
                "3.1. Наниматель обязуется использовать Квартиру исключительно для личного проживания, "
                "поддерживать чистоту и бережно относиться к мебели, бытовой технике и отделке.",
                "3.2. В Квартире и на балконе строго запрещено: курение сигарет, вейпов, кальянов и любых "
                "дымных/паровых устройств; проведение вечеринок, шумных мероприятий и распитие спиртных напитков "
                "с нарушением тишины; проживание с животными без предварительного письменного согласования.",
                "3.3. Наниматель обязан соблюдать режим тишины с 23:00 до 08:00, а также не допускать в Квартиру "
                "посторонних лиц сверх согласованного при бронировании количества гостей.",
                "3.4. При выезде Наниматель обязуется выключить свет, воду, электроприборы, закрыть окна и входную дверь.",
            ],
        ),
        (
            "4. ОТВЕТСТВЕННОСТЬ СТОРОН И ЗАКЛЮЧИТЕЛЬНЫЕ ПОЛОЖЕНИЯ",
            [
                "4.1. Наниматель несёт материальную ответственность за ущерб, причинённый Квартире, имуществу "
                "или общедомовому имуществу по вине Нанимателя или приглашённых им лиц.",
                "4.2. При грубом нарушении правил проживания (курение, шум в ночное время, вечеринки, превышение "
                "числа гостей) Наймодатель вправе досрочно расторгнуть договор без возврата оплаты за неиспользованные сутки.",
                (
                    "4.3. Настоящий договор составлен в электронной форме и подписан Нанимателем простой электронной "
                    "подписью (ПЭП) в мессенджере MAX с подтверждением номера телефона."
                    if signed
                    else "4.3. Настоящий договор составлен в электронной форме и подтверждается Нанимателем в мессенджере MAX "
                    "путём передачи данных и нажатия кнопки подтверждения / заселения в Квартиру."
                ),
                "4.4. Настоящий договор является акцептом публичной оферты Наймодателя. Наниматель подтверждает "
                "согласие на обработку персональных данных (ФИО, паспортные данные, фото разворота паспорта, "
                "контактный телефон) в соответствии с ФЗ № 152-ФЗ «О персональных данных» в целях заключения "
                "и исполнения договора найма и идентификации при заселении.",
            ],
        ),
    ]

    for heading, paragraphs in sections:
        story.append(Paragraph(heading, h_style))
        for item in paragraphs:
            story.append(Paragraph(item, p_style))

    story.append(Spacer(1, 8))
    sign_table = Table(
        [
            [
                Paragraph(
                    f"<b>НАЙМОДАТЕЛЬ:</b><br/>{LANDLORD['short_name']}<br/>"
                    f"ИНН {LANDLORD['inn']}<br/>Тел.: {LANDLORD['phone']}",
                    table_val,
                ),
                Paragraph(
                    (
                        f"<b>НАНИМАТЕЛЬ:</b><br/>{data['full_name']}<br/>"
                        f"Паспорт: {data.get('passport', '—')}<br/>"
                        f"Тел.: {data.get('signed_phone', '—')}<br/>"
                        f"Подписано ПЭП в MAX: {data.get('signed_at', contract_date)}"
                        if signed
                        else f"<b>НАНИМАТЕЛЬ:</b><br/>{data['full_name']}<br/>"
                        f"Паспорт: {data.get('passport', '—')}<br/>"
                        f"Бронирование: {data['booking_source']}<br/>"
                        f"Дата составления: {contract_date}"
                    ),
                    table_val,
                ),
            ]
        ],
        colWidths=[89 * mm, 89 * mm],
    )
    sign_table.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    story.append(sign_table)

    if signed:
        story.append(Spacer(1, 6))
        stamp_style = ParagraphStyle(
            "StampStyle",
            parent=table_val,
            fontSize=8.3,
            leading=10.5,
            textColor=colors.HexColor("#14532D"),
        )
        stamp_table = Table(
            [
                [
                    Paragraph(
                        f"<b>ШТАМП ПРОСТОЙ ЭЛЕКТРОННОЙ ПОДПИСИ (ПЭП)</b><br/>"
                        f"Подписант: {data['full_name']} &nbsp;|&nbsp; "
                        f"Телефон (подтверждён в MAX): {data.get('signed_phone', '—')}<br/>"
                        f"ID пользователя MAX: {data.get('signed_user_id', '—')} &nbsp;|&nbsp; "
                        f"Дата и время подписания: {data.get('signed_at', '')}<br/>"
                        f"Акцепт оферты и согласие на ПДн (152-ФЗ): {data.get('consent_accepted_at', data.get('signed_at', ''))}",
                        stamp_style,
                    )
                ]
            ],
            colWidths=[178 * mm],
        )
        stamp_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F0FDF4")),
                    ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor("#16A34A")),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ]
            )
        )
        story.append(stamp_table)

    doc.build(story)
    return out_path


# ==============================================================================
# КЛИЕНТ MAX BOT API (platform-api2.max.ru)
# ==============================================================================
class MaxBotClient:
    def __init__(self, token: str):
        self.token = token
        self.session = requests.Session()
        self.session.verify = VERIFY_SSL
        if not VERIFY_SSL:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        self.session.headers.update({"Authorization": token})

    def get_updates(self, marker: Optional[int] = None, timeout: int = 30) -> Dict[str, Any]:
        params: Dict[str, Any] = {"timeout": timeout, "limit": 100}
        if marker is not None:
            params["marker"] = marker
        resp = self.session.get(f"{API_BASE}/updates", params=params, timeout=timeout + 10)
        resp.raise_for_status()
        return resp.json()

    def send_message(
        self,
        user_id: int,
        text: str,
        buttons: Optional[List[List[Dict[str, str]]]] = None,
        file_token: Optional[str] = None,
        media_type: str = "file",
    ) -> Dict[str, Any]:
        attachments: List[Dict[str, Any]] = []
        if file_token:
            attachments.append({"type": media_type, "payload": {"token": file_token}})
        if buttons:
            attachments.append({"type": "inline_keyboard", "payload": {"buttons": buttons}})

        body: Dict[str, Any] = {"text": text}
        if attachments:
            body["attachments"] = attachments

        resp = self.session.post(
            f"{API_BASE}/messages",
            params={"user_id": user_id},
            json=body,
            timeout=20,
        )
        resp.raise_for_status()
        return resp.json()

    def answer_callback(self, callback_id: str, notification: str = "Принято") -> None:
        body: Dict[str, Any] = {}
        if notification:
            body["notification"] = notification
        resp = self.session.post(
            f"{API_BASE}/answers",
            params={"callback_id": callback_id},
            json=body,
            timeout=15,
        )
        if not resp.ok:
            logger.warning("Ошибка ответа на callback %s: %s", callback_id, resp.text)

    def upload_file(self, file_path: Path) -> str:
        # Шаг 1: получаем URL для загрузки
        up_req = self.session.post(f"{API_BASE}/uploads", params={"type": "file"}, timeout=20)
        up_req.raise_for_status()
        upload_url = up_req.json()["url"]

        # Шаг 2: загружаем файл multipart/form-data
        with open(file_path, "rb") as f:
            up_res = requests.post(
                upload_url,
                files={"data": (file_path.name, f, "application/pdf")},
                timeout=60,
                verify=VERIFY_SSL,
            )
        up_res.raise_for_status()
        token = up_res.json().get("token")
        if not token:
            raise RuntimeError(f"Не удалось получить token файла: {up_res.text}")
        return token

    def send_pdf_with_retry(
        self,
        user_id: int,
        text: str,
        file_path: Path,
        buttons: Optional[List[List[Dict[str, str]]]] = None,
    ) -> None:
        token = self.upload_file(file_path)
        # MAX обрабатывает загруженный файл асинхронно; делаем паузу и повторы при attachment.not.ready
        for delay in (1.5, 2.5, 4.0, 6.0):
            time.sleep(delay)
            try:
                self.send_message(user_id=user_id, text=text, buttons=buttons, file_token=token)
                return
            except requests.HTTPError as exc:
                err_text = exc.response.text if exc.response is not None else str(exc)
                if "attachment.not.ready" in err_text:
                    logger.info("Файл ещё обрабатывается на сервере MAX, повтор через %.1f с...", delay)
                    continue
                raise
        raise RuntimeError("Не удалось отправить PDF после нескольких попыток (attachment.not.ready).")


# ==============================================================================
# ЛОГИКА СЦЕНАРИЯ ЗАПОЛНЕНИЯ ДОГОВОРА
# ==============================================================================
def parse_date(raw_text: str) -> Optional[datetime]:
    """Парсит дату в формате ДД.ММ.ГГГГ (или Д.М.ГГГГ, с точкой/слешем/дефисом)."""
    cleaned = raw_text.strip().replace("/", ".").replace("-", ".")
    match = re.match(r"^(\d{1,2})\.(\d{1,2})\.(\d{2,4})$", cleaned)
    if not match:
        return None
    day, month, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if year < 100:
        year += 2000
    try:
        return datetime(year, month, day)
    except ValueError:
        return None


def start_apartment_menu(bot: MaxBotClient, user_id: int, first_name: str = "", edit_mode: bool = False) -> None:
    if edit_mode and user_id in USER_SESSIONS:
        USER_SESSIONS[user_id]["step"] = "choose_apt"
    else:
        USER_SESSIONS[user_id] = {"step": "choose_apt", "edit_mode": False}
    greeting = f"Здравствуйте{', ' + first_name if first_name else ''}!"
    prompt_text = (
        "Выберите новую квартиру:"
        if edit_mode
        else f"{greeting}\n\nДля оформления договора выберите, пожалуйста, квартиру, которую вы забронировали:"
    )
    buttons = [
        [{"type": "callback", "text": f"{apt['title']} — {apt['address']}", "payload": f"apt:{apt_id}"}]
        for apt_id, apt in APARTMENTS.items()
    ]
    bot.send_message(user_id=user_id, text=prompt_text, buttons=buttons)


OFFER_FULL_TEXT = (
    "ПУБЛИЧНАЯ ОФЕРТА И СОГЛАСИЕ НА ОБРАБОТКУ ПЕРСОНАЛЬНЫХ ДАННЫХ\n\n"
    f"1. Оператор ПДн и Наймодатель: {LANDLORD['name']}, ИНН {LANDLORD['inn']}, тел. {LANDLORD['phone']}.\n"
    "2. Предмет оферты: заключение договора краткосрочного найма жилого помещения на условиях, "
    "указанных в формируемом договоре (заезд с 14:00, выезд до 12:00, запрет курения и вечеринок, "
    "режим тишины с 23:00 до 08:00). Акцептом оферты является нажатие кнопки согласия и подписание договора ПЭП в MAX.\n"
    "3. Персональные данные: ФИО, серия и номер паспорта, фото разворота паспорта, номер телефона, "
    "даты заезда/выезда и ID пользователя MAX.\n"
    "4. Цель обработки (ст. 6 и ст. 9 ФЗ № 152-ФЗ): идентификация Нанимателя при заселении, "
    "заключение и исполнение договора краткосрочного найма жилого помещения.\n"
    "5. Срок и отзыв: данные обрабатываются до полного исполнения обязательств по договору и окончания "
    "проживания. Согласие может быть отозвано путём обращения к Наймодателю по телефону или в мессенджере MAX."
)


def show_offer_and_consent(bot: MaxBotClient, user_id: int, apt_id: str) -> None:
    apt = APARTMENTS[apt_id]
    USER_SESSIONS[user_id] = {"step": "consent", "apt_id": apt_id, "edit_mode": False}
    buttons = [
        [{"type": "callback", "text": "Принимаю оферту и согласие", "payload": "consent:accept"}],
        [{"type": "callback", "text": "Полный текст оферты и ПДн", "payload": "consent:full"}],
    ]
    bot.send_message(
        user_id=user_id,
        text=(
            f"Выбрана квартира: {apt['title']} ({apt['address']}).\n\n"
            "Перед заполнением данных подтвердите, пожалуйста, принятие публичной оферты на краткосрочный найм "
            f"и согласие на обработку персональных данных (ФИО, паспорт, фото паспорта, телефон) оператором "
            f"{LANDLORD['short_name']} (ИНН {LANDLORD['inn']}) в соответствии с ФЗ № 152-ФЗ."
        ),
        buttons=buttons,
    )


def ask_full_name(bot: MaxBotClient, user_id: int, apt_id: str, consent_accepted_at: str = "") -> None:
    USER_SESSIONS[user_id] = {
        "step": "full_name",
        "apt_id": apt_id,
        "edit_mode": False,
        "consent_accepted_at": consent_accepted_at,
    }
    bot.send_message(
        user_id=user_id,
        text="Шаг 1 из 7. Введите ваши ФИО полностью (например: Иванов Иван Иванович):",
    )


def show_booking_source_buttons(bot: MaxBotClient, user_id: int, is_edit: bool = False) -> None:
    buttons = [
        [{"type": "callback", "text": src, "payload": f"src:{src}"}]
        for src in BOOKING_SOURCES
    ]
    prefix_txt = "Выберите сервис бронирования (или напишите его название):" if is_edit else "Шаг 6 из 7. Выберите сервис, через который вы бронировали квартиру (или напишите его название):"
    bot.send_message(user_id=user_id, text=prefix_txt, buttons=buttons)


def show_confirmation(bot: MaxBotClient, user_id: int, session: Dict[str, Any]) -> None:
    apt = APARTMENTS[session["apt_id"]]
    session["step"] = "confirm"
    session["edit_mode"] = False
    summary = (
        "Проверьте, пожалуйста, данные для договора:\n\n"
        f"• Квартира: {apt['title']} ({apt['address']})\n"
        f"• ФИО гостя: {session['full_name']}\n"
        f"• Паспорт: {session.get('passport', '—')}\n"
        f"• Фото паспорта: {'прикреплено' if session.get('passport_photo_token') else 'не прикреплено'}\n"
        f"• Дата заезда: {session['checkin_date']} (с {LANDLORD['checkin_time']})\n"
        f"• Дата выезда: {session['checkout_date']} (до {LANDLORD['checkout_time']})\n"
        f"• Сервис бронирования: {session['booking_source']}\n"
        f"• Стоимость проживания: {session['price']} руб."
    )
    buttons = [
        [{"type": "callback", "text": "Сформировать договор PDF", "payload": "confirm:yes"}],
        [
            {"type": "callback", "text": "Изменить поле", "payload": "confirm:edit_menu"},
            {"type": "callback", "text": "Заполнить заново", "payload": "confirm:restart"},
        ],
    ]
    bot.send_message(user_id=user_id, text=summary, buttons=buttons)


def show_edit_menu(bot: MaxBotClient, user_id: int) -> None:
    buttons = [
        [
            {"type": "callback", "text": "Квартира", "payload": "edit:apt"},
            {"type": "callback", "text": "ФИО", "payload": "edit:full_name"},
        ],
        [
            {"type": "callback", "text": "Паспорт", "payload": "edit:passport"},
            {"type": "callback", "text": "Стоимость", "payload": "edit:price"},
        ],
        [
            {"type": "callback", "text": "Дата заезда", "payload": "edit:checkin_date"},
            {"type": "callback", "text": "Дата выезда", "payload": "edit:checkout_date"},
        ],
        [
            {"type": "callback", "text": "Сервис", "payload": "edit:booking_source"},
            {"type": "callback", "text": "Фото паспорта", "payload": "edit:passport_photo"},
        ],
        [{"type": "callback", "text": "Назад к проверке", "payload": "edit:back"}],
    ]
    bot.send_message(user_id=user_id, text="Какое поле нужно исправить?", buttons=buttons)


def normalize_price(raw_text: str) -> Optional[str]:
    digits = re.sub(r"[^\d.,]", "", raw_text).replace(",", ".")
    if not digits:
        return None
    try:
        val = float(digits)
        if val <= 0:
            return None
        return f"{int(val):,}".replace(",", " ") if val.is_integer() else f"{val:,.2f}".replace(",", " ")
    except ValueError:
        return None


def finalize_contract(bot: MaxBotClient, user_id: int, session: Dict[str, Any]) -> None:
    bot.send_message(user_id=user_id, text="Формирую проект договора в формате PDF, подождите пару секунд...")
    safe_name = re.sub(r"[^А-Яа-яA-Za-z0-9_-]+", "_", session["full_name"]).strip("_")[:40]
    filename = f"dogovor_kv{session['apt_id']}_{safe_name}_{int(time.time())}.pdf"
    pdf_path = OUTPUT_DIR / filename

    build_contract_pdf(session, pdf_path, signed=False)
    sign_buttons = [
        [{"type": "request_contact", "text": "Подписать (подтвердить номер)"}],
        [{"type": "callback", "text": "Изменить данные", "payload": "confirm:edit_menu"}],
    ]
    bot.send_pdf_with_retry(
        user_id=user_id,
        text=(
            "Проект договора готов! Пожалуйста, откройте и проверьте документ.\n\n"
            "Чтобы подписать договор простой электронной подписью и отправить его администратору на проверку, "
            "нажмите кнопку «Подписать (подтвердить номер)» ниже:"
        ),
        file_path=pdf_path,
        buttons=sign_buttons,
    )
    session["step"] = "awaiting_signature"


def complete_signature(bot: MaxBotClient, user_id: int, session: Dict[str, Any], phone: str) -> None:
    session["signed_phone"] = phone
    session["signed_user_id"] = str(user_id)
    session["signed_at"] = datetime.now().strftime("%d.%m.%Y %H:%M:%S")

    bot.send_message(user_id=user_id, text="Фиксирую электронную подпись и отправляю договор администратору...")
    safe_name = re.sub(r"[^А-Яа-яA-Za-z0-9_-]+", "_", session["full_name"]).strip("_")[:40]
    filename = f"dogovor_kv{session['apt_id']}_{safe_name}_signed_{int(time.time())}.pdf"
    signed_pdf_path = OUTPUT_DIR / filename

    build_contract_pdf(session, signed_pdf_path, signed=True)
    bot.send_pdf_with_retry(
        user_id=user_id,
        text=(
            "Договор подписан простой электронной подписью и отправлен администратору на проверку!\n"
            "Как только администратор подтвердит договор, вам придёт уведомление в этот чат."
        ),
        file_path=signed_pdf_path,
    )

    if ADMIN_USER_ID.isdigit():
        apt = APARTMENTS[session["apt_id"]]
        admin_text = (
            f"Подписанный договор на проверку:\n"
            f"• Квартира: {apt['title']} ({apt['address']})\n"
            f"• ФИО: {session['full_name']}\n"
            f"• Паспорт: {session.get('passport', '—')}\n"
            f"• Телефон: {phone}\n"
            f"• Даты: {session['checkin_date']} — {session['checkout_date']}\n"
            f"• Сервис: {session['booking_source']} | Сумма: {session['price']} руб.\n"
            f"• Подписан ПЭП: {session['signed_at']}"
        )
        admin_buttons = [
            [
                {"type": "callback", "text": "Одобрить договор", "payload": f"admin:approve:{user_id}"},
                {"type": "callback", "text": "Отклонить", "payload": f"admin:reject:{user_id}"},
            ]
        ]
        try:
            if session.get("passport_photo_token"):
                bot.send_message(
                    user_id=int(ADMIN_USER_ID),
                    text=f"Фото разворота паспорта: {session['full_name']} (паспорт {session.get('passport', '—')})",
                    file_token=session["passport_photo_token"],
                    media_type=session.get("passport_photo_type", "image"),
                )
            bot.send_pdf_with_retry(
                user_id=int(ADMIN_USER_ID),
                text=admin_text,
                file_path=signed_pdf_path,
                buttons=admin_buttons,
            )
        except Exception as exc:
            logger.warning("Не удалось отправить подписанный договор администратору: %s", exc)

    USER_SESSIONS.pop(user_id, None)


def handle_update(bot: MaxBotClient, upd: Dict[str, Any]) -> None:
    upd_type = upd.get("update_type")

    # 1. Запуск бота (в том числе по диплинку ?start=apt_1)
    if upd_type == "bot_started":
        user = upd.get("user") or {}
        user_id = user.get("user_id")
        if not user_id:
            return
        logger.info("Запуск бота от user_id=%s (%s)", user_id, user.get("first_name", ""))
        payload = (upd.get("payload") or "").strip()
        match = re.match(r"^(?:apt_)?([1-5])$", payload)
        if match:
            show_offer_and_consent(bot, user_id, match.group(1))
        else:
            start_apartment_menu(bot, user_id, user.get("first_name", ""))
        return

    # 2. Нажатие на inline-кнопку
    if upd_type == "message_callback":
        cb = upd.get("callback") or {}
        callback_id = cb.get("callback_id")
        payload = cb.get("payload", "")
        user_id = (cb.get("user") or {}).get("user_id")
        if callback_id:
            bot.answer_callback(callback_id)
        if not user_id:
            return

        session = USER_SESSIONS.get(user_id)

        if payload.startswith("apt:"):
            apt_id = payload.split(":", 1)[1]
            if apt_id in APARTMENTS:
                if session and session.get("edit_mode"):
                    session["apt_id"] = apt_id
                    show_confirmation(bot, user_id, session)
                else:
                    show_offer_and_consent(bot, user_id, apt_id)
        elif payload == "consent:full":
            if session and session.get("step") == "consent":
                bot.send_message(
                    user_id=user_id,
                    text=OFFER_FULL_TEXT,
                    buttons=[[{"type": "callback", "text": "Принимаю оферту и согласие", "payload": "consent:accept"}]],
                )
        elif payload == "consent:accept":
            if session and session.get("step") == "consent":
                accepted_at = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
                ask_full_name(bot, user_id, session["apt_id"], consent_accepted_at=accepted_at)
        elif payload.startswith("src:"):
            if session and session.get("step") == "booking_source":
                chosen_source = payload.split(":", 1)[1]
                if chosen_source == "Другой сервис":
                    bot.send_message(
                        user_id=user_id,
                        text="Напишите, пожалуйста, название сервиса, через который вы бронировали квартиру:",
                    )
                    return
                session["booking_source"] = chosen_source
                if session.get("edit_mode"):
                    show_confirmation(bot, user_id, session)
                else:
                    session["step"] = "price"
                    bot.send_message(
                        user_id=user_id,
                        text="Шаг 7 из 7. Укажите общую стоимость проживания в рублях (как в сервисе бронирования, например: 12000):",
                    )
        elif payload.startswith("admin:approve:"):
            guest_id = payload.split(":", 2)[2]
            if guest_id.isdigit():
                bot.send_message(
                    user_id=int(guest_id),
                    text="Администратор проверил и подтвердил ваш договор! Добро пожаловать!",
                )
            return
        elif payload.startswith("admin:reject:"):
            guest_id = payload.split(":", 2)[2]
            if guest_id.isdigit():
                bot.send_message(
                    user_id=int(guest_id),
                    text=(
                        "Администратор попросил уточнить данные в договоре. "
                        "Пожалуйста, свяжитесь с администратором или заполните договор заново командой /start."
                    ),
                )
            return
        elif payload == "confirm:yes":
            if session and session.get("step") == "confirm":
                finalize_contract(bot, user_id, session)
        elif payload == "confirm:restart":
            start_apartment_menu(bot, user_id)
        elif payload == "confirm:edit_menu":
            if session:
                show_edit_menu(bot, user_id)
        elif payload == "edit:back":
            if session:
                show_confirmation(bot, user_id, session)
        elif payload.startswith("edit:") and session:
            field = payload.split(":", 1)[1]
            session["edit_mode"] = True
            if field == "apt":
                start_apartment_menu(bot, user_id, edit_mode=True)
            elif field == "full_name":
                session["step"] = "full_name"
                bot.send_message(user_id=user_id, text="Введите исправленные ФИО полностью:")
            elif field == "passport":
                session["step"] = "passport"
                bot.send_message(user_id=user_id, text="Введите исправленные серию и номер паспорта (например: 8012 345678):")
            elif field == "passport_photo":
                session["step"] = "passport_photo"
                bot.send_message(
                    user_id=user_id,
                    text="Пришлите новое фото разворота паспорта (страница с фотографией и данными):",
                )
            elif field == "checkin_date":
                session["step"] = "checkin_date"
                bot.send_message(user_id=user_id, text="Введите исправленную дату заезда (например: 16.12.2026):")
            elif field == "checkout_date":
                session["step"] = "checkout_date"
                bot.send_message(user_id=user_id, text="Введите исправленную дату выезда (например: 18.12.2026):")
            elif field == "booking_source":
                session["step"] = "booking_source"
                show_booking_source_buttons(bot, user_id, is_edit=True)
            elif field == "price":
                session["step"] = "price"
                bot.send_message(user_id=user_id, text="Введите исправленную стоимость проживания в рублях:")
        return

    # 3. Текстовое сообщение от гостя
    if upd_type == "message_created":
        msg = upd.get("message") or {}
        sender = msg.get("sender") or {}
        if sender.get("is_bot"):
            return
        user_id = sender.get("user_id")
        body = msg.get("body") or {}
        text = (body.get("text") or "").strip()
        attachments = body.get("attachments") or []
        if not user_id:
            return
        logger.info("Сообщение от user_id=%s (%s): %s", user_id, sender.get("first_name", ""), text)

        session = USER_SESSIONS.get(user_id)
        if session and session.get("step") == "awaiting_signature":
            contact_att = next((a for a in attachments if a.get("type") == "contact"), None)
            if contact_att:
                vcf = (contact_att.get("payload") or {}).get("vcf_info") or ""
                tel_match = re.search(r"TEL[^:]*:([^\r\n]+)", vcf)
                phone = tel_match.group(1).strip() if tel_match else "Подтверждён в MAX"
                complete_signature(bot, user_id, session, phone)
                return

        if text.lower() in {"/start", "старт", "начать", "договор", "отмена"}:
            start_apartment_menu(bot, user_id, sender.get("first_name", ""))
            return

        session = USER_SESSIONS.get(user_id)
        if not session:
            start_apartment_menu(bot, user_id, sender.get("first_name", ""))
            return

        step = session.get("step")
        is_edit = bool(session.get("edit_mode"))

        if step == "consent":
            bot.send_message(
                user_id=user_id,
                text="Нажмите кнопку «Принимаю оферту и согласие» выше, чтобы перейти к заполнению договора.",
            )
            return

        if step == "full_name":
            if len(text) < 5 or len(text.split()) < 2:
                bot.send_message(user_id=user_id, text="Пожалуйста, укажите фамилию и имя (желательно ФИО полностью):")
                return
            session["full_name"] = text
            if is_edit:
                show_confirmation(bot, user_id, session)
            else:
                session["step"] = "passport"
                bot.send_message(user_id=user_id, text="Шаг 2 из 7. Укажите серию и номер паспорта (например: 8012 345678):")

        elif step == "passport":
            compact = re.sub(r"\s+", "", text)
            if len(compact) < 6:
                bot.send_message(user_id=user_id, text="Пожалуйста, укажите серию и номер паспорта полностью (например: 8012 345678):")
                return
            digits_only = re.sub(r"\D", "", text)
            if len(digits_only) == 10 and len(compact) == 10:
                session["passport"] = f"{digits_only[:4]} {digits_only[4:]}"
            else:
                session["passport"] = text.strip()
            if is_edit:
                show_confirmation(bot, user_id, session)
            else:
                session["step"] = "passport_photo"
                bot.send_message(
                    user_id=user_id,
                    text=(
                        "Шаг 3 из 7. Пришлите, пожалуйста, фото разворота паспорта "
                        "(страницы с фотографией и основными данными) для подтверждения личности при заселении:"
                    ),
                )

        elif step == "passport_photo":
            media_att = next((a for a in attachments if a.get("type") in {"image", "file"}), None)
            if not media_att:
                bot.send_message(
                    user_id=user_id,
                    text="Пожалуйста, прикрепите именно фотографию (или скан-файл) разворота паспорта через значок скрепки/камеры.",
                )
                return
            token = (media_att.get("payload") or {}).get("token")
            if not token:
                bot.send_message(user_id=user_id, text="Не удалось прочитать файл, попробуйте отправить фото ещё раз.")
                return
            session["passport_photo_token"] = token
            session["passport_photo_type"] = media_att["type"]
            if is_edit:
                show_confirmation(bot, user_id, session)
            else:
                session["step"] = "checkin_date"
                bot.send_message(user_id=user_id, text="Шаг 4 из 7. Укажите дату заезда (например: 15.12.2026):")

        elif step == "checkin_date":
            dt = parse_date(text)
            if not dt:
                bot.send_message(user_id=user_id, text="Неверный формат даты. Введите дату заезда в формате ДД.ММ.ГГГГ (например: 16.12.2026):")
                return
            session["checkin_date"] = dt.strftime("%d.%m.%Y")
            if is_edit:
                out_dt = parse_date(session.get("checkout_date", ""))
                if out_dt and out_dt <= dt:
                    session["step"] = "checkout_date"
                    bot.send_message(
                        user_id=user_id,
                        text=f"Дата выезда ({out_dt.strftime('%d.%m.%Y')}) раньше или совпадает с новой датой заезда. Введите новую дату выезда:",
                    )
                else:
                    show_confirmation(bot, user_id, session)
            else:
                session["step"] = "checkout_date"
                bot.send_message(user_id=user_id, text="Шаг 5 из 7. Укажите дату выезда (например: 18.12.2026):")

        elif step == "checkout_date":
            dt = parse_date(text)
            if not dt:
                bot.send_message(user_id=user_id, text="Неверный формат даты. Введите дату выезда в формате ДД.ММ.ГГГГ (например: 18.12.2026):")
                return
            in_dt = parse_date(session.get("checkin_date", ""))
            if in_dt and dt <= in_dt:
                bot.send_message(
                    user_id=user_id,
                    text=(
                        f"Ошибка: дата выезда ({dt.strftime('%d.%m.%Y')}) не может быть раньше или равна дате заезда "
                        f"({in_dt.strftime('%d.%m.%Y')}). Укажите правильную дату выезда:"
                    ),
                )
                return
            session["checkout_date"] = dt.strftime("%d.%m.%Y")
            if is_edit:
                show_confirmation(bot, user_id, session)
            else:
                session["step"] = "booking_source"
                show_booking_source_buttons(bot, user_id)

        elif step == "booking_source":
            session["booking_source"] = text
            if is_edit:
                show_confirmation(bot, user_id, session)
            else:
                session["step"] = "price"
                bot.send_message(
                    user_id=user_id,
                    text="Шаг 7 из 7. Укажите общую стоимость проживания в рублях (как в сервисе бронирования, например: 12000):",
                )

        elif step == "price":
            price_str = normalize_price(text)
            if not price_str:
                bot.send_message(user_id=user_id, text="Пожалуйста, введите стоимость числом (например: 12000):")
                return
            session["price"] = price_str
            show_confirmation(bot, user_id, session)

        elif step == "confirm":
            bot.send_message(user_id=user_id, text="Нажмите кнопку «Сформировать договор PDF», «Изменить поле» или «Заполнить заново» выше.")

        elif step == "awaiting_signature":
            bot.send_message(
                user_id=user_id,
                text="Чтобы подписать договор, нажмите кнопку «Подписать (подтвердить номер)» под PDF-файлом выше.",
            )


def main() -> None:
    if not BOT_TOKEN or BOT_TOKEN.startswith("ВСТАВЬТЕ_"):
        raise SystemExit("Укажите токен бота в переменной BOT_TOKEN или в MAX_BOT_TOKEN.")

    bot = MaxBotClient(BOT_TOKEN)
    marker: Optional[int] = None
    logger.info("Бот запущен (Long Polling). Ожидание сообщений...")

    while True:
        try:
            data = bot.get_updates(marker=marker, timeout=30)
            for upd in data.get("updates", []):
                try:
                    handle_update(bot, upd)
                except Exception as exc:
                    logger.exception("Ошибка при обработке события: %s", exc)
            if data.get("marker") is not None:
                marker = data["marker"]
        except requests.RequestException as exc:
            logger.warning("Сетевая ошибка при опросе MAX API: %s. Пауза 5 с...", exc)
            time.sleep(5)
        except KeyboardInterrupt:
            logger.info("Остановка бота.")
            break


if __name__ == "__main__":
    main()