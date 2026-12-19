"""reltime native tool (Вл 19.12: «внесём тулз прям в форк, не как серверикомпанию»).

Relative-time resolver, канон — tools/reltime_core.py (byte-identical copy of
~/projects/reltime-mcp/core/reltime_core.py, v2 per tz-rtx5090-relative-time-v1 §4.1-4.3;
md5 of the copy is recorded in tests). The external MCP service on .100:8063 stays as-is;
this tool makes the canon available to every session without a network hop.

Actions (one tool, three shapes, mirroring the MCP contract):
- now    -> now_context(now): now_iso/date/weekday/part_of_day/yesterday/tomorrow.
- phrase -> describe(event, now): Russian phrase + alternatives + tense + deltas.
- parse  -> parse_phrase(text, now): free phrase («вчера вечером») -> [start, end) + state.
"""
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from tools.registry import registry
from tools.reltime_core import describe, now_context, parse_dt, parse_phrase

RELTIME_SCHEMA = {
    "name": "reltime",
    "description": (
        "Относит даты и фразы к сейчас по канону reltime_core (не угадывай dates). "
        "action=now: контекст текущего момента; action=phrase: ISO-дата события -> "
        "русская фраза («вчера вечером») с alternatives и tense; action=parse: свободная "
        "фраза («на прошлой неделе») -> интервал [start, end) и state. "
        "Тense: «вчера утром состоится» — ошибка; «вчера утром состоялось» — верно. "
        "00:00-05:59 — ночь СООТВЕТСТВУЮЩЕГО дня, а не вечер предыдущего."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["now", "phrase", "parse"],
                "description": "now | phrase (time=ISO дата события) | parse (time=свободная фраза).",
            },
            "time": {
                "type": "string",
                "description": "ISO-8601 datetime для action=phrase; русская фраза («вчера вечером») для action=parse.",
            },
            "now": {
                "type": "string",
                "description": "Опциональный ISO-8601 «сейчас» (для ретро-проверок); по умолчанию текущее время в tz.",
            },
            "tz": {
                "type": "string",
                "description": "IANA timezone, по умолчанию Europe/Moscow.",
            },
        },
        "required": ["action"],
    },
}


def _reltime(action: str, time: str = "", now: str = "", tz: str = "Europe/Moscow") -> str:
    zone = ZoneInfo(tz)
    now_dt = parse_dt(now, tz) if now else datetime.now(zone)
    if action == "now":
        out = now_context(now_dt)
    elif action == "phrase":
        if not time:
            return json.dumps({"error": "action=phrase требует time (ISO-8601)"}, ensure_ascii=False)
        out = describe(parse_dt(time, tz), now_dt)
    elif action == "parse":
        if not time:
            return json.dumps({"error": "action=parse требует time (свободная фраза)"}, ensure_ascii=False)
        try:
            out = parse_phrase(time, now_dt)
        except ValueError as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False)
    else:
        return json.dumps({"error": f"unknown action: {action}"}, ensure_ascii=False)
    return json.dumps(out, ensure_ascii=False)


registry.register(
    name="reltime", toolset="time", schema=RELTIME_SCHEMA,
    handler=lambda args, **kw: _reltime(
        args.get("action", ""), time=args.get("time", ""), now=args.get("now", ""),
        tz=args.get("tz", "Europe/Moscow")),
    emoji="🕰",
)