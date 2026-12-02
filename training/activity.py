from calendar import monthrange
from datetime import date, datetime, time, timedelta

from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.utils.dateparse import parse_date


PERIODS = ((3, "近 3 月"), (6, "近半年"), (12, "近 1 年"))
DEFAULT_PERIOD = PERIODS[-1][0]
ONE_DAY = timedelta(days=1)


def period_start(today, months):
    year, month_index = divmod(today.year * 12 + today.month - 1 - months, 12)
    month = month_index + 1
    return date(year, month, min(today.day, monthrange(year, month)[1])) + ONE_DAY


def activity_date(value, today):
    try:
        day = parse_date(value)
    except ValueError:
        return today
    if day and day.isoformat() == value and period_start(today, DEFAULT_PERIOD) <= day <= today:
        return day
    return today


def local_midnight(day, tz):
    return datetime.combine(day, time.min, tz)


def activity_heatmap(records, today, tz, selected_period, selected_date):
    starts = {months: period_start(today, months) for months, _ in PERIODS}
    timestamps = {months: local_midnight(day, tz) for months, day in starts.items()}
    dated = records.filter(
        submitted_at__gte=timestamps[DEFAULT_PERIOD],
        submitted_at__lt=local_midnight(today + ONE_DAY, tz),
    )
    accepted = Q(verdict="AC")
    daily = {
        day: (solved, archived)
        for day, solved, archived in dated.order_by().annotate(day=TruncDate("submitted_at", tzinfo=tz))
        .values("day").annotate(
            solved=Count("canonical_problem", filter=accepted, distinct=True),
            archived=Count("pk"),
        ).values_list("day", "solved", "archived")
    }
    totals = dated.aggregate(**{
        f"solved_{months}": Count(
            "canonical_problem", filter=accepted & Q(submitted_at__gte=start), distinct=True,
        )
        for months, start in timestamps.items()
    })

    annual_start = starts[DEFAULT_PERIOD]
    cells = [None] * annual_start.weekday()
    for offset in range((today - annual_start).days + 1):
        day = annual_start + timedelta(days=offset)
        solved, archived = daily.get(day, (0, 0))
        cells.append({
            "date": day, "solved": solved, "archived": archived,
            "level": sum(solved >= threshold for threshold in (1, 2, 4, 8)),
        })
    cells.extend([None] * (6 - today.weekday()))
    weeks = []
    for offset in range(0, len(cells), 7):
        week = cells[offset:offset + 7]
        month = next((cell["date"].month for cell in week if cell and cell["date"].day == 1), None)
        weeks.append({"month": month, "days": week})

    first_monday = annual_start - timedelta(days=annual_start.weekday())
    periods = {}
    for months, label in PERIODS:
        start = starts[months]
        first_week = (start - first_monday).days // 7
        first_month = weeks[first_week]["month"]
        if first_month is None and start.day <= 21:
            first_month = start.month
        periods[months] = {
            "months": months, "label": label, "start": start, "first_week": first_week,
            "week_count": len(weeks) - first_week, "first_month": first_month,
            "solved": totals[f"solved_{months}"],
            "archived": sum(archived for day, (_, archived) in daily.items() if day >= start),
        }
    selected = periods[selected_period]
    return {
        "weeks": weeks, "periods": list(periods.values()), "selected": selected,
        "focus_date": selected_date if selected_date >= selected["start"] else today,
    }
