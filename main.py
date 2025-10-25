# -*- coding: utf-8 -*-
"""
Телеграм-бот: графики смен по 8-недельному циклу.

Функции:
- Настройка текущей недели (0..7), хранение якоря недели.
- Выбор года и месяца для отображения.
- Картинки: месяц (с WD:кол-во), год (в шапке только WD:за год).
- Текстовые ответы с количеством рабочих дней (месяц/год).
- После любого действия бот показывает меню с выбранной датой.

Запуск:
  1) pip install -r requirements.txt
  2) .env: BOT_TOKEN=123456:ABC...
  3) python main.py
"""

from __future__ import annotations

import asyncio
import calendar
import json
import os
import io
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from dotenv import load_dotenv

try:
    from aiogram import Bot, Dispatcher, F, Router
    from aiogram.filters import Command
    from aiogram.types import CallbackQuery, Message
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from aiogram.client.default import DefaultBotProperties
    from aiogram.types.input_file import FSInputFile
except ImportError:
    raise SystemExit(
        "Не найден aiogram. Установите зависимости: pip install -r requirements.txt"
    )


# -------------------------- Константы и настройки --------------------------

DATA_FILE = Path("data/users.json")
DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
IMAGES_DIR = Path("data/images")
IMAGES_DIR.mkdir(parents=True, exist_ok=True)

calendar.setfirstweekday(calendar.MONDAY)

# Holidays (Germany) support via `holidays` library
try:  # optional dependency; if missing, holidays highlighting is skipped
    import holidays as _pyholidays  # type: ignore
except Exception:  # pragma: no cover
    _pyholidays = None  # type: ignore

# Simple cache for computed holiday dates per year
_DE_HOLIDAYS_CACHE: Dict[int, Set[date]] = {}


def _easter_sunday(year: int) -> date:
    """Gregorian Easter Sunday (Western) for given year.
    Meeus/Jones/Butcher algorithm.
    """
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def _fallback_de_holidays(year: int, subdiv: Optional[str]) -> Set[date]:
    """Reasonable fallback set for Germany (+ Thüringen extras when selected).

    Covers major nationwide public holidays and key moveable feasts.
    """
    res: Set[date] = set()
    # Fixed nationwide
    res.update({
        date(year, 1, 1),   # Neujahr
        date(year, 5, 1),   # Tag der Arbeit
        date(year, 10, 3),  # Tag der Deutschen Einheit
        date(year, 12, 25), # 1. Weihnachtstag
        date(year, 12, 26), # 2. Weihnachtstag
    })
    # Moveable nationwide
    easter = _easter_sunday(year)
    res.add(easter - timedelta(days=2))  # Karfreitag
    res.add(easter + timedelta(days=1))  # Ostermontag
    res.add(easter + timedelta(days=39)) # Christi Himmelfahrt
    res.add(easter + timedelta(days=50)) # Pfingstmontag

    # Subdivision-specific (Thüringen)
    if subdiv and subdiv.upper() == "TH":
        res.add(date(year, 10, 31))  # Reformationstag
        res.add(date(year, 9, 20))   # Weltkindertag
    return res


def get_de_holidays(year: int) -> Set[date]:
    """Return a set of German public holiday dates for the given year.

    If the `holidays` package is not available, returns an empty set.
    """
    if year in _DE_HOLIDAYS_CACHE:
        return _DE_HOLIDAYS_CACHE[year]
    subdiv_env = os.getenv("HOLIDAYS_DE_SUBDIVISION") or os.getenv("DE_HOLIDAYS_SUBDIV")
    if _pyholidays is None:
        # Robust fallback without external library
        fallback = _fallback_de_holidays(year, subdiv_env)
        _DE_HOLIDAYS_CACHE[year] = fallback
        return fallback
    try:
        # Prefer public API for country holidays (optionally with subdivision)
        if subdiv_env:
            de = _pyholidays.country_holidays("DE", years=year, subdiv=subdiv_env)  # type: ignore[attr-defined]
        else:
            de = _pyholidays.country_holidays("DE", years=year)  # type: ignore[attr-defined]
    except Exception:
        try:
            de = _pyholidays.Germany(years=year)  # type: ignore[attr-defined]
        except Exception:
            de = {}
    # Keys are date-like; convert to plain date set
    keys = []
    try:
        keys = list(de.keys())  # type: ignore[attr-defined]
    except Exception:
        keys = []
    res: Set[date] = set()
    for d in keys:
        if isinstance(d, date):
            res.add(d)
        else:
            try:
                res.add(d.date())  # type: ignore[attr-defined]
            except Exception:
                pass
    # Ensure we include critical dates even if library misses some or is outdated
    res |= _fallback_de_holidays(year, subdiv_env)

    _DE_HOLIDAYS_CACHE[year] = res
    return res
# 8-недельные шаблоны рабочих дней (0=Пн..6=Вс)
WEEK_PATTERNS: List[Set[int]] = [
    {0, 1, 3, 4},
    {0, 1, 3, 4},
    {0, 1, 3, 4},
    {0, 1, 2, 4, 5},
    {0, 1, 4, 5},
    {0, 1, 4, 5},
    {0, 1, 4, 5},
    {0, 1, 2, 3, 4},
]
CYCLE_WEEKS = len(WEEK_PATTERNS)

