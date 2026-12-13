"""Gift moments a merch shop plans around, with the lead time print-on-demand and 3D printing need.

Fixed dates, rule-based dates (Mother's Day, Thanksgiving, Easter ...) and a table of moon-calendar dates
(Lunar New Year, Ramadan, the Eids, Diwali) for 2026-2030 — those can shift by a day with the moon sighting,
which is fine for planning weeks ahead.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta


@dataclass(frozen=True)
class Moment:
    day: date
    name: str
    gifts: str           # what sells for it

    def line(self, today: date, lead_days: int) -> str:
        days = (self.day - today).days
        order_by = self.day - timedelta(days=lead_days)
        when = "today" if days == 0 else f"in {days} days"
        rush = "; too close for made-to-order shipping (digital files / local delivery only)" \
            if order_by < today else f"; buyers order by {order_by:%b %d}"
        return f"{self.name} — {self.day:%a %b %d}, {when}{rush}: {self.gifts}"


FIXED = (
    ((1, 1), "New Year", "resolution / new-year tees, desk signs"),
    ((2, 12), "Darwin Day", "evolution and science humour tees"),
    ((2, 14), "Valentine's Day", "couple tees, name keychains, heart ornaments"),
    ((3, 8), "International Women's Day", "women-in-science tees"),
    ((3, 14), "Pi Day", "math puns, pi tees, geek gifts"),
    ((3, 17), "St Patrick's Day", "green tees, lucky charms (no brand names)"),
    ((4, 22), "Earth Day", "planet / nature tees, recycled-PLA prints"),
    ((6, 8), "World Oceans Day", "ocean / sea-creature tees"),
    ((6, 30), "Asteroid Day", "space tees"),
    ((7, 20), "Moon Landing anniversary", "moon / space tees"),
    ((8, 15), "Back to school", "teacher tees, desk name plates, keychains for bags"),
    ((9, 13), "Programmers' Day (approx.)", "developer humour tees, desk signs"),
    ((10, 31), "Halloween", "spooky tees, glow-in-the-dark prints"),
    ((11, 10), "World Science Day", "science tees"),
    ((11, 11), "Singles' Day", "self-gift tees and desk accessories"),
    ((12, 25), "Christmas", "personalised ornaments, name keychains, family tees"),
    ((12, 31), "New Year's Eve", "party tees, year ornaments"),
)

# Moon-calendar moments (approximate, by year).
MOON = {
    "Lunar New Year": ({2026: (2, 17), 2027: (2, 6), 2028: (1, 26), 2029: (2, 13), 2030: (2, 3)},
                       "zodiac-animal tees, red-and-gold ornaments"),
    "Ramadan begins": ({2026: (2, 18), 2027: (2, 8), 2028: (1, 28), 2029: (1, 16), 2030: (1, 6)},
                       "crescent-moon decor, lanterns, calligraphy-style name signs"),
    "Eid al-Fitr": ({2026: (3, 20), 2027: (3, 10), 2028: (2, 27), 2029: (2, 14), 2030: (2, 5)},
                    "Eid gifts: personalised name plates, family tees, decor"),
    "Eid al-Adha": ({2026: (5, 27), 2027: (5, 17), 2028: (5, 5), 2029: (4, 24), 2030: (4, 13)},
                    "Eid gifts and decor"),
    "Diwali": ({2026: (11, 8), 2027: (10, 29), 2028: (10, 17), 2029: (11, 5), 2030: (10, 26)},
               "festival-of-lights decor, diya holders, family tees"),
}


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """n-th (1-based) weekday (Mon=0) of a month; n=-1 for the last one."""
    if n > 0:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    last = (date(year, month + 1, 1) if month < 12 else date(year + 1, 1, 1)) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _easter(year: int) -> date:
    """Western Easter (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(year, month, day + 1)


def moments(year: int) -> list[Moment]:
    out = [Moment(date(year, m, d), name, gifts) for (m, d), name, gifts in FIXED]
    thanksgiving = _nth_weekday(year, 11, 3, 4)
    out += [
        Moment(_nth_weekday(year, 5, 6, 2), "Mother's Day (US)", "mom tees, personalised name plates, vases"),
        Moment(_nth_weekday(year, 6, 6, 3), "Father's Day (US)", "dad-joke tees, desk signs, phone stands"),
        Moment(_nth_weekday(year, 5, 1, 1), "Teacher Appreciation Day (US)", "teacher tees, desk name plates"),
        Moment(_nth_weekday(year, 5, 4, 1), "Space Day", "planet / rocket tees, moon ornaments"),
        Moment(date(year, 6, 1), "Graduation season", "class-of tees, name plates"),
        Moment(thanksgiving, "Thanksgiving (US)", "family tees, autumn decor"),
        Moment(thanksgiving + timedelta(days=1), "Black Friday", "bundle deals on best sellers"),
        Moment(thanksgiving + timedelta(days=4), "Cyber Monday", "online-only deals"),
        Moment(_easter(year), "Easter", "spring decor, kids' name tags"),
    ]
    for name, (days, gifts) in MOON.items():
        if year in days:
            out.append(Moment(date(year, *days[year]), name, gifts))
    return sorted(out, key=lambda m: m.day)


def upcoming(today: date, within_days: int = 75) -> list[Moment]:
    """Moments from today to `within_days` ahead, soonest first."""
    end = today + timedelta(days=within_days)
    found = [m for year in range(today.year, end.year + 1) for m in moments(year)]
    return [m for m in found if today <= m.day <= end]


def lines(today: date, lead_days: int = 14, within_days: int = 75) -> list[str]:
    return [m.line(today, lead_days) for m in upcoming(today, within_days)]
