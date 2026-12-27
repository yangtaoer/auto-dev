//! Native menu and calendar models. All selection indices refer to the original
//! unfiltered list, including when two projects have identical display names.
use crate::{
    CalendarCell, CalendarPage, Desk, Pickers,
    view::{model, strings},
};
use chrono::{Datelike, Days, Duration, NaiveDate, Utc};
use slint::{ComponentHandle, Model};

pub fn today() -> NaiveDate {
    (Utc::now() + Duration::hours(8)).date_naive()
}
fn parse(text: &str) -> Option<NaiveDate> {
    let day = if text.len() == 7 {
        format!("{text}-01")
    } else {
        text.to_owned()
    };
    NaiveDate::parse_from_str(&day, "%Y-%m-%d")
        .ok()
        .filter(|d| (1..=9999).contains(&d.year()))
}
fn page(raw: &str, limit: &str, now: NaiveDate) -> CalendarPage {
    let anchor = parse(raw).unwrap_or(now);
    let start = anchor.with_day(1).unwrap();
    let first = start
        .checked_sub_days(Days::new(start.weekday().num_days_from_monday().into()))
        .unwrap();
    let max = parse(limit);
    let enabled =
        |date: NaiveDate| (1..=9999).contains(&date.year()) && max.is_none_or(|end| date <= end);
    let days = (0..42)
        .map(|n| {
            let d = first + Duration::days(n);
            CalendarCell {
                label: d.day().to_string().into(),
                value: d.to_string().into(),
                muted: d.month() != anchor.month(),
                today: d == now,
                enabled: enabled(d),
            }
        })
        .collect();
    let months = (1..=12)
        .map(|m| {
            let d = start.with_month(m).unwrap();
            CalendarCell {
                label: format!("{m} 月").into(),
                value: d.format("%Y-%m").to_string().into(),
                muted: false,
                today: now.year() == d.year() && now.month() == m,
                enabled: enabled(d),
            }
        })
        .collect();
    CalendarPage {
        year: anchor.year(),
        month: anchor.month() as i32,
        days: model(days),
        months: model(months),
        next_month: enabled((start + Duration::days(32)).with_day(1).unwrap()),
        next_year: anchor.year() < 9999 && max.is_none_or(|d| d.year() > anchor.year()),
    }
}
fn shift(raw: &str, amount: i32, month: bool, limit: &str, now: NaiveDate) -> String {
    let date = parse(raw).unwrap_or(now);
    let target = if month {
        let key = (date.year() * 12 + date.month0() as i32 + amount).clamp(12, 119_999);
        let new_month = NaiveDate::from_ymd_opt(key / 12, (key % 12 + 1) as u32, 1).unwrap();
        (1..=date.day())
            .rev()
            .find_map(|n| new_month.with_day(n))
            .unwrap()
    } else {
        date + Duration::days(amount.into())
    };
    let lower = NaiveDate::from_ymd_opt(1, 1, 1).unwrap();
    let upper = parse(limit).unwrap_or_else(|| NaiveDate::from_ymd_opt(9999, 12, 31).unwrap());
    target.clamp(lower, upper).to_string()
}
fn shortcut(n: i32, now: NaiveDate) -> [String; 2] {
    let first = now.with_day(1).unwrap();
    let (begin, end) = match n {
        0 => (now, now),
        1 => (now - Duration::days(6), now),
        2 => (first, now),
        3 => {
            let end = first.pred_opt().unwrap();
            (end.with_day(1).unwrap(), end)
        }
        _ => return [String::new(), String::new()],
    };
    [begin.to_string(), end.to_string()]
}
fn matched(items: impl Iterator<Item = slint::SharedString>, q: &str) -> Vec<i32> {
    let q = q.to_lowercase();
    let parts = q.split_whitespace().collect::<Vec<_>>();
    items
        .enumerate()
        .filter_map(|(i, label)| {
            let value = label.to_lowercase();
            parts.iter().all(|p| value.contains(p)).then_some(i as i32)
        })
        .collect()
}
pub fn bind(ui: &Desk) {
    let p = ui.global::<Pickers>();
    p.on_filter_indices(|items, q| model(matched(items.iter(), &q)));
    p.on_calendar(|raw, limit| page(&raw, &limit, today()));
    p.on_shift(|raw, amount, month, limit| shift(&raw, amount, month, &limit, today()).into());
    p.on_dates(|n| strings(shortcut(n, today()).into_iter()));
    p.on_month_key(|raw| {
        parse(&raw)
            .unwrap_or_else(today)
            .format("%Y-%m")
            .to_string()
            .into()
    });
    p.set_times(strings(
        (0..96).map(|i| format!("{:02}:{:02}", i / 4, i % 4 * 15)),
    ));
    p.on_time_slot(|text| {
        chrono::NaiveTime::parse_from_str(&text, "%H:%M")
            .map(|t| {
                use chrono::Timelike;
                if t.minute() % 15 == 0 {
                    (t.hour() * 4 + t.minute() / 15) as i32
                } else {
                    -1
                }
            })
            .unwrap_or(-1)
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn filter_preserves_indices_and_supports_mixed_terms() {
        let data = ["项目 A1", "成都 A1", "成都 B2", "成都 A1"].map(slint::SharedString::from);
        assert_eq!(matched(data.iter().cloned(), " a1  成都 "), [1, 3]);
        assert_eq!(matched(data.iter().cloned(), "  "), [0, 1, 2, 3]);
        assert!(matched(data.into_iter(), "无结果").is_empty());
    }
    #[test]
    fn day_grid_is_monday_first_and_respects_report_ceiling() {
        let now = parse("2024-02-29").unwrap();
        let cal = page("2024-02-12", "2024-02-29", now);
        assert_eq!(cal.days.row_count(), 42);
        assert_eq!(cal.days.row_data(0).unwrap().value, "2024-01-29");
        assert!(cal.days.row_data(31).unwrap().today);
        assert!(!cal.days.row_data(32).unwrap().enabled);
        assert!(!cal.next_month && !cal.next_year);
        assert!(!cal.months.row_data(2).unwrap().enabled);
        assert_eq!(
            page("2024-01", "", now).days.row_data(0).unwrap().label,
            "1"
        );
    }
    #[test]
    fn shortcuts_and_keyboard_cross_year_and_leap_boundaries() {
        let now = parse("2025-01-01").unwrap();
        assert_eq!(shortcut(1, now), ["2024-12-26", "2025-01-01"]);
        assert_eq!(shortcut(3, now), ["2024-12-01", "2024-12-31"]);
        assert_eq!(shift("2024-01-31", 1, true, "", now), "2024-02-29");
        assert_eq!(shift("2024-02-29", 12, true, "", now), "2025-02-28");
        assert_eq!(
            shift("2024-12-31", 7, false, "2025-01-01", now),
            "2025-01-01"
        );
        assert_eq!(shift("", -1, false, "", now), "2024-12-31");
        assert!(parse("2025-02-29").is_none());
    }
}