# Новый график «4 дня подряд»
# 3 недели Ср–Сб (4 дня), 1 неделя Пн–Пт (5), 3 недели Пн–Чт (4), 1 неделя Вт–Сб (5)
PATTERNS_FOUR_DAY: List[Set[int]] = [
    {2, 3, 4, 5},
    {2, 3, 4, 5},
    {2, 3, 4, 5},
    {0, 1, 2, 3, 4},
    {0, 1, 2, 3},
    {0, 1, 2, 3},
    {0, 1, 2, 3},
    {1, 2, 3, 4, 5},
]

SCHEDULE_TWO = "2"
SCHEDULE_FOUR = "4"

WEEKDAY_SHORT_RU = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
MONTHS_RU = [
    "\u042f\u043d\u0432\u0430\u0440\u044c",  # Январь
    "\u0424\u0435\u0432\u0440\u0430\u043b\u044c",  # Февраль
    "\u041c\u0430\u0440\u0442",  # Март
    "\u0410\u043f\u0440\u0435\u043b\u044c",  # Апрель
    "\u041c\u0430\u0439",  # Май
    "\u0418\u044e\u043d\u044c",  # Июнь
    "\u0418\u044e\u043b\u044c",  # Июль
    "\u0410\u0432\u0433\u0443\u0441\u0442",  # Август
    "\u0421\u0435\u043d\u0442\u044f\u0431\u0440\u044c",  # Сентябрь
    "\u041e\u043a\u0442\u044f\u0431\u0440\u044c",  # Октябрь
    "\u041d\u043e\u044f\u0431\u0440\u044c",  # Ноябрь
    "\u0414\u0435\u043a\u0430\u0431\u0440\u044c",  # Декабрь
]

load_dotenv()


# -------------------------- Хранилище настроек -----------------------------

def _load_store() -> Dict[str, dict]:
    if not DATA_FILE.exists():
        return {}
    try:
        with DATA_FILE.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_store(store: Dict[str, dict]) -> None:
    with DATA_FILE.open("w", encoding="utf-8") as f:
        json.dump(store, f, ensure_ascii=False, indent=2)


def get_user_anchor(user_id: int) -> Optional[date]:
    store = _load_store()
    rec = store.get(str(user_id))
    if not rec:
        return None
    try:
        return datetime.strptime(rec["anchor"], "%Y-%m-%d").date()
    except Exception:
        return None


def set_user_anchor(user_id: int, anchor: date) -> None:
    store = _load_store()
    rec = store.get(str(user_id)) or {}
    rec["anchor"] = anchor.isoformat()
    store[str(user_id)] = rec
    _save_store(store)


def get_selected_year(user_id: int) -> Optional[int]:
    store = _load_store()
    rec = store.get(str(user_id))
    if not rec:
        return None
    val = rec.get("sel_year")
    try:
        return int(val) if val is not None else None
    except Exception:
        return None


def set_selected_year(user_id: int, year: int) -> None:
    store = _load_store()
    rec = store.get(str(user_id)) or {}
    rec["sel_year"] = int(year)
    store[str(user_id)] = rec
    _save_store(store)


def get_selected_month(user_id: int) -> Optional[int]:
    store = _load_store()
    rec = store.get(str(user_id))
    if not rec:
        return None
    val = rec.get("sel_month")
    try:
        return int(val) if val is not None else None
    except Exception:
        return None


def set_selected_month(user_id: int, month: int) -> None:
    store = _load_store()
    rec = store.get(str(user_id)) or {}
    rec["sel_month"] = int(month)
    store[str(user_id)] = rec
    _save_store(store)


def get_user_schedule(user_id: int) -> Optional[str]:
    store = _load_store()
    rec = store.get(str(user_id))
    if not rec:
        return None
    val = rec.get("schedule")
    if val in (SCHEDULE_TWO, SCHEDULE_FOUR):
        return val
    return None


def set_user_schedule(user_id: int, schedule: str) -> None:
    if schedule not in (SCHEDULE_TWO, SCHEDULE_FOUR):
        raise ValueError("invalid schedule")
    store = _load_store()
    rec = store.get(str(user_id)) or {}
    rec["schedule"] = schedule
    store[str(user_id)] = rec
    _save_store(store)


def get_user_patterns(user_id: int) -> List[Set[int]]:
    sch = get_user_schedule(user_id)
    if sch == SCHEDULE_FOUR:
        return PATTERNS_FOUR_DAY
    # по умолчанию — старый график
    return WEEK_PATTERNS


# ----------------------------- Логика даты/смен ----------------------------

def monday_of(d: date) -> date:
    return d - timedelta(days=d.weekday())


def week_index_for_day(day: date, anchor_monday: date) -> int:
    delta_weeks = (day - anchor_monday).days // 7
    return delta_weeks % CYCLE_WEEKS


def calc_anchor_from_selected_week(today: date, selected: int) -> date:
    # "selected" — номер текущей рабочей недели (0..7) в 8-недельном цикле
    # Сдвигаем якорь (понедельник) на selected недель назад
    return monday_of(today) - timedelta(weeks=selected)


