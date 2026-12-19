# reltime_core v2 (fixed per tz-rtx5090-relative-time-v1 §4.1-4.3)
# Канон: копия reltime_core.py из /home/qwen/.hermes-dev/cache/scratch/ (md5 9d5dfea1adf40ff0a22c9fa6775c7e70)
# исправлена в рабочем дереве задачи ~/projects/reltime-mcp/core/ (чужое дерево не правим).
#
# Исправления v2:
#  4.1 delta считается от КАЛЕНДАРНЫХ суток; реальные секунды вынесены в wallclock_delta.
#  4.2 ночная归属: hour<6 получает обязательную альтернативу:
#      dd>0 -> «после полуночи», dd=-1 -> «прошлой ночью», dd=-2 -> «позапрошлой ночью».
#  4.3 resolve_phrase: end для вечерних частей суток = 23:59 того же дня (было T00:00 след. суток).
#  4.3b (найдено при разборе) parse_phrase: «послезавтра» матчилось как «завтра» —
#      поиск слова дня отсортирован по убыванию длины.
#  4.4 глагольный пример — статикой в description инструмента (см. TOOL_DESCRIPTION), не в ядре.
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

DAY_WORD = {-2: "позавчера", -1: "вчера", 0: "сегодня", 1: "завтра", 2: "послезавтра"}
WD_ACC = ["в понедельник", "во вторник", "в среду", "в четверг",
          "в пятницу", "в субботу", "в воскресенье"]
WD_NOM = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
              "августа", "сентября", "октября", "ноября", "декабря"]
# границы частей суток: [start, end)
PARTS = {"ночью": (0, 6), "утром": (6, 12), "днём": (12, 18), "вечером": (18, 24)}

# §4.4: статичный текст в description инструмента (байтово-стабилен, в кэш не лезет).
TOOL_DESCRIPTION = (
    "Относит даты к сейчас. Считай строго от now_context, не угадывай. "
    "Tense: «вчера утром состоится» — ошибка; «вчера утром состоялось» — верно. "
    "00:00-05:59 — ночь СООТВЕТСТВУЮЩЕГО дня, а не вечер предыдущего."
)


def plural(n, forms):
    n = abs(n)
    if 11 <= n % 100 <= 14:
        return forms[2]
    r = n % 10
    return forms[0] if r == 1 else forms[1] if 2 <= r <= 4 else forms[2]


def part_of_day(h):
    for name, (a, b) in PARTS.items():
        if a <= h < b:
            return name


def human_delta(seconds):
    """Реальные секунды (wallclock). В v2 — только для поля wallclock_delta."""
    past = seconds < 0
    s = abs(int(seconds))
    if s < 60:
        return "только что" if past else "прямо сейчас"
    m = s // 60
    if m < 60:
        t = f"{m} {plural(m, ('минуту', 'минуты', 'минут'))}"
    elif s < 86400:
        h, mm = divmod(m, 60)
        t = f"{h} {plural(h, ('час', 'часа', 'часов'))}"
        if mm:
            t += f" {mm} {plural(mm, ('минуту', 'минуты', 'минут'))}"
    else:
        d = s // 86400
        t = f"{d} {plural(d, ('день', 'дня', 'дней'))}"
    return f"{t} назад" if past else f"через {t}"


def calendar_delta(event, now):
    """§4.1: дельта от календарных суток; согласована с phrase при любом |dd|."""
    dd = (event.date() - now.date()).days
    if dd == 0:
        return human_delta((event - now).total_seconds())
    unit = plural(abs(dd), ("день", "дня", "дней"))
    return f"{abs(dd)} {unit} назад" if dd < 0 else f"через {abs(dd)} {unit}"


def _week_rel(e, n):
    mon = lambda d: d - timedelta(days=d.weekday())
    w = (mon(e.date()) - mon(n.date())).days // 7
    return {-1: "на прошлой неделе", 0: "на этой неделе", 1: "на следующей неделе"}.get(w)


def _month_rel(e, n):
    m = (e.year - n.year) * 12 + e.month - n.month
    return {-1: "в прошлом месяце", 0: "в этом месяце", 1: "в следующем месяце"}.get(m)


