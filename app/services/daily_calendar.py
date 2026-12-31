"""China working calendar. Store explicit annual announcements, never guess missing years."""

from datetime import date, datetime, time, timedelta, timezone

CN = timezone(timedelta(hours=8))
CALENDARS = {
    # State Council notices, including the complete holiday breaks.
    # https://www.forestry.gov.cn/c/www/szxx/594663.jhtml
    2025: (
        "0101 0128-0204 0404-0406 0501-0505 0531-0602 1001-1008",
        "0126 0208 0427 0928 1011",
    ),
    # https://www.beijing.gov.cn/zhengce/zhengcefagui/202511/t20251104_4258873.html
    2026: (
        "0101-0103 0215-0223 0404-0406 0501-0505 0619-0621 0925-0927 1001-1007",
        "0104 0214 0228 0509 0920 1010",
    ),
    # https://www.shyp.gov.cn/shypq/xwzx-gwyxx/20261123/517288.html
    2027: (
        "0101-0103 0205-0213 0403-0405 0501-0505 0609 0915 1001-1007",
        "0131 0214 0508 0926 1009",
    ),
}


def today():
    return datetime.now(CN).date()


def work_period(day, hours):
    """The one-hour break extends the time window, not the reported hours."""
    start = datetime.combine(date.fromisoformat(day), time(8, 30), tzinfo=CN)
    finish = start + timedelta(hours=hours + 1)
    end = finish.strftime("%H:%M:%S" if finish.second else "%H:%M")
    if finish.date() != start.date():
        end = "次日 " + end
    return start, finish, f"{start:%H:%M}–{end}"


def skip_reason(day: date, config: dict) -> str:
    periods, makeup = CALENDARS.get(day.year, ("", ""))
    if not periods and (config["skip_holidays"] or config["makeup"]):
        return "日历待核对"
    key = day.strftime("%m%d")
    if config["skip_holidays"] and any(p[:4] <= key <= p[-4:] for p in periods.split()):
        return "节假日"
    if day.weekday() >= 5 and config["skip_weekends"]:
        if not config["makeup"] or key not in makeup.split():
            return "周末"
    return ""


def upcoming(config: dict, already_ran=False):
    now = datetime.now(CN)
    days, next_run = [], ""
    for i in range(32):
        day = now.date() + timedelta(days=i)
        reason = skip_reason(day, config)
        if i < 4:
            days.append({"day": day.isoformat(), "skip": reason})
        if (
            not next_run
            and not reason
            and (i or (not already_ran and config["time"] > now.strftime("%H:%M")))
        ):
            next_run = f"{day.isoformat()} {config['time']}"
        if i >= 3 and next_run:
            break
    return {"days": days, "next": next_run}