def is_working_day(day: date, anchor_monday: date, patterns: List[Set[int]]) -> bool:
    idx = week_index_for_day(day, anchor_monday)
    return day.weekday() in patterns[idx]


def count_working_days_in_month(year: int, month: int, anchor_monday: date, patterns: List[Set[int]]) -> int:
    total = 0
    for week in calendar.monthcalendar(year, month):
        for d in week:
            if d == 0:
                continue
            day = date(year, month, d)
            if is_working_day(day, anchor_monday, patterns):
                total += 1
    return total


def count_working_days_in_year(year: int, anchor_monday: date, patterns: List[Set[int]]) -> Tuple[int, List[int]]:
    monthly = [count_working_days_in_month(year, m, anchor_monday, patterns) for m in range(1, 13)]
    return sum(monthly), monthly


# ----------------------------- Рендер изображений ---------------------------

def render_calendar_image(year: int, month: int, anchor_monday: date, today: date, patterns: List[Set[int]]) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    W, H = 1200, 900
    MARGIN = 40
    HEADER_H = 70
    WEEK_HDR_H = 36
    LEGEND_H = 50
    ROWS, COLS = 6, 7

    grid_w = W - 2 * MARGIN
    grid_h = H - 2 * MARGIN - HEADER_H - WEEK_HDR_H - LEGEND_H
    cell_w = grid_w / COLS
    cell_h = grid_h / ROWS

    img = Image.new("RGB", (W, H), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Try fonts with Cyrillic support
    font = None
    for fp in [
        "data/fonts/DejaVuSans.ttf",
        "data/fonts/NotoSans-Regular.ttf",
        "data/fonts/Arial.ttf",
        os.path.join(os.environ.get("WINDIR", os.environ.get("windir", "")), "Fonts", "arial.ttf"),
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/Library/Fonts/Arial Unicode.ttf",
        "/Library/Fonts/Arial.ttf",
    ]:
        try:
            if fp and os.path.exists(fp):
                font = ImageFont.truetype(fp, 18)
                break
        except Exception:
            pass
    if font is None:
        try:
            font = ImageFont.truetype("arial.ttf", 18)
        except Exception:
            try:
                font = ImageFont.load_default()
            except Exception:
                font = None

    # Prepare German holidays for the selected year
    de_holidays = get_de_holidays(year)

    # Header with month total
    m_total = count_working_days_in_month(year, month, anchor_monday, patterns)
    # Добавляем название месяца
    try:
        month_name = MONTHS_RU[month - 1]
    except Exception:
        month_name = f"{month:02d}"
    header_text = f"{month_name} {year}  WD:{m_total}"
    draw.text((MARGIN, MARGIN), header_text, fill=(0, 0, 0), font=font)

    # Weekday header (ASCII)
    weekdays_ascii = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
    y0 = MARGIN + HEADER_H
    for c, wd in enumerate(weekdays_ascii):
        x = int(MARGIN + c * cell_w + 6)
        draw.text((x, y0), wd, fill=(60, 60, 60), font=font)

    # Grid and cells
    month_weeks = calendar.monthcalendar(year, month)
    while len(month_weeks) < ROWS:
        month_weeks.append([0] * COLS)

    grid_top = MARGIN + HEADER_H + WEEK_HDR_H
    # Start date (Monday) for the first visible cell
    grid_start = monday_of(date(year, month, 1))
    for r in range(ROWS):
        for c in range(COLS):
            x1 = int(MARGIN + c * cell_w)
            y1 = int(grid_top + r * cell_h)
            x2 = int(MARGIN + (c + 1) * cell_w)
            y2 = int(grid_top + (r + 1) * cell_h)

            # Actual date for this cell (including prev/next month)
            day = grid_start + timedelta(days=r * 7 + c)
            in_month = (day.month == month)
            working = is_working_day(day, anchor_monday, patterns)
            if in_month:
                fill = (213, 245, 227) if working else (255, 255, 255)
                if not working and day.weekday() >= 5:
                    fill = (243, 244, 246)
            else:
                # Out-of-month cells use softer tint but still reflect schedule
                fill = (233, 247, 239) if working else (245, 245, 245)
            draw.rectangle([x1, y1, x2, y2], fill=fill, outline=(210, 210, 210))

            # Holiday overlay: highlight only if holiday falls on a working day per schedule
            if in_month and (day in de_holidays) and working:
                hol_yellow = (255, 247, 153)
                hol_green = (163, 230, 163)
                # Two triangles split by 45-degree diagonal (top-left to bottom-right)
                draw.polygon([(x1, y1), (x2, y1), (x2, y2)], fill=hol_yellow)
                draw.polygon([(x1, y1), (x1, y2), (x2, y2)], fill=hol_green)
                # Re-draw cell border on top
                draw.rectangle([x1, y1, x2, y2], outline=(210, 210, 210))

            dn = f"{day.day}"
            txt_color = (20, 20, 20) if in_month else (120, 120, 120)
            draw.text((x1 + 8, y1 + 6), dn, fill=txt_color, font=font)

            if day == today:
                draw.rectangle([x1 + 2, y1 + 2, x2 - 2, y2 - 2], outline=(220, 0, 0), width=3)

    # Legend (ASCII labels)
    legend_y = H - MARGIN - LEGEND_H + 10
    legend_items = [
        ((213, 245, 227), "work"),
        ((255, 255, 255), "off"),
        (None, "holiday"),
        ((220, 0, 0), "today"),
    ]
    lx = MARGIN
    for color, label in legend_items:
        box = [lx, legend_y, lx + 22, legend_y + 22]
        if label == "today":
            draw.rectangle(box, outline=color, width=3)
        elif label == "holiday":
            # Draw the diagonal holiday pattern sample
            x1, y1, x2, y2 = box
            hy, hg = (255, 247, 153), (163, 230, 163)
            draw.polygon([(x1, y1), (x2, y1), (x2, y2)], fill=hy)
            draw.polygon([(x1, y1), (x1, y2), (x2, y2)], fill=hg)
            draw.rectangle(box, outline=(200, 200, 200))
        else:
            draw.rectangle(box, fill=color, outline=(200, 200, 200))
        draw.text((lx + 28, legend_y + 4), label, fill=(0, 0, 0), font=font)
        lx += 110

    bio = io.BytesIO()
    img.save(bio, format="PNG")
    return bio.getvalue()


def save_calendar_image(year: int, month: int, anchor_monday: date, today: date, user_id: int, patterns: List[Set[int]]) -> Path:
    data = render_calendar_image(year, month, anchor_monday, today, patterns)
    out = IMAGES_DIR / f"cal_{user_id}_{year}_{month:02d}.png"
    with out.open("wb") as f:
        f.write(data)
    return out


def render_year_image(year: int, anchor_monday: date, today: date, patterns: List[Set[int]]) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    # Canvas for 12 months (3x4)
    W, H = 1800, 1400
    MARGIN = 30
    HEADER_H = 60
    GRID_GAP = 18
    COLS, ROWS = 3, 4

    month_w = (W - 2 * MARGIN - (COLS - 1) * GRID_GAP) // COLS
    month_h = (H - 2 * MARGIN - HEADER_H - (ROWS - 1) * GRID_GAP) // ROWS

    img = Image.new("RGB", (W, H), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Try fonts with Cyrillic support
    font = None
    for fp in [
        "data/fonts/DejaVuSans.ttf",
        "data/fonts/NotoSans-Regular.ttf",
        "data/fonts/Arial.ttf",
        os.path.join(os.environ.get("WINDIR", os.environ.get("windir", "")), "Fonts", "arial.ttf"),
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/Library/Fonts/Arial Unicode.ttf",
        "/Library/Fonts/Arial.ttf",
    ]:
        try:
            if fp and os.path.exists(fp):
                font = ImageFont.truetype(fp, 12)
                break
        except Exception:
            pass
    if font is None:
        try:
            font = ImageFont.truetype("arial.ttf", 12)
        except Exception:
            try:
                font = ImageFont.load_default()
            except Exception:
                font = None

    # Overall header with total only
    y_total, _ = count_working_days_in_year(year, anchor_monday, patterns)
    header_text = f"{year}  WD:{y_total}"
    draw.text((MARGIN, MARGIN), header_text, fill=(0, 0, 0), font=font)

    # Each month block
    for idx in range(12):
        m = idx + 1
        r = idx // COLS
        c = idx % COLS
        x0 = MARGIN + c * (month_w + GRID_GAP)
        y0 = MARGIN + HEADER_H + r * (month_h + GRID_GAP)
        draw_month_block(draw, x0, y0, month_w, month_h, year, m, anchor_monday, today, font, patterns)

    bio = io.BytesIO()
    img.save(bio, format="PNG")
    return bio.getvalue()


def draw_month_block(draw, x0: int, y0: int, W: int, H: int, year: int, month: int,
                     anchor_monday: date, today: date, font, patterns: List[Set[int]]) -> None:
    P = 8
    header_h = 20
    week_hdr_h = 18
    rows, cols = 6, 7

    grid_w = W - 2 * P
    grid_h = H - 2 * P - header_h - week_hdr_h
    cell_w = grid_w / cols
    cell_h = grid_h / rows

    # Outer rect
    draw.rectangle([x0, y0, x0 + W, y0 + H], outline=(200, 200, 200), width=1)

    # Header with month WD
    m_total = count_working_days_in_month(year, month, anchor_monday, patterns)
    try:
        month_name = MONTHS_RU[month - 1]
    except Exception:
        month_name = f"{month:02d}"
    h_text = f"{month_name} {year} WD:{m_total}"
    draw.text((x0 + P, y0 + P), h_text, fill=(0, 0, 0), font=font)

    # Weekday header
    weekdays_ascii = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
    y_week = y0 + P + header_h
    for c in range(cols):
        wd = weekdays_ascii[c]
        draw.text((int(x0 + P + c * cell_w + 2), int(y_week)), wd, fill=(70, 70, 70), font=font)

    # Month grid
    mm = calendar.monthcalendar(year, month)
    while len(mm) < rows:
        mm.append([0] * cols)
    y_grid = y0 + P + header_h + week_hdr_h
    grid_start = monday_of(date(year, month, 1))
    # Prepare holidays for the year
    de_holidays = get_de_holidays(year)

    for r in range(rows):
        for c in range(cols):
            x1 = int(x0 + P + c * cell_w)
            y1 = int(y_grid + r * cell_h)
            x2 = int(x0 + P + (c + 1) * cell_w)
            y2 = int(y_grid + (r + 1) * cell_h)
            day = grid_start + timedelta(days=r * 7 + c)
            in_month = (day.month == month)
            working = is_working_day(day, anchor_monday, patterns)
            if in_month:
                fill = (213, 245, 227) if working else (255, 255, 255)
                if not working and day.weekday() >= 5:
                    fill = (243, 244, 246)
            else:
                fill = (233, 247, 239) if working else (245, 245, 245)
            draw.rectangle([x1, y1, x2, y2], fill=fill, outline=(210, 210, 210))

            # Holiday overlay: highlight only if holiday falls on a working day per schedule
            if in_month and (day in de_holidays) and working:
                hy, hg = (255, 247, 153), (163, 230, 163)
                draw.polygon([(x1, y1), (x2, y1), (x2, y2)], fill=hy)
                draw.polygon([(x1, y1), (x1, y2), (x2, y2)], fill=hg)
                draw.rectangle([x1, y1, x2, y2], outline=(210, 210, 210))
            txt_color = (20, 20, 20) if in_month else (120, 120, 120)
            draw.text((x1 + 3, y1 + 2), f"{day.day}", fill=txt_color, font=font)
            if day == today:
                draw.rectangle([x1 + 1, y1 + 1, x2 - 1, y2 - 1], outline=(220, 0, 0), width=2)


# --------------------------------- Меню -------------------------------------

router = Router()


def menu_text_for_user(user_id: Optional[int]) -> str:
    y = get_selected_year(user_id) if user_id else None
    m = get_selected_month(user_id) if user_id else None
    if y is None or m is None:
        t = date.today()
        y = y or t.year
        m = m or t.month
    return f"Меню: {y}-{m:02d}"


def build_main_menu_kb() -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.button(text="Неделя (задать)", callback_data="OPENWEEK")
    kb.button(text="Выбрать год", callback_data="YEARSEL:OPEN")
    kb.button(text="Выбрать месяц", callback_data="MONSEL:OPEN")
    kb.button(text="Месяц PNG (текущий)", callback_data="CAL:CURR")
    kb.button(text="Год PNG (текущий)", callback_data="YEAR:CURR")
    kb.button(text="Кол-во раб. дней в месяце", callback_data="TXTM:CURR")
    kb.button(text="Кол-во раб. дней в году", callback_data="TXTY:CURR")
    kb.button(text="Обновить меню", callback_data="MENU")
    kb.adjust(3)
    return kb


def build_main_menu_kb_for_user(user_id: int) -> InlineKeyboardBuilder:
    # Меню без шапки-кнопки с датой; дата показывается только в тексте "Меню: YYYY-MM"
    kb = InlineKeyboardBuilder()
    kb.button(text="Неделя (задать)", callback_data="OPENWEEK")
    kb.button(text="Выбрать год", callback_data="YEARSEL:OPEN")
    kb.button(text="Выбрать месяц", callback_data="MONSEL:OPEN")
    kb.adjust(3)
    kb.button(text="Месяц PNG (текущий)", callback_data="CAL:CURR")
    kb.button(text="Год PNG (текущий)", callback_data="YEAR:CURR")
    kb.adjust(2)
    kb.button(text="Кол-во раб. дней в месяце", callback_data="TXTM:CURR")
    kb.button(text="Кол-во раб. дней в году", callback_data="TXTY:CURR")
    kb.adjust(2)
    kb.button(text="Обновить меню", callback_data="MENU")
    kb.adjust(1)
    return kb


RU_WD = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]

def _format_days_label(days: Set[int]) -> str:
    if not days:
        return "—"
    s = sorted(days)
    is_contig = len(s) > 1 and all(s[i] + 1 == s[i + 1] for i in range(len(s) - 1))
    if is_contig:
        return f"{RU_WD[s[0]]}-{RU_WD[s[-1]]}"
    return ", ".join(RU_WD[d] for d in s)

def build_week_choice_kb(user_id: Optional[int] = None) -> InlineKeyboardBuilder:
    patterns = get_user_patterns(user_id) if user_id else WEEK_PATTERNS
    kb = InlineKeyboardBuilder()
    for i in range(CYCLE_WEEKS):
        label = _format_days_label(patterns[i])
        # Callback несёт индекс 0..7 (недели назад),
        # а текст кнопки — читабельное описание.
        kb.button(text=label, callback_data=f"SETWEEK:{i}")
    kb.adjust(4)
    return kb


def build_year_select_kb(year: int) -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"Год: {year}", callback_data="NOOP")
    kb.adjust(1)
    kb.button(text="◀️", callback_data=f"YEARSEL:PREV:{year}")
    kb.button(text="Установить", callback_data=f"YEARSEL:SET:{year}")
    kb.button(text="▶️", callback_data=f"YEARSEL:NEXT:{year}")
    kb.adjust(3)
    kb.button(text="Меню", callback_data="MENU")
    kb.adjust(1)
    return kb


