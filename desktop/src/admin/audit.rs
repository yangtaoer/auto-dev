use crate::view::*;
use serde_json::Value;

#[derive(Default, Clone)]
struct Scope {
    day: String,
    q: String,
    actor: String,
    kind: String,
    target: String,
    focus: bool,
    before: String,
}

pub fn audit() -> Page {
    timeline(Scope::default())
}

fn timeline(filter: Scope) -> Page {
    let path = query(
        "/api/admin/audit",
        &[
            ("day", filter.day.clone()),
            ("q", filter.q.clone()),
            ("actor_id", filter.actor.clone()),
            ("target_type", filter.kind.clone()),
            ("target_id", filter.target.clone()),
            (
                "mode",
                if filter.focus {
                    "focus".into()
                } else {
                    String::new()
                },
            ),
            ("before", filter.before.clone()),
        ],
    );
    Page::new("审计日志", path, move |data, _| {
        let day = s(data, "day");
        let mut p = Panel::new(
            if filter.focus {
                "重点操作"
            } else if !filter.target.is_empty() {
                "对象追踪"
            } else {
                "人员轨迹"
            },
            format!(
                "{day}   ·   共 {} 条   ·   选择操作查看详情",
                s(data, "total")
            ),
        );
        p.btn("全部人员", audit().go());
        p.btn(
            "重点操作",
            timeline(Scope {
                focus: true,
                day: day.clone(),
                ..Default::default()
            })
            .go(),
        );
        p.btn(
            "定位记录",
            form(
                "定位记录",
                "按人员、对象编号或操作内容查找",
                "查看轨迹",
                vec![
                    field("day", "日期（年-月-日）", &day),
                    field("q", "关键词", &filter.q),
                ],
                |f| {
                    Ok(timeline(Scope {
                        day: f.string("day"),
                        q: f.string("q"),
                        ..Default::default()
                    })
                    .go())
                },
            ),
        );
        let cursor = s(data, "next");
        if !cursor.is_empty() {
            p.btn(
                "更早记录",
                timeline(Scope {
                    before: cursor,
                    day: day.clone(),
                    ..filter.clone()
                })
                .go(),
            );
        }
        p.empty = "该范围内暂无操作记录".into();
        for e in arr(data, "items") {
            let code = s(e, "result");
            p.item(
                row(
                    format!("{}   {}", s(e, "actor"), s(e, "title")),
                    line(["module", "subject", "client"].map(|k| s(e, k))),
                )
                .stamp(s(e, "time"))
                .badge(
                    s(e, "result_text"),
                    match code.as_str() {
                        "failed" | "denied" => 2,
                        "ok" => 1,
                        _ => 0,
                    },
                )
                .note(first(e, &["effect", "reason", "summary"])),
                evidence(e, &day).go(),
            );
        }
        p
    })
}

fn evidence(event: &Value, date: &str) -> Page {
    let day = date.to_owned();
    let path = format!("/api/admin/audit/{}", s(event, "id"));
    Page::new("操作证据", path, move |data, _| {
        let e = &data["item"];
        let mut p = Panel::new(
            s(e, "title"),
            format!(
                "{}    {}    {}",
                s(e, "actor"),
                s(e, "at"),
                s(e, "result_text")
            ),
        );
        let actor = s(e, "actor_id");
        if !actor.is_empty() {
            p.btn(
                "个人轨迹",
                timeline(Scope {
                    day: day.clone(),
                    actor,
                    ..Default::default()
                })
                .go(),
            );
        }
        if !s(e, "target_id").is_empty() {
            p.btn(
                "对象追踪",
                timeline(Scope {
                    day: day.clone(),
                    kind: s(e, "target_type"),
                    target: s(e, "target_id"),
                    ..Default::default()
                })
                .go(),
            );
        }
        p.show(
            e,
            &[
                ("module", "模块"),
                ("subject", "操作对象"),
                ("reason", "原因"),
                ("effect", "连带影响"),
            ],
        );
        for change in arr(e, "changes") {
            p.block(
                s(change, "label"),
                format!("{}  →  {}", s(change, "before"), s(change, "after")),
            );
        }
        p.show(
            e,
            &[
                ("client", "来源端"),
                ("ip", "来源地址"),
                ("route", "接口"),
                ("id", "记录编号"),
            ],
        );
        p
    })
}