def parse_dt(s, tz):
    d = datetime.fromisoformat(s)
    z = ZoneInfo(tz)
    return d.replace(tzinfo=z) if d.tzinfo is None else d.astimezone(z)


def describe(event, now):
    dd = (event.date() - now.date()).days
    part = part_of_day(event.hour)
    past = event < now
    hhmm = event.strftime("%H:%M")
    notes, alts = [], []
    date_h = f"{event.day} {MONTHS_GEN[event.month - 1]}"
    if event.year != now.year:
        date_h += f" {event.year} г."
    if dd in DAY_WORD:
        w = DAY_WORD[dd]
        phrase = f"{w} {part}"
        alts = [f"{w} в {hhmm}", f"{w} {part} (около {hhmm})"]
        if event.hour >= 22:
            alts.append(f"{w} поздно вечером")
        if event.hour < 6:
            # §4.2: обязательная альтернатива, а не только запрет.
            if dd > 0:
                alts.append("после полуночи")
            elif dd == -1:
                alts.append("прошлой ночью")
            elif dd == -2:
                alts.append("позапрошлой ночью")
            notes.append(f"{hhmm} — это ночь, а не вечер предыдущего дня. "
                         f"Нельзя говорить «{DAY_WORD.get(dd-1, '')} вечером».")
        if dd == 0 and not past:
            notes.append("Событие ещё не наступило: используй будущее время.")
        if dd == 0 and past:
            notes.append("Событие уже прошло: используй прошедшее время.")
    else:
        n = abs(dd)
        unit = plural(n, ("день", "дня", "дней"))
        wd = f"{WD_ACC[event.weekday()]} {part}"
        phrase = f"{n} {unit} назад ({wd})" if dd < 0 else f"через {n} {unit} ({wd})"
        alts = [date_h, f"{date_h} в {hhmm}"]
        if abs(dd) >= 7:
            phrase = f"{n} {unit} назад ({date_h})" if dd < 0 else f"через {n} {unit} ({date_h})"
    return {
        "phrase": phrase,
        "alternatives": alts,
        "tense": "past" if past else "future",
        "delta": calendar_delta(event, now),          # §4.1 calendar
        "wallclock_delta": human_delta((event - now).total_seconds()),  # §4.1 real seconds
        "day_offset": dd,
        "part_of_day": part,
        "time": hhmm,
        "date": date_h,
        "weekday": WD_NOM[event.weekday()],
        "week_relation": _week_rel(event, now),
        "month_relation": _month_rel(event, now),
        "notes": notes,
        "event_iso": event.isoformat(timespec="minutes"),
        "now_iso": now.isoformat(timespec="minutes"),
    }


def now_context(now):
    return {
        "now_iso": now.isoformat(timespec="minutes"),
        "date": f"{now.day} {MONTHS_GEN[now.month - 1]} {now.year}",
        "weekday": WD_NOM[now.weekday()],
        "part_of_day": part_of_day(now.hour),
        "tz": str(now.tzinfo),
        "yesterday": (now - timedelta(days=1)).date().isoformat(),
        "tomorrow": (now + timedelta(days=1)).date().isoformat(),
    }


def parse_phrase(text, now):
    """«вчера вечером» -> интервал [start, end)."""
    t = text.lower().replace("ё", "е")
    # §4.3b: длинные слова дня раньше коротких («послезавтра» не «завтра»).
    day = next((k for k, v in sorted(DAY_WORD.items(), key=lambda kv: -len(kv[1]))
                if v in t), None)
    if day is None:
        raise ValueError("Не найдено слово дня: вчера/сегодня/завтра/позавчера/послезавтра")
    base = (now + timedelta(days=day)).replace(hour=0, minute=0, second=0, microsecond=0)
    part = next((p for p in PARTS if p.replace("ё", "е") in t or (p == "днём" and "днем" in t)), None)
    a, b = PARTS[part] if part else (0, 24)
    start, end = base + timedelta(hours=a), base + timedelta(hours=b)
    if part == "вечером":
        # §4.3: end вечерних частей — 23:59 того же дня, не T00:00 следующих суток.
        end = base + timedelta(hours=23, minutes=59)
    state = "past" if end <= now else "future" if start > now else "ongoing"
    return {"start": start.isoformat(timespec="minutes"),
            "end": end.isoformat(timespec="minutes"), "state": state}