def build_month_select_kb(year: int) -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"Месяц для {year}", callback_data="NOOP")
    kb.adjust(3)
    for i, name in enumerate(MONTHS_RU, start=1):
        kb.button(text=f"{i:02d} {name}", callback_data=f"MONSEL:SET:{i}")
    kb.adjust(3)
    kb.button(text="Меню", callback_data="MENU")
    kb.adjust(1)
    return kb


async def send_menu(target, user_id: Optional[int] = None) -> None:
    if user_id is None:
        try:
            user_id = target.from_user.id
        except Exception:
            user_id = None
    text = menu_text_for_user(user_id)
    # Собираем меню без кнопки выбора недели и с кнопкой изменения графика
    kb = InlineKeyboardBuilder()
    kb.button(text="����� ���", callback_data="YEARSEL:OPEN")
    kb.button(text="����� �����", callback_data="MONSEL:OPEN")
    kb.adjust(3)
    kb.button(text="����� PNG (⥪�騩)", callback_data="CAL:CURR")
    kb.button(text="��� PNG (⥪�騩)", callback_data="YEAR:CURR")
    kb.adjust(2)
    kb.button(text="���-�� ࠡ. ���� � �����", callback_data="TXTM:CURR")
    kb.button(text="���-�� ࠡ. ���� � ����", callback_data="TXTY:CURR")
    kb.adjust(2)
    kb.button(text="�������� ����", callback_data="MENU")
    kb.button(text="Изменить график", callback_data="CHANGE_SCH")
    kb.adjust(1)
    await target.answer(text, reply_markup=kb.as_markup())


