use crate::{Desk, Stat, storage::Session, view::*};
use serde_json::Value;
pub fn feature(name: &str) -> &'static str {
    match name {
        "任务总览" => "dashboard",
        "交付记录" => "requests",
        "系统发版" | "发版详情" => "system-releases",
        "需求助手" | "需求草稿" => "requirements",
        "需求审阅" | "审阅草稿" => "story-review",
        "每日填报" | "填报历史" => "daily",
        "系统问答" | "项目会话" => "project-qa",
        "问答审阅" => "qa-review",
        "自主项目" | "项目信息" => "projects",
        "项目经验" | "经验详情" => "experiences",
        "账号管理" => "users",
        "研发设置" => "models",
        "统计看板" => "analytics",
        "创意工坊" | "主题排行" | "作品详情" => "workshop",
        "主题外观" => "wallpaper",
        "Skills 共享" => "skills",
        "任务详情" | "实时输出" | "任务追问" | "验收反馈" | "识别项目" => {
            "tasks"
        }
        _ => "",
    }
}
pub fn metrics(ui: &Desk, v: &Value, admin: bool) {
    let stats = &v["stats"];
    if !stats.is_object() {
        return;
    }
    let mut entries = vec![];
    let mut add = |key: &str, label: &str, tone: i32| {
        entries.push(Stat {
            label: label.into(),
            value: stats[key].as_u64().unwrap_or_default().to_string().into(),
            tone,
        })
    };
    if admin {
        add("today_total", "今日任务", 0);
    }
    add("success", "累计完成", 1);
    add("executing", "运行中", 0);
    add("waiting_merge", "待合并", 3);
    ui.set_totals(model(entries));
    if !admin {
        ui.set_capacity("".into());
        ui.set_capacity_detail("".into());
        return;
    }
    let online = arr(v, "runners")
        .iter()
        .filter(|r| yes(&r["devcore_usage"], "available"))
        .max_by_key(|r| yes(r, "online"));
    if let Some(r) = online {
        let usage = &r["devcore_usage"];
        let primary = &usage["primary"];
        let percent = primary["remaining_percent"]
            .as_f64()
            .or_else(|| primary["used_percent"].as_f64().map(|f| 100. - f));
        let remaining = percent
            .map(|v| format!("{}%", v.clamp(0., 100.)))
            .unwrap_or("—".into());
        let reset = primary["resets_at"]
            .as_i64()
            .and_then(|v| chrono::DateTime::from_timestamp(v, 0))
            .map(|d| {
                d.with_timezone(&chrono::Local)
                    .format("%m-%d %H:%M")
                    .to_string()
            })
            .unwrap_or_else(|| "—".into());
        let credits = &usage["credits"];
        let balance = if yes(credits, "unlimited") {
            "无限".to_owned()
        } else {
            s(credits, "balance")
        };
        ui.set_capacity(remaining.clone().into());
        ui.set_capacity_detail(format!("套餐    {}\n套餐剩余    {remaining}\n执行器    {}\n周期重置    {reset}\n额外余额    {}\n更新于    {}",s(usage,"plan_type").to_uppercase(),s(r,"runner_id"),if balance.is_empty(){"0"}else{&balance},when(usage)).into());
    } else {
        ui.set_capacity("—".into());
        ui.set_capacity_detail("暂未获得套餐信息，执行器上线后自动同步。".into());
    }
}
pub fn flags(ui: &Desk, user: &Session) {
    ui.set_may_submit(user.can("submit"));
    ui.set_may_records(user.can("requests"));
    ui.set_may_story(user.can("requirements"));
    ui.set_may_projects(user.can("projects"));
    ui.set_may_theme(user.can("wallpaper"));
    ui.set_is_admin(user.admin);
}
pub fn permissions(users: &Value, actor: &Session) -> Cmd {
    let choices: Choices = arr(users, "users")
        .iter()
        .filter(|u| u["id"] != actor.id)
        .map(|u| {
            (
                s(u, "id"),
                line([
                    s(u, "display_name"),
                    s(u, "username"),
                    if u["role"] == "admin" {
                        "管理员".into()
                    } else {
                        "项目经理".into()
                    },
                ]),
            )
        })
        .collect();
    if choices.is_empty() {
        return read("菜单与操作权限", "没有其他可管理的账号。");
    }
    form(
        "菜单与操作权限",
        "同一账号在桌面、网页和手机端使用相同的授权。",
        "编辑权限",
        vec![select("account", "选择账号", choices, "")],
        |a| {
            let path = format!("/api/users/{}/permissions", a.required("account", "账号")?);
            Ok(get(path.clone(), move |policy| {
                let keys: Vec<String> = arr(policy, "items").iter().map(|i| s(i, "key")).collect();
                let fields = arr(policy, "items")
                    .iter()
                    .map(|r| {
                        check(
                            &s(r, "key"),
                            line([s(r, "group"), s(r, "label")]),
                            yes(r, "enabled"),
                        )
                    })
                    .collect();
                let revision = policy["revision"].clone();
                let url = path.clone();
                form(
                    &format!("{} · 菜单与操作权限", s(policy, "name")),
                    "选中代表允许。关闭主入口时下级操作一并暂停。关闭每日填报会停用自动计划。",
                    "保存权限",
                    fields,
                    move |a| {
                        let disabled: Vec<_> = keys.iter().filter(|k| !a.on(k)).collect();
                        Ok(save(
                            reqwest::Method::PUT,
                            url.clone(),
                            serde_json::json!({"disabled":disabled,"revision":revision}),
                        ))
                    },
                )
            }))
        },
    )
}
