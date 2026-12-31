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
        "审计日志" | "操作证据" => "audit",
        "研发设置" | "语音音色" => "models",
        "统计看板" => "analytics",
        "创意工坊" | "主题排行" | "作品详情" => "workshop",
        "主题外观" => "wallpaper",
        "技能共享" => "skills",
        "任务详情" | "实时输出" | "任务追问" | "验收反馈" | "识别项目" => {
            "tasks"
        }
        _ => "",
    }
}
pub fn metrics(ui: &Desk, v: &Value, admin: bool) {
    if let Some(count) = v["project_count"].as_u64() {
        ui.set_project_count(count.to_string().into());
    }
    if let Some(online) = v["runner_online"].as_bool() {
        ui.set_runner_online(online);
    } else if admin || v["active"].is_array() || !arr(v, "runners").is_empty() {
        ui.set_runner_online(arr(v, "runners").iter().any(|r| yes(r, "online")));
    }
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
pub fn role_menus() -> Cmd {
    form(
        "角色菜单",
        "选择角色后勾选要显示的菜单。个人账号的额外限制会保留。",
        "配置菜单",
        vec![select(
            "role",
            "选择角色",
            choices(&[("pm", "项目经理"), ("admin", "管理员")]),
            "pm",
        )],
        |a| {
            let role = a.required("role", "角色")?;
            let path = format!("/api/admin/roles/{role}/menus");
            Ok(get(path.clone(), move |policy| {
                let mut keys = Vec::new();
                let fields = arr(policy, "items")
                    .iter()
                    .map(|r| {
                        let key = s(r, "key");
                        let mut label = s(r, "label");
                        let locked = yes(r, "locked");
                        if locked {
                            label.push_str("  ·  始终保留");
                        } else {
                            keys.push(key.clone());
                        }
                        check(&key, label, yes(r, "enabled"))
                            .group("role-menu")
                            .hint(if locked { "locked" } else { "" })
                    })
                    .collect();
                let revision = policy["revision"].clone();
                let target = path.clone();
                let name = s(policy, "name");
                let count = s(policy, "count");
                form(
                    &format!("{name} · 角色菜单"),
                    &format!(
                        "勾选显示，取消勾选将停用对应功能。影响当前 {count} 个账号及以后加入此角色的账号。隐藏每日填报会暂停自动计划。"
                    ),
                    "保存角色菜单",
                    fields,
                    move |answers| {
                        let disabled: Vec<_> = keys.iter().filter(|k| !answers.on(k)).collect();
                        Ok(save(
                            reqwest::Method::PUT,
                            target.clone(),
                            serde_json::json!({"revision":revision,"disabled":disabled}),
                        ))
                    },
                )
            }))
        },
    )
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
                let keys: Vec<String> = arr(policy, "items")
                    .iter()
                    .filter(|i| !yes(i, "inherited"))
                    .map(|i| s(i, "key"))
                    .collect();
                let fields = arr(policy, "items")
                    .iter()
                    .map(|r| {
                        let mut label = line([s(r, "group"), s(r, "label")]);
                        if yes(r, "inherited") {
                            label.push_str("  ·  角色已隐藏");
                            check(&s(r, "key"), label, false).group("role-hidden")
                        } else {
                            check(&s(r, "key"), label, yes(r, "enabled"))
                        }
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