# --------------------------------- Хэндлеры ---------------------------------

@router.message(Command("start"))
async def cmd_start(message: Message):
    # Показываем выбор графика с 2 кнопками
    kb = InlineKeyboardBuilder()
    kb.button(text="График по 2 дня", callback_data="SCH:2")
    kb.button(text="График 4 дня подряд", callback_data="SCH:4")
    kb.adjust(1)
    await message.answer("Выберите график:", reply_markup=kb.as_markup())


@router.message(Command("set_week"))
async def cmd_set_week(message: Message):
    parts = (message.text or "").strip().split()
    if len(parts) < 2:
        await send_menu(message)
        return
    try:
        n = int(parts[1])
        if not (1 <= n <= CYCLE_WEEKS):
            raise ValueError
    except Exception:
        await send_menu(message)
        return
    anchor = calc_anchor_from_selected_week(date.today(), n - 1)
    set_user_anchor(message.from_user.id, anchor)
    today = date.today()
    patterns = get_user_patterns(message.from_user.id)
    img_path = save_calendar_image(today.year, today.month, anchor, today, message.from_user.id, patterns)
    await message.answer_photo(FSInputFile(str(img_path)))
    await send_menu(message, user_id=message.from_user.id)


@router.message(Command("calendar"))
async def cmd_calendar(message: Message):
    user_id = message.from_user.id
    anchor = get_user_anchor(user_id)
    if not anchor:
        await send_menu(message)
        return
    # Optional args: /calendar YYYY MM
    year, month = None, None
    parts = (message.text or "").strip().split()
    if len(parts) >= 3:
        try:
            year = int(parts[1]); month = int(parts[2])
            if not (1 <= month <= 12):
                raise ValueError
        except Exception:
            year = month = None
    if year is None:
        sy = get_selected_year(user_id)
        sm = get_selected_month(user_id)
        if sy and sm:
            year, month = sy, sm
        else:
            t = date.today(); year, month = t.year, t.month
    today = date.today()
    patterns = get_user_patterns(user_id)
    img_path = save_calendar_image(year, month, anchor, today, user_id, patterns)
    await message.answer_photo(FSInputFile(str(img_path)))
    await send_menu(message, user_id=message.from_user.id)


@router.message(Command("year"))
async def cmd_year(message: Message):
    user_id = message.from_user.id
    anchor = get_user_anchor(user_id)
    if not anchor:
        await send_menu(message)
        return
    parts = (message.text or "").strip().split()
    if len(parts) >= 2:
        try:
            year = int(parts[1])
        except Exception:
            year = get_selected_year(user_id) or date.today().year
    else:
        year = get_selected_year(user_id) or date.today().year
    patterns = get_user_patterns(user_id)
    data = render_year_image(year, anchor, date.today(), patterns)
    p = IMAGES_DIR / f"year_{user_id}_{year}.png"
    with p.open("wb") as f:
        f.write(data)
    await message.answer_photo(FSInputFile(str(p)))
    await send_menu(message, user_id=message.from_user.id)


@router.message(Command("text_month"))
async def cmd_text_month(message: Message):
    user_id = message.from_user.id
    anchor = get_user_anchor(user_id)
    if not anchor:
        await send_menu(message)
        return
    parts = (message.text or "").strip().split()
    if len(parts) >= 3:
        try:
            year = int(parts[1]); month = int(parts[2])
            if not (1 <= month <= 12):
                raise ValueError
        except Exception:
            sy = get_selected_year(user_id); sm = get_selected_month(user_id)
            if sy and sm:
                year, month = sy, sm
            else:
                t = date.today(); year, month = t.year, t.month
    else:
        sy = get_selected_year(user_id); sm = get_selected_month(user_id)
        if sy and sm:
            year, month = sy, sm
        else:
            t = date.today(); year, month = t.year, t.month
    patterns = get_user_patterns(user_id)
    count = count_working_days_in_month(year, month, anchor, patterns)
    await message.answer(f"Рабочих дней в месяце {year}-{month:02d}: {count}")
    await send_menu(message, user_id=message.from_user.id)


@router.message(Command("text_year"))
async def cmd_text_year(message: Message):
    user_id = message.from_user.id
    anchor = get_user_anchor(user_id)
    if not anchor:
        await send_menu(message)
        return
    parts = (message.text or "").strip().split()
    if len(parts) >= 2:
        try:
            year = int(parts[1])
        except Exception:
            year = get_selected_year(user_id) or date.today().year
    else:
        year = get_selected_year(user_id) or date.today().year
    patterns = get_user_patterns(user_id)
    y_total, _ = count_working_days_in_year(year, anchor, patterns)
    await message.answer(f"Рабочих дней в году {year}: {y_total}")
    await send_menu(message, user_id=message.from_user.id)


# ----------------------------- Колбэки меню --------------------------------

@router.callback_query(F.data == "OPENWEEK")
async def cb_open_week(query: CallbackQuery):
    await query.message.answer("Выберите текущую неделю (0..7):", reply_markup=build_week_choice_kb(user_id=query.from_user.id).as_markup())
    await query.answer()


@router.callback_query(F.data.startswith("SETWEEK:"))
async def cb_set_week(query: CallbackQuery):
    user_id = query.from_user.id
    try:
        selected = int(query.data.split(":", 1)[1])
    except Exception:
        await query.answer("Некорректный выбор", show_alert=True)
        return
    sel = max(0, min(CYCLE_WEEKS - 1, selected))
    anchor = monday_of(date.today()) - timedelta(weeks=sel)
    set_user_anchor(user_id, anchor)
    today = date.today()
    patterns = get_user_patterns(user_id)
    img_path = save_calendar_image(today.year, today.month, anchor, today, user_id, patterns)
    await query.message.answer_photo(FSInputFile(str(img_path)))
    await send_menu_clean(query.message, user_id=query.from_user.id)
    await query.answer("Сохранено")


@router.callback_query(F.data == "MENU")
async def cb_menu(query: CallbackQuery):
    await send_menu_clean(query.message, user_id=query.from_user.id)
    await query.answer()


@router.callback_query(F.data == "YEARSEL:OPEN")
async def cb_yearsel_open(query: CallbackQuery):
    user_id = query.from_user.id
    base_year = get_selected_year(user_id) or date.today().year
    await query.message.answer("Выбор года:", reply_markup=build_year_select_kb(base_year).as_markup())
    await query.answer()


@router.callback_query(F.data.startswith("YEARSEL:"))
async def cb_yearsel_nav_set(query: CallbackQuery):
    parts = query.data.split(":")
    if len(parts) != 3:
        await query.answer()
        return
    _, action, y = parts
    try:
        year = int(y)
    except Exception:
        year = date.today().year
    if action == "PREV":
        year -= 1
        await query.message.edit_reply_markup(reply_markup=build_year_select_kb(year).as_markup())
    elif action == "NEXT":
        year += 1
        await query.message.edit_reply_markup(reply_markup=build_year_select_kb(year).as_markup())
    elif action == "SET":
        set_selected_year(query.from_user.id, year)
        await query.message.answer(f"Год установлен: {year}")
        await send_menu_clean(query.message, user_id=query.from_user.id)
    await query.answer()


@router.callback_query(F.data == "MONSEL:OPEN")
async def cb_monsel_open(query: CallbackQuery):
    user_id = query.from_user.id
    year = get_selected_year(user_id) or date.today().year
    await query.message.answer("Выбор месяца:", reply_markup=build_month_select_kb(year).as_markup())
    await query.answer()


@router.callback_query(F.data.startswith("MONSEL:SET:"))
async def cb_monsel_set(query: CallbackQuery):
    try:
        month = int(query.data.split(":")[2])
        if not (1 <= month <= 12):
            raise ValueError
    except Exception:
        await query.answer("Ошибка выбора месяца", show_alert=True)
        return
    set_selected_month(query.from_user.id, month)
    await query.message.answer(f"Месяц установлен: {month:02d}")
    await send_menu_clean(query.message, user_id=query.from_user.id)
    await query.answer()


@router.callback_query(F.data.startswith("CAL:"))
async def cb_cal(query: CallbackQuery):
    user_id = query.from_user.id
    anchor = get_user_anchor(user_id)
    if not anchor:
        await query.message.answer("Сначала задайте неделю: /set_week N")
        await query.answer()
        return
    today = date.today()
    year = get_selected_year(user_id) or today.year
    month = get_selected_month(user_id) or today.month
    patterns = get_user_patterns(user_id)
    img_path = save_calendar_image(year, month, anchor, today, user_id, patterns)
    await query.message.answer_photo(FSInputFile(str(img_path)))
    await send_menu_clean(query.message, user_id=query.from_user.id)
    await query.answer()


@router.callback_query(F.data.startswith("YEAR:"))
async def cb_year(query: CallbackQuery):
    user_id = query.from_user.id
    anchor = get_user_anchor(user_id)
    if not anchor:
        await query.message.answer("Сначала задайте неделю: /set_week N")
        await query.answer()
        return
    today = date.today()
    year = get_selected_year(user_id) or today.year
    patterns = get_user_patterns(user_id)
    data = render_year_image(year, anchor, today, patterns)
    p = IMAGES_DIR / f"year_{user_id}_{year}.png"
    with p.open("wb") as f:
        f.write(data)
    await query.message.answer_photo(FSInputFile(str(p)))
    await send_menu_clean(query.message, user_id=query.from_user.id)
    await query.answer()


@router.callback_query(F.data.startswith("TXTM:"))
async def cb_txt_month(query: CallbackQuery):
    user_id = query.from_user.id
    anchor = get_user_anchor(user_id)
    if not anchor:
        await query.message.answer("Сначала задайте неделю: /set_week N")
        await query.answer()
        return
    today = date.today()
    y = get_selected_year(user_id) or today.year
    m = get_selected_month(user_id) or today.month
    patterns = get_user_patterns(user_id)
    count = count_working_days_in_month(y, m, anchor, patterns)
    await query.message.answer(f"Рабочих дней в месяце {y}-{m:02d}: {count}")
    await send_menu_clean(query.message, user_id=query.from_user.id)
    await query.answer()


@router.callback_query(F.data.startswith("TXTY:"))
async def cb_txt_year(query: CallbackQuery):
    user_id = query.from_user.id
    anchor = get_user_anchor(user_id)
    if not anchor:
        await query.message.answer("Сначала задайте неделю: /set_week N")
        await query.answer()
        return
    today = date.today()
    y = get_selected_year(user_id) or today.year
    patterns = get_user_patterns(user_id)
    y_total, _ = count_working_days_in_year(y, anchor, patterns)
    await query.message.answer(f"Рабочих дней в году {y}: {y_total}")
    await send_menu_clean(query.message, user_id=query.from_user.id)
    await query.answer()


@router.callback_query(F.data == "NOOP")
async def cb_noop(query: CallbackQuery):
    await query.answer()


# -------------------------------- Запуск ------------------------------------


@router.callback_query(F.data.startswith("SCH:"))
async def cb_select_schedule(query: CallbackQuery):
    user_id = query.from_user.id
    code = (query.data or "").split(":", 1)[-1]
    if code not in (SCHEDULE_TWO, SCHEDULE_FOUR):
        await query.answer("Неизвестный график", show_alert=True)
        return
    set_user_schedule(user_id, code)
    await query.message.answer("Теперь выберите рабочую неделю (1..8):", reply_markup=build_week_choice_kb(user_id=query.from_user.id).as_markup())
    await query.answer()


@router.callback_query(F.data == "CHANGE_SCH")
async def cb_change_schedule(query: CallbackQuery):
    # Reset date selections to today and anchor to current week
    t = date.today()
    try:
        set_selected_year(query.from_user.id, t.year)
        set_selected_month(query.from_user.id, t.month)
        set_user_anchor(query.from_user.id, monday_of(t))
    except Exception:
        pass
    kb = InlineKeyboardBuilder()
    kb.button(text="График по 2 дня", callback_data="SCH:2")
    kb.button(text="График 4 дня подряд", callback_data="SCH:4")
    kb.adjust(1)
    await query.message.answer("Выберите график:", reply_markup=kb.as_markup())
    await query.answer()


def build_main_menu_kb_clean() -> InlineKeyboardBuilder:
    kb = InlineKeyboardBuilder()
    kb.button(text="Выбрать год", callback_data="YEARSEL:OPEN")
    kb.button(text="Выбрать месяц", callback_data="MONSEL:OPEN")
    kb.adjust(2)
    kb.button(text="Календарь PNG (текущий)", callback_data="CAL:CURR")
    kb.button(text="Год PNG (текущий)", callback_data="YEAR:CURR")
    kb.adjust(2)
    kb.button(text="Кол-во раб. дней в месяце", callback_data="TXTM:CURR")
    kb.button(text="Кол-во раб. дней в году", callback_data="TXTY:CURR")
    kb.adjust(2)
    kb.button(text="Обновить меню", callback_data="MENU")
    kb.button(text="Изменить график", callback_data="CHANGE_SCH")
    kb.adjust(2)
    return kb


async def send_menu_clean(target, user_id: Optional[int] = None) -> None:
    if user_id is None:
        try:
            user_id = target.from_user.id  # type: ignore[attr-defined]
        except Exception:
            user_id = None
    y = get_selected_year(user_id) if user_id else None
    m = get_selected_month(user_id) if user_id else None
    if y is None or m is None:
        t = date.today()
        y = y or t.year
        m = m or t.month
    text = f"Меню: {y}-{m:02d}"
    kb = build_main_menu_kb_clean()
    await target.answer(text, reply_markup=kb.as_markup())

# Сделать send_menu синонимом новой функции, чтобы все старые вызовы работали
send_menu = send_menu_clean

# Исправленные русские названия месяцев



async def run_bot() -> None:
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit(
            "Не найден BOT_TOKEN. Создайте .env с BOT_TOKEN=... или экспортируйте переменную окружения."
        )
    bot = Bot(token=token, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    dp.include_router(router)
    print("[bot] Starting polling...", flush=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(run_bot())
    except (KeyboardInterrupt, SystemExit):
        pass
