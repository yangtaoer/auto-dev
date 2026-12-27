use crate::view::*;
use reqwest::Method;
use serde_json::{Value as V, json};

// Keep the visible stages aligned with the web workbench, without inventing completion times.
fn phase(t: &V) -> i32 {
    match t["status"].as_str().unwrap_or_default() {
        "routing" | "queued" | "claimed" | "waiting_runner" | "rejected" => 0,
        "developing" | "waiting_input" | "waiting_approval" => 2,
        "waiting_merge" | "submitting" => 3,
        "building" | "releasing" | "waiting_release" | "capturing" => 4,
        "delivering" | "waiting_analysis_sync" => 5,
        "delivered" => 6,
        _ => match t["current_step"].as_str().unwrap_or_default() {
            "prepare" => 1,
            "develop" | "clarify" => 2,
            "submit" => 3,
            "release" => 4,
            "deliver" => 5,
            _ => 0,
        },
    }
}
// This is the native projection of TaskWorkflow.stages. Optional milestones
// only appear when the actual task requires them.
fn milestones(t: &V) -> (Vec<String>, i32, bool) {
    let display = first(t, &["display_status", "status"]);
    let status = if display == "runner_disconnected" {
        s(t, "status")
    } else {
        display.clone()
    };
    let hot = t["runner_online"] != false
        && !matches!(
            display.as_str(),
            "waiting_input"
                | "waiting_approval"
                | "waiting_stage_recovery"
                | "waiting_runner"
                | "runner_disconnected"
                | "runner_offline"
                | "queued"
                | "failed"
                | "rejected"
                | "cancelled"
                | "delivered"
        );
    if t["record_type"] == "intake" || t["intake_id"].is_string() || status == "routing" {
        return (vec!["识别".into()], 0, hot);
    }
    let analysis = t["task_type"] == "analysis";
    let release = &t["task_trace"]["release"];
    let mode = s(t, "delivery_mode");
    let local = matches!(
        mode.as_str(),
        "local_package" | "sichuan_review_local_package"
    );
    let review = matches!(
        mode.as_str(),
        "sichuan_auto_review" | "sichuan_review_local_package" | "product_manual_review"
    ) || arr(t, "repository_states")
        .iter()
        .any(|r| !first(r, &["pr_id", "pr_url"]).is_empty())
        || !s(t, "pr_id").is_empty()
        || !t["task_trace"]["milestones"]["pr.merged"].is_null();
    let build = local
        || arr(t, "delivery_options")
            .iter()
            .any(|v| v == "auto_release")
        || !t["task_trace"]["milestones"]["release.started"].is_null()
        || !release["build_id"].is_null()
        || t["current_step"] == "release";
    let deploy = !arr(t, "deployment_services").is_empty()
        || matches!(
            s(release, "deployment_status").as_str(),
            "deployed"
                | "already-current"
                | "blocked"
                | "failed"
                | "failed-rolled-back"
                | "failed-rollback-failed"
        )
        || t["stage_recovery"]["stage"] == "deploy"
        || (t["task_progress"]["stage"] == "deploy" && status == "releasing");
    let current = if yes(&t["stage_recovery"], "pending") {
        s(&t["stage_recovery"], "stage")
    } else {
        match status.as_str() {
            "releasing" if t["task_progress"]["stage"] == "deploy" => "deploy",
            "developing" | "validating"
                if t["current_step"] == "prepare" || yes(t, "planning_repository_scope") =>
            {
                "requirement"
            }
            "developing" | "waiting_input" => "development",
            "submitting" => "submit",
            "waiting_merge" | "capturing" => "merge",
            "building" | "waiting_release" | "releasing" => "release",
            "delivering" | "waiting_analysis_sync" => "delivery",
            "delivered" => "acceptance",
            _ => [
                "intake",
                "requirement",
                "development",
                "submit",
                "release",
                "delivery",
                "acceptance",
            ][phase(t) as usize],
        }
        .to_owned()
    };
    let mut steps = vec![
        ("intake", "识别"),
        ("requirement", "拆解"),
        ("development", if analysis { "分析" } else { "研发" }),
    ];
    if !analysis {
        steps.push(("submit", "提交"));
        if review || current == "merge" {
            steps.push(("merge", "合并"));
        }
        if build || current == "release" {
            steps.push(("release", if local { "构建" } else { "发版" }));
        }
        if deploy {
            steps.push(("deploy", "部署"));
        }
    }
    steps.extend([("delivery", "交付"), ("acceptance", "验收")]);
    let pos = steps
        .iter()
        .position(|(k, _)| *k == current)
        .unwrap_or_default() as i32;
    (steps.iter().map(|(_, v)| v.to_string()).collect(), pos, hot)
}

fn task_row(p: &mut Panel, t: &V) {
    task_entry(p, t, false)
}
fn task_entry(p: &mut Panel, t: &V, active: bool) {
    let no = s(t, "work_item_id");
    let title = first(t, &["title", "project_name", "task_type_label"]);
    let state = first(t, &["display_status", "status"]);
    let mut r = row(
        format!("#{no}    {title}"),
        line([
            s(t, "project_name"),
            s(t, "requester_name"),
            if t["task_type"] == "analysis" {
                "问题分析".into()
            } else {
                "自主研发".into()
            },
        ]),
    )
    .note(first(
        t,
        &[
            "current_activity",
            "display_message",
            "result_summary",
            "error_message",
        ],
    ))
    .stamp(when(t))
    .status(&state);
    if matches!(p.layout, Layout::Dashboard | Layout::Ledger) {
        r.kind = if active { "active" } else { "record" }.into();
        r.ticket = format!("#{no}").into();
        r.subject = title.into();
        r.project = s(t, "project_name").into();
        r.owner = s(t, "requester_name").into();
        r.analysis = t["task_type"] == "analysis";
        let (stages, index, live) = milestones(t);
        r.current = active && live;
        r.phase = index;
        r.sequence = strings(stages.into_iter());
        r.identity = first(t, &["id", "intake_id", "work_item_id"]).into();
        if state == "runner_offline" || state == "waiting_runner" {
            r.tone = 3;
        }
    }
    if let Some(n) = t["progress"].as_i64() {
        r.progress = n.clamp(0, 100) as i32;
    }
    if let Some(label) = t["status_label"].as_str() {
        r.badge = label.into()
    }
    let id = first(t, &["id", "request_id", "result_request_id"]);
    let page = if t["record_type"] == "intake" {
        intake(&id)
    } else {
        detail(&id)
    };
    p.item(r, page.go())
}
pub fn home() -> Page {
    Page::new("任务总览", HOME, |v, actor| {
        let stats = &v["stats"];
        let online = arr(v, "runners")
            .iter()
            .filter(|r| yes(r, "online"))
            .count();
        let mut p = Panel::new(
            "任务总览",
            format!(
                "{}   /   {} 台执行器在线    ·    今日新增 {} 项",
                actor.name,
                online,
                s(stats, "today_total")
            ),
        );
        p.layout = Layout::Dashboard;
        let active = arr(v, "active");
        p.metric("累计交付", stats["success"].as_u64().unwrap_or_default(), 1);
        p.metric("运行中", stats["running"].as_u64().unwrap_or_default(), 0);
        p.metric(
            "待处理",
            active
                .iter()
                .filter(|t| s(t, "status").starts_with("waiting_"))
                .count(),
            3,
        );
        p.metric("累计失败", stats["failed"].as_u64().unwrap_or_default(), 2);
        p.btn("需求助手", crate::assistants::stories().go());
        p.btn("交付记录", records().go());
        p.btn("支持项目", crate::admin::projects().go());
        if !arr(v, "runners").is_empty() {
            let runners = arr(v, "runners")
                .iter()
                .map(|r| {
                    line([
                        s(r, "runner_id"),
                        s(r, "version"),
                        if yes(r, "online") {
                            "在线".into()
                        } else {
                            "离线".into()
                        },
                        s(r, "last_seen_at"),
                    ])
                })
                .collect::<Vec<_>>();
            p.btn("执行器", read("执行器状态", runners.join("\n")));
        }

        let recent: Vec<_> = arr(v, "recent")
            .iter()
            .filter(|r| !active.iter().any(|a| a["id"] == r["id"]))
            .collect();
        for t in active {
            task_entry(&mut p, t, true);
        }
        for t in recent {
            task_row(&mut p, t);
        }
        p.empty = "还没有任务，按 Ctrl + N 发起研发或问题分析。".into();
        p
    })
    .auto(10)
}
pub fn new_task(number: String) -> Cmd {
    get("/api/notification-recipients", move |v| {
        let mut fields = vec![
            field("number", "TFS 用户情景编号", &number)
                .hint("输入编号，或留空前往需求助手")
                .group("ticket"),
            select(
                "type",
                "任务类型",
                choices(&[("development", "自主研发"), ("analysis", "问题分析")]),
                "",
            ),
            check("auto_release", "自动发版", true)
                .hint("按项目交付策略执行构建与发版")
                .group("release"),
            check("merge_screenshot", "合并截图", false)
                .hint("随交付结果附上代码合并凭证")
                .group("merge"),
            check("license_request", "授权申请", false)
                .hint("同时发起相关授权申请")
                .group("license"),
        ];
        let mut addresses = vec![];
        for (idx, user) in arr(v, "users").iter().enumerate() {
            for address in arr(user, "emails") {
                let email = text(address);
                if !email.is_empty() && !addresses.contains(&email) {
                    fields.push(
                        check(
                            &email,
                            format!("{}   ·   {}", s(user, "display_name"), email),
                            idx == 0,
                        )
                        .group("recipient"),
                    );
                    addresses.push(email);
                }
            }
        }
        form(
            "发起任务",
            "已有编号可直接提交。没有编号时，可先用需求助手整理需求。",
            "提交任务",
            fields,
            move |f| {
                if f.string("type") == "development" && f.string("number").is_empty() {
                    return Ok(crate::assistants::stories().go());
                }
                let id = f.number("number");
                if !(1..=2147483647).contains(&id) {
                    return Err("请填写有效的 TFS 编号".into());
                }
                let kind = f.string("type");
                let options: Vec<_> = ["auto_release", "merge_screenshot", "license_request"]
                    .into_iter()
                    .filter(|k| kind == "development" && f.on(k))
                    .collect();
                if kind == "development" && options.is_empty() {
                    return Err("请选择交付内容".into());
                }
                let emails: Vec<_> = addresses.iter().filter(|a| f.on(a)).collect();
                if emails.is_empty() {
                    return Err("请选择通知邮箱".into());
                }
                Ok(post(
                    "/api/requests",
                    json!({"work_item_id":id,"task_type":kind,"notification_emails":emails,"delivery_options":options}),
                    |v| {
                        if yes(v, "routing") {
                            intake(&s(v, "id")).go()
                        } else {
                            detail(&s(v, "id")).go()
                        }
                    },
                ))
            },
        )
    })
}
pub fn records() -> Page {
    ledger(vec![], 1)
}
fn ledger(filters: Vec<(&'static str, String)>, page: i64) -> Page {
    let mut args = vec![("page_size", "40".into()), ("compact", "true".into())];
    if page > 1 {
        args.push(("page", page.to_string()))
    }
    args.extend(filters.clone());
    Page::new(
        "交付记录",
        query("/api/delivery-records", &args),
        move |v, actor| {
            let pages = v["pagination"]["total_pages"].as_i64().unwrap_or(1).max(1);
            let mut p = Panel::new(
                "交付记录",
                format!(
                    "共 {} 项   /   第 {page} 页，共 {pages} 页",
                    s(&v["pagination"], "total")
                ),
            );
            p.layout = Layout::Ledger;
            let mut states = choices(&[("", "全部状态")]);
            for key in [
                "queued",
                "validating",
                "developing",
                "submitting",
                "building",
                "releasing",
                "waiting_merge",
                "waiting_retry",
                "waiting_input",
                "waiting_approval",
                "delivered",
                "failed",
                "rejected",
                "cancelled",
            ] {
                states.push((key.into(), status(key).0.into()))
            }
            let get = |key: &str| {
                filters
                    .iter()
                    .find(|(k, _)| *k == key)
                    .map(|(_, v)| v.clone())
                    .unwrap_or_default()
            };
            let inputs = vec![
                field("keyword", "编号、项目或任务标题", get("keyword")).group("ledger"),
                select("status", "状态", states, &get("status")),
                select(
                    "task_type",
                    "任务类型",
                    choices(&[
                        ("", "全部类型"),
                        ("development", "自主研发"),
                        ("analysis", "问题分析"),
                    ]),
                    &get("task_type"),
                ),
            ];
            let project = get("project_key");
            let requester = get("requester_id");
            let start = get("date_from");
            let end = get("date_to");
            let admin = actor.admin && actor.can("users");
            let directory = actor.can("projects");
            p.btn("查询全部记录", {
                let dialog = move |projects: &V| {
                    let mut fields = inputs.clone();
                    fields.push(select(
                        "project_key",
                        "所属项目",
                        project_choices(projects, "project_key", &project),
                        &project,
                    ));
                    fields.push(field("date_from", "开始日期", &start).kind("date"));
                    fields.push(field("date_to", "结束日期", &end).kind("date"));
                    if !admin {
                        return ledger_dialog(fields);
                    }
                    let previous = requester.clone();
                    crate::view::get("/api/users", move |data| {
                        let mut list = choices(&[("", "全部发起人")]);
                        for user in arr(data, "users") {
                            list.push((
                                s(user, "id"),
                                line([s(user, "display_name"), s(user, "username")]),
                            ));
                        }
                        if !previous.is_empty() && !list.iter().any(|(id, _)| id == &previous) {
                            list.push((previous.clone(), format!("原发起人 #{}", previous)));
                        }
                        let mut admin_fields = fields.clone();
                        admin_fields.insert(4, select("requester_id", "发起人", list, &previous));
                        ledger_dialog(admin_fields)
                    })
                };
                if directory {
                    get_catalog(dialog)
                } else {
                    dialog(&V::Null)
                }
            });
            p.empty = "没有符合条件的记录，请检查项目、状态和日期范围。".into();
            if !filters.is_empty() {
                p.btn("清空条件", records().go());
            }
            if page > 1 {
                p.btn("上一页", ledger(filters.clone(), page - 1).go());
            }
            if page < pages {
                p.btn("下一页", ledger(filters.clone(), page + 1).go());
            }
            for t in arr(v, "items") {
                task_row(&mut p, t)
            }
            p
        },
    )
}
fn ledger_dialog(fields: Vec<Input>) -> Cmd {
    form(
        "查询交付记录",
        "按服务端权限和下列条件查询所有历史记录。",
        "查询",
        fields,
        |a| {
            let mut dates = Vec::new();
            for k in ["date_from", "date_to"] {
                let raw = a.string(k);
                if !raw.is_empty() {
                    let date = chrono::NaiveDate::parse_from_str(&raw, "%Y-%m-%d")
                        .map_err(|_| "日期格式应为 YYYY-MM-DD")?;
                    if date.to_string() != raw {
                        return Err("日期格式应为 YYYY-MM-DD".into());
                    }
                    dates.push(date);
                }
            }
            if dates.len() == 2 && dates[0] > dates[1] {
                return Err("开始日期不能晚于结束日期".into());
            }
            let args = [
                "keyword",
                "status",
                "task_type",
                "project_key",
                "requester_id",
                "date_from",
                "date_to",
            ]
            .into_iter()
            .map(|k| (k, a.string(k)))
            .filter(|(_, v)| !v.is_empty())
            .collect();
            Ok(ledger(args, 1).go())
        },
    )
}

fn intake(id: &str) -> Page {
    Page::new("识别项目", format!("/api/intakes/{id}"), |v, _| {
        let r = &v["intake"];
        let mut p = Panel::new(
            format!("项目识别  #{}", s(r, "work_item_id")),
            first(r, &["display_message", "error_message"]),
        );
        if r["status"] == "failed" {
            p.btn("重新发起", new_task(s(r, "work_item_id")));
        }
        p.btn("任务总览", home().go());
        for child in arr(r, "children") {
            task_row(&mut p, child)
        }
        if arr(r, "children").is_empty() && !s(r, "result_request_id").is_empty() {
            p.btn("打开任务", detail(&s(r, "result_request_id")).go());
        }
        p.show(
            r,
            &[
                ("title", "需求"),
                ("display_message", "当前进展"),
                ("error_message", "识别失败"),
            ],
        );
        p
    })
    .auto(5)
}
pub fn detail(id: &str) -> Page {
    Page::new("任务详情", format!("/api/requests/{id}"), |v, user| {
        let r = &v["request"];
        let id = s(r, "id");
        let base = format!("/api/requests/{id}");
        let state = s(r, "status");
        let st = state.as_str();
        let mut p = Panel::new(
            format!("#{}    {}", s(r, "work_item_id"), s(r, "title")),
            line([
                s(r, "project_name"),
                s(r, "requester_name"),
                s(r, "task_type_label"),
                when(r),
            ]),
        );
        p.layout = Layout::Detail;
        p.status = first(r, &["status_label", "display_status", "status"]);
        p.tone = status(st).1;
        if st == "developing" && yes(r, "can_manage_request") {
            p.btn("实时输出", Cmd::Watch(id.clone()));
        }
        p.btn("验收与反馈", acceptance(&id).go());
        if yes(r, "can_manage_request") {
            p.btn("任务追问", followup(&id).go());
        }
        if st == "waiting_input" && yes(r, "can_manage_request") {
            let qs = arr(r, "supplement_requests")
                .iter()
                .map(|q| {
                    field(&s(q, "id"), first(q, &["question", "title", "label"]), "").kind("body")
                })
                .collect::<Vec<_>>();
            let url = format!("{base}/supplement");
            p.btn(
                "补充信息",
                form(
                    "补充需求",
                    "补充内容将交给执行器继续处理。",
                    "提交",
                    qs,
                    move |f| {
                        let all: Vec<_> =
                            f.0.iter()
                                .filter(|(_, v)| !v.trim().is_empty())
                                .map(|(k, v)| json!({"id":k,"answer":v}))
                                .collect();
                        if all.is_empty() {
                            return Err("请填写补充信息".into());
                        }
                        Ok(save(Method::POST, &url, json!({"answers":all})))
                    },
                ),
            );
        }
        if user.admin && (st == "waiting_approval" || yes(r, "can_continue_in_place")) {
            let url = format!("{base}/continue");
            p.btn(
                "继续执行",
                form(
                    "继续当前任务",
                    "沿用当前工作区和执行会话。",
                    "确认继续",
                    vec![field("p", "处理意见", "").kind("body")],
                    move |f| Ok(save(Method::POST, &url, json!({"prompt":f.string("p")}))),
                ),
            );
        }
        let msg = s(&r["task_progress"], "message");
        let display = s(r, "display_message");
        let update = if display == msg {
            msg
        } else {
            join([display, msg], "\n")
        };
        if !update.is_empty() {
            let mut current = row("当前进度", &update);
            current.kind = "brief".into();
            current.progress = r["progress"].as_i64().unwrap_or(0).clamp(0, 100) as i32;
            p.item(current, read("当前进度", update));
        }
        p.show(
            r,
            &[
                ("result_summary", "交付摘要"),
                ("error_message", "需要关注"),
                ("requirement_summary", "需求说明"),
            ],
        );

        if !arr(r, "joint_children").is_empty() {
            p.section("联合项目");
            for t in arr(r, "joint_children") {
                if t["id"] != id {
                    task_row(&mut p, t)
                }
            }
        }
        if !arr(r, "artifacts").is_empty() {
            p.section("交付文件");
        }
        for file in arr(r, "artifacts") {
            let name = s(file, "name");
            let kind = s(file, "kind");
            let ext = s(file, "external_url");
            if kind == "menu_link" {
                p.block("菜单链接", if ext.is_empty() { name } else { ext });
                continue;
            }
            if matches!(kind.as_str(), "pull_request" | "release_link") {
                p.item(row(name, "打开关联页面"), Cmd::Website(ext));
                continue;
            }
            let src = format!("/api/artifacts/{}", s(file, "id"));
            let download = if ext.is_empty() { src.clone() } else { ext };
            p.item(
                row(
                    &name,
                    line([kind.clone(), format!("{} 字节", s(file, "size_bytes"))]),
                )
                .badge("下载", 1),
                Cmd::Download(download, name.clone()),
            );
            let image = matches!(kind.as_str(), "merge_screenshot" | "business_logic_diagram");
            if image || yes(file, "previewable") {
                p.item(
                    row(format!("预览 {name}"), s(file, "explanation")),
                    Cmd::Preview(format!("{src}?preview=true"), name, image),
                );
            }
        }
        if yes(r, "can_generate_business_logic") {
            p.item(
                row("生成业务逻辑图", "由执行器处理，结果随任务归档"),
                confirm(
                    "生成业务逻辑图",
                    "确认提交生成请求？",
                    "生成",
                    save(
                        Method::POST,
                        format!("{base}/business-logic-diagram"),
                        json!({}),
                    ),
                ),
            );
        }
        // Preserve server-provided step statuses and all step messages.
        for t in arr(r, "steps") {
            let code = s(t, "step_code");
            let label = match t["status"].as_str() {
                Some("pending") => "未开始",
                Some("running") => "进行中",
                _ => status(t["status"].as_str().unwrap_or_default()).0,
            };
            let mut step = row(s(t, "name"), s(t, "message"))
                .status(&s(t, "status"))
                .stamp(when(t));
            step.kind = "step".into();
            step.badge = label.into();
            step.phase = match code.as_str() {
                "prepare" => 1,
                "develop" | "clarify" => 2,
                "submit" => 3,
                "release" => 4,
                "deliver" => 5,
                _ => 0,
            };
            step.current = st != "delivered"
                && (t["status"] == "running"
                    || (!arr(r, "steps").iter().any(|k| k["status"] == "running")
                        && phase(r) == step.phase
                        && (step.phase != 2 || ((st == "waiting_input") == (code == "clarify")))));
            let detail = line([label.into(), s(t, "message")]);
            p.item(step, read(&s(t, "name"), detail));
        }
        p.section("代码与交付");
        p.show(
            r,
            &[
                ("delivery_mode_label", "交付方式"),
                ("branch_name", "开发分支"),
                ("commit_hash", "提交"),
                ("merge_commit", "合并记录"),
                ("notification_emails", "通知邮箱"),
            ],
        );
        for repo in arr(r, "repository_states").iter().chain([r]) {
            let link = s(repo, "pr_url");
            if !link.is_empty() {
                p.item(
                    row(format!("查看 PR #{}", s(repo, "pr_id")), &link),
                    Cmd::Website(link),
                );
            }
            p.block(
                first(repo, &["repository", "name"]),
                s(repo, "changed_files"),
            );
        }
        for t in arr(r, "deployment_services") {
            let url = first(t, &["url", "access_url", "service_url"]);
            p.item(
                row(first(t, &["name", "service_name", "service"]), &url).status(&s(t, "status")),
                if url.is_empty() {
                    Cmd::None
                } else {
                    Cmd::Website(url)
                },
            );
        }
        for a in arr(r, "assistant_replies") {
            p.block("DevCore 回复", first(a, &["content", "text", "message"]));
        }
        if yes(r, "can_manage_request") {
            controls(&mut p, r, &base, st);
        }
        p.section("执行日志");
        for e in arr(r, "events").iter().rev() {
            p.block(line([when(e), s(e, "event_type")]), s(e, "message"))
        }
        p
    })
    .auto(8)
}

fn controls(p: &mut Panel, r: &V, base: &str, st: &str) {
    p.section("任务操作");
    let ops = arr(r, "controls");
    for op in ops {
        let child = s(&op["result"], "new_request_id");
        p.item(
            row(s(op, "action"), s(op, "message")).status(&s(op, "status")),
            if child.is_empty() {
                Cmd::None
            } else {
                detail(&child).go()
            },
        );
    }
    if ops.iter().any(|op| {
        matches!(
            op["status"].as_str(),
            Some("pending" | "running" | "waiting_merge")
        )
    }) {
        return;
    }
    let running = !matches!(st, "delivered" | "failed" | "cancelled" | "rejected");
    let mut control = |label: &str, name: &str, note: &str, data: V| {
        let url = format!("{base}/{name}");
        let next = post(url, data, |v| {
            if v["id"].is_string() {
                detail(&s(v, "id")).go()
            } else {
                Cmd::Refresh("操作已提交".into())
            }
        });
        p.item(row(label, note), confirm(label, note, label, next))
    };
    if running {
        control(
            "取消任务",
            "cancel",
            "将取消当前任务，联合任务的其他关联项目也可能停止。",
            V::Null,
        )
    }
    if running || st == "cancelled" {
        control(
            "重新开始",
            "restart",
            "停止当前任务后，从头启动当前项目。",
            V::Null,
        )
    }
    if matches!(st, "failed" | "rejected" | "waiting_retry") {
        control("重新发起", "retry", "将新增一次执行记录。", V::Null)
    }
    if st == "waiting_analysis_sync" {
        control(
            "同步报告",
            "retry-analysis-sync",
            "沿用上次分析报告并重新同步。",
            V::Null,
        )
    }
    if matches!(
        r["stage_recovery"]["action"].as_str(),
        Some("retry_deployment" | "retry_delivery_sync")
    ) {
        control(
            &s(&r["stage_recovery"], "label"),
            "recover-stage",
            "仅重试对应阶段，不重新研发。",
            json!({"action":r["stage_recovery"]["action"]}),
        );
    }
    if st == "delivered"
        && r["task_type"] != "analysis"
        && !ops.iter().any(|c| c["action"] == "rollback")
        && arr(r, "repository_states").iter().any(|x| {
            !arr(x, "changed_files").is_empty()
                && !first(x, &["merge_commit", "commit_hash"]).is_empty()
        })
    {
        control(
            "回退需求",
            "rollback",
            "将提交代码回退任务。数据库、发布包和部署不会自动回滚，请核对任务后确认。",
            V::Null,
        )
    }
}

fn followup(id: &str) -> Page {
    let path = format!("/api/requests/{id}/followups");
    Page::new("任务追问", path.clone(), move |v, _| {
        let mut p = Panel::new("任务追问", "沿用任务记录向 DevCore 提问");
        if yes(v, "can_submit") {
            let url = path.clone();
            p.btn(
                "继续提问",
                form(
                    "任务追问",
                    "",
                    "发送",
                    vec![field("q", "问题", "").kind("body")],
                    move |f| {
                        Ok(save(
                            Method::POST,
                            &url,
                            json!({"question":f.required("q","问题")?,"idempotency_key":new_id()}),
                        ))
                    },
                ),
            );
        }
        for t in arr(v, "items") {
            p.message(true, "我的问题", s(t, "question"));
            p.message(
                false,
                status(&s(t, "status")).0,
                first(t, &["answer", "error_message", "progress"]),
            );
        }
        p
    })
    .auto(8)
}
fn acceptance(id: &str) -> Page {
    let url = format!("/api/requests/{id}/acceptance");
    Page::new("验收反馈", url.clone(), move |v, _| {
        let a = &v["acceptance"];
        let rev = a["latest_feedback_id"].as_i64().unwrap_or(0);
        let mut p = Panel::new(
            "验收与反馈",
            format!(
                "当前状态 {}    /    修复轮次 {}",
                status(&s(a, "status")).0,
                s(a, "repair_round")
            ),
        );
        let items = arr(a, "items");
        if yes(v, "can_submit") {
            let path = format!("{url}/feedback");
            let mut fields = vec![
                select(
                    "result",
                    "验收结果",
                    choices(&[("", "请选择"), ("passed", "通过"), ("failed", "未通过")]),
                    "",
                ),
                field("raw", "反馈与复现步骤", "").kind("body"),
                field("version", "测试版本", s(a, "tested_version")),
                field("env", "测试环境", s(a, "environment")),
            ];
            let ids: Vec<_> = items.iter().map(|i| first(i, &["id", "item_id"])).collect();
            for i in items {
                fields.push(check(
                    &first(i, &["id", "item_id"]),
                    format!(
                        "未通过  ·  {}",
                        first(i, &["title", "text", "criterion", "description"])
                    ),
                    false,
                ));
            }
            p.btn("整体验收",form("确认验收结果","选择未通过时，可勾选具体问题。","提交反馈",fields,move|f|{
                let result=f.required("result","验收结果")?;
                let failed:Vec<_>=ids.iter().filter(|k|f.on(k)).collect();
                if result=="passed" && !failed.is_empty(){return Err("选择通过时不能勾选未通过项".into())}
                Ok(save(Method::POST,&path,json!({"overall_status":result,"failed_item_ids":failed,
                    "raw_feedback":f.string("raw"),"tested_version":f.string("version"),"environment":f.string("env"),
                    "idempotency_key":new_id(),"expected_latest_feedback_id":rev})))
            }));
            let path = format!("{url}/preview");
            p.btn(
                "分析反馈",
                form(
                    "分析验收意见",
                    "仅预览识别结果，不会提交验收。",
                    "分析",
                    vec![field("text", "反馈内容", "").kind("body")],
                    move |f| {
                        Ok(post(
                            &path,
                            json!({"text":f.required("text","反馈")?}),
                            |v| read("分析结果", describe(v)),
                        ))
                    },
                ),
            );
            if rev > 0 && (!arr(a, "failed_item_ids").is_empty() || a["status"] == "failed") {
                p.btn(
                    "发起修复",
                    confirm(
                        "发起修复",
                        "基于最近一次验收反馈创建修复任务。",
                        "确认修复",
                        post(
                            format!("{url}/repair"),
                            json!({"idempotency_key":new_id(),"feedback_id":rev}),
                            |r| detail(&s(&r["request"], "id")).go(),
                        ),
                    ),
                );
            }
        }
        if yes(v, "can_assign") {
            let path = format!("{url}/assignee");
            p.btn(
                "指派验收",
                form(
                    "指派验收人",
                    "",
                    "确认指派",
                    vec![select(
                        "who",
                        "验收人",
                        options(arr(v, "users"), "id", "display_name"),
                        &s(a, "acceptance_owner_id"),
                    )],
                    move |f| Ok(save(Method::PUT, &path, json!({"user_id":f.number("who")}))),
                ),
            );
        }
        for item in items {
            let title = first(
                item,
                &["title", "text", "criterion", "description", "content"],
            );
            let id = first(item, &["id", "item_id"]);
            let path = format!("{url}/feedback");
            let action = if yes(v, "can_submit") {
                form(
                    "逐项验收",
                    &title,
                    "提交本项",
                    vec![
                        select(
                            "state",
                            "验收结果",
                            choices(&[
                                ("unverified", "未验证"),
                                ("passed", "通过"),
                                ("failed", "未通过"),
                            ]),
                            "",
                        ),
                        field("actual", "实际结果", "").kind("body"),
                        field("expected", "预期结果", "").kind("body"),
                        field("note", "说明", ""),
                    ],
                    move |f| {
                        Ok(save(
                            Method::POST,
                            &path,
                            json!({"items":[{"id":id,"status":f.string("state"),"actual":f.string("actual"),"expected":f.string("expected"),"note":f.string("note")}],
                    "expected_latest_feedback_id":rev,"idempotency_key":new_id()}),
                        ))
                    },
                )
            } else {
                read(&title, describe(item))
            };
            p.item(
                row(title, first(item, &["actual", "note", "expected"])).status(&s(item, "status")),
                action,
            );
        }
        for r in arr(a, "rounds") {
            p.block(format!("验收记录  {}", when(r)), describe(r));
        }
        p
    })
}

pub fn releases() -> Page {
    Page::new("系统发版","/api/system-releases",|v,_|{
        let mut p=Panel::new("系统发版","按已登记的项目与组件构建，提交前核对范围");
        let targets=arr(v,"targets");
        if !targets.is_empty(){
            let mut fields=vec![];
            let mut picks=vec![];
            for t in targets.iter().filter(|t|!yes(t,"active")){
                let label=line([s(t,"name"),s(t,"component"),s(t,"channel"),s(t,"pipeline_name")]);
                fields.push(check(&picks.len().to_string(),&label,false));
                picks.push((label,json!({"target_key":t["key"],"runner_id":t["runner_id"],"plan_sha256":t["plan_sha256"]})));
            }
            if !picks.is_empty(){p.btn("选择发版组件",form("选择发版范围","已在构建中的组件不可重复提交。","核对计划",fields,move|f|{
                let chosen:Vec<_>=picks.iter().enumerate().filter_map(|(i,t)|f.on(&i.to_string()).then_some(t)).collect();
                if chosen.is_empty(){return Err("请至少选择一个组件".into())}
                let labels=join(chosen.iter().map(|p|p.0.clone()),"\n");
                let targets:Vec<_>=chosen.iter().map(|t|&t.1).collect();
                let body=json!({"id":new_id(),"targets":targets});
                Ok(form("确认批量发版","将向执行器提交以下构建计划。","确认发版",vec![field("review","发版清单",labels).kind("read")],
                    move|_|Ok(save(Method::POST,"/api/system-releases/batches",body.clone()))))
            }))}
        }
        if !arr(v,"projects").is_empty(){p.section("按项目发版");}
        for project in arr(v,"projects"){
            let name=s(project,"name");
            let action=if yes(project,"active"){Cmd::None}else{
                let payload=json!({"id":new_id(),"project_id":project["id"],"plan_sha256":project["plan_sha256"]});
                form("确认项目发版",&name,"确认发版",vec![field("preview","构建范围",describe(project)).kind("read")],move|_|
                    Ok(post("/api/system-releases",payload.clone(),|v|release(&s(&v["release"],"id")).go())))
            };
            p.item(row(name,first(project,&["pipeline_name","delivery_mode","description"])).badge(if yes(project,"active"){"构建中"}else{"查看计划"},0),action);
        }
        if !arr(v,"releases").is_empty(){p.section("近期发版");}
        for t in arr(v,"releases"){
            p.item(row(first(t,&["project_name","name"]),line([first(t,&["requester","requester_name"]),first(t,&["message","stage","current_step"])]))
                .status(&s(t,"status")).stamp(when(t)),release(&s(t,"id")).go());
        }
        if !p.buttons.is_empty() || !arr(v,"projects").is_empty(){
            p.empty="尚无发版记录，请选择组件后核对计划。".into();
        }else{
            p.subtitle="未登记可用的发版目标，当前仅可查看历史记录".into();
            p.empty="未收到发版计划，请确认执行器和项目配置。".into();
        }
        p
    }).auto(18)
}
fn release(id: &str) -> Page {
    Page::new(
        "发版详情",
        format!("/api/system-releases/{id}"),
        |v, _| {
            let r = &v["release"];
            let mut p = Panel::new(
                s(r, "project_name"),
                line([
                    first(r, &["requester", "requester_name"]),
                    when(r),
                    status(&s(r, "status")).0.into(),
                ]),
            );
            p.show(
                r,
                &[
                    ("message", "发版进度"),
                    ("error_message", "异常"),
                    ("result_summary", "结果"),
                ],
            );
            for part in [r, &r["result"]] {
                for a in arr(part, "packages").iter().chain(arr(part, "artifacts")) {
                    let link = first(a, &["url", "download_url", "external_url"]);
                    let name = first(a, &["name", "filename", "component"]);
                    if !link.is_empty() {
                        p.item(row(&name, "下载产物"), Cmd::Download(link, name))
                    }
                }
            }
            p.show(
                r,
                &[
                    ("stage", "当前阶段"),
                    ("component", "组件"),
                    ("pipeline_name", "流水线"),
                ],
            );
            p.block("构建记录", describe(&r["builds"]));
            p.block("部署记录", describe(&r["deployment"]));
            p.block("执行输出", describe(&r["output"]));
            p.block("发版结果", describe(&r["result"]));
            p.block("执行计划", line([s(r, "environment"), s(r, "branches")]));
            for b in arr(r, "builds") {
                let url = s(b, "results_url");
                if !url.is_empty() {
                    p.item(row("查看构建", s(b, "pipeline")), Cmd::Website(url));
                }
            }
            p
        },
    )
    .auto(12)
}
#[cfg(test)]
mod tests {
    use super::*;
    use crate::storage::Session;
    use std::collections::HashMap;
    fn actor(admin: bool) -> Session {
        Session::verified(
            "fixture".into(),
            &json!({"id":1,"role":if admin{"admin"}else{"pm"},"display_name":"测试"}),
            true,
        )
        .unwrap()
    }

    #[test]
    fn card_stages_are_task_specific_and_pauses_match_the_browser() {
        let review = json!({"status":"waiting_merge","delivery_mode":"sichuan_review_local_package","runner_online":true});
        let (labels, at, hot) = milestones(&review);
        assert_eq!(labels[at as usize], "合并");
        assert!(hot && labels.contains(&"构建".into()));
        let (steps, at, active) = milestones(
            &json!({"status":"releasing","delivery_options":["auto_release"],"task_progress":{"stage":"deploy"}}),
        );
        assert_eq!(steps[at as usize], "部署");
        assert!(active);
        assert!(!milestones(&json!({"status":"waiting_input"})).2);
        assert!(!milestones(&json!({"status":"developing","runner_online":false})).2);
        assert_eq!(milestones(&json!({"status":"routing"})).0, ["识别"]);
        assert_eq!(
            milestones(&json!({"status":"developing","task_type":"analysis"})).0,
            ["识别", "拆解", "分析", "交付", "验收"]
        );
    }
    #[test]
    fn manager_navigation_and_permissions_are_scoped() {
        let pm = crate::routes(false);
        let admin = crate::routes(true);
        assert_eq!(pm.len(), 8);
        assert!(pm.iter().any(|(_, page)| page.path == "/api/shared-skills"));
        assert_eq!(admin.len(), 13);
        assert!(
            pm.iter()
                .all(|(_, p)| !p.path.starts_with("/api/admin/") && p.path != "/api/users")
        );
        let page = detail("task");
        let data = json!({"request":{"id":"task","status":"developing","can_manage_request":false,"can_accept":false}});
        let panel = (page.draw)(&data, &actor(false));
        assert!(!panel.buttons.iter().any(|(title, _)| title == "实时输出"));
        assert!(!panel.items.iter().any(|(row, _)| row.title == "取消任务"));
    }
    #[test]
    fn board_separates_active_work_and_scoped_history() {
        let current = json!({"id":"a","work_item_id":1,"status":"developing","title":"在办","project_name":"测试项目"});
        let finished = json!({"id":"b","work_item_id":2,"status":"delivered","title":"已完成"});
        let panel = (home().draw)(
            &json!({"active":[current],"recent":[current,finished]}),
            &actor(false),
        );
        assert_eq!(panel.items.len(), 2);
        assert_eq!(panel.items[0].0.kind, "active");
        assert_eq!(panel.items[0].0.phase, 2);
        assert_eq!(panel.items[1].0.kind, "record");
        assert_eq!(panel.items[1].0.ticket, "#2");
        let Cmd::Page(detail) = &panel.items[1].1 else {
            panic!()
        };
        assert_eq!(detail.path, "/api/requests/b");
        let panel = (home().draw)(&json!({"active":[],"recent":[finished]}), &actor(false));
        assert!(panel.items.iter().all(|(r, _)| r.kind == "record"));
    }

    #[test]
    fn analysis_never_submits_release_options() {
        let Cmd::Call(recipients) = new_task(String::new()) else {
            panic!()
        };
        let Cmd::Form(dialog) =
            (recipients.next)(&json!({"users":[{"id":1,"emails":["pm@example.invalid"]}]}))
        else {
            panic!()
        };
        let mut answers = Answers(HashMap::from([
            ("number".into(), "120".into()),
            ("type".into(), "analysis".into()),
            ("pm@example.invalid".into(), "true".into()),
            ("auto_release".into(), "true".into()),
        ]));
        let blank = |kind: &str| {
            Answers(HashMap::from([
                ("type".into(), kind.to_owned()),
                ("number".into(), " ".into()),
            ]))
        };
        assert!(
            matches!((dialog.apply)(&blank("development")),Ok(Cmd::Page(p)) if p.path=="/api/stories")
        );
        assert!((dialog.apply)(&blank("analysis")).is_err());
        let Cmd::Call(submission) = (dialog.apply)(&answers).unwrap() else {
            panic!()
        };
        assert_eq!(submission.path, "/api/requests");
        assert_eq!(submission.body["delivery_options"], json!([]));
        answers.0.insert("number".into(), "0".into());
        assert!((dialog.apply)(&answers).is_err());
    }
    #[test]
    fn filters_use_scoped_projects_and_only_admin_can_get_account_choices() {
        let response = json!({"projects":[{"name":"示例项目","project_key":"demo"}]});
        for is_admin in [false, true] {
            let p = (records().draw)(&json!({"items":[]}), &actor(is_admin));
            let Cmd::Call(fetch) = &p.buttons[0].1 else {
                panic!()
            };
            assert_eq!(fetch.path, "/api/projects");
            let next = (fetch.next)(&response);
            let cmd = if is_admin {
                let Cmd::Call(accounts) = next else { panic!() };
                assert_eq!(accounts.path, "/api/users");
                (accounts.next)(
                    &json!({"users":[{"id":3,"display_name":"示例用户","username":"demo"}]}),
                )
            } else {
                next
            };
            let Cmd::Form(dialog) = cmd else { panic!() };
            assert!(
                dialog
                    .fields
                    .iter()
                    .any(|f| f.key == "project_key" && f.values.contains(&"demo".into()))
            );
            assert_eq!(
                dialog.fields.iter().any(|f| f.key == "requester_id"),
                is_admin
            );
            let mut fields = HashMap::from([
                ("project_key".into(), "demo".into()),
                ("date_from".into(), "2026-02-30".into()),
            ]);
            assert!((dialog.apply)(&Answers(fields.clone())).is_err());
            fields.insert("date_from".into(), "2026-02-15".into());
            let Cmd::Page(filtered) = (dialog.apply)(&Answers(fields)).unwrap() else {
                panic!()
            };
            assert!(
                filtered
                    .path
                    .ends_with("&project_key=demo&date_from=2026-02-15")
            );
        }
    }
    #[test]
    fn report_filters_and_series_keep_the_underlying_counts() {
        let panel = (crate::admin::analytics().draw)(
            &json!({
                "overview":{"total":8}, "daily_trend":[{"day":"2026-11-26","created":5,"failed":1,"delivered":2}],
                "project_distribution":[{"name":"示例","total":2,"delivered":2,"failed":0}]
            }),
            &actor(true),
        );
        assert_eq!(panel.days.len(), 1);
        assert_eq!(panel.days[0].short_date, "11/26");
        assert_eq!(panel.days[0].created, 5);
        assert_eq!(panel.items.last().unwrap().0.progress, 25);
        let accounts = crate::admin::users();
        let data = json!({"users":[{"id":2,"role":"pm","active":true,"username":"p","pats":[{}]},
                                 {"id":3,"role":"admin","active":true,"username":"a","pats":[]}]});
        let p = (accounts.draw)(&data, &actor(true));
        let Cmd::Form(filter) = &p.buttons[1].1 else {
            panic!()
        };
        let a = Answers(HashMap::from([
            ("role".into(), "pm".into()),
            ("state".into(), "active".into()),
            ("pat".into(), "yes".into()),
        ]));
        let Cmd::Page(filtered) = (filter.apply)(&a).unwrap() else {
            panic!()
        };
        let result = (filtered.draw)(&data, &actor(true));
        assert_eq!(result.items.len(), 1);
        assert_eq!(result.items[0].0.stamp, "PAT 已配置");
    }
    #[test]
    fn batch_release_requires_selection_and_explicit_confirmation() {
        let page = releases();
        let p = (page.draw)(
            &json!({"targets":[{"key":"app", "name":"示例","runner_id":"local","plan_sha256":"frozen"},
                    {"key":"busy","active":true}]}),
            &actor(false),
        );
        let Cmd::Form(first) = &p.buttons[0].1 else {
            panic!()
        };
        assert_eq!(first.fields.len(), 1);
        assert!((first.apply)(&Answers(HashMap::new())).is_err());
        let Cmd::Form(confirm) =
            (first.apply)(&Answers(HashMap::from([("0".into(), "true".into())]))).unwrap()
        else {
            panic!()
        };
        let Cmd::Call(request) = (confirm.apply)(&Answers(HashMap::new())).unwrap() else {
            panic!()
        };
        assert_eq!(request.path, "/api/system-releases/batches");
        assert_eq!(
            request.body["targets"],
            json!([{"target_key":"app","runner_id":"local","plan_sha256":"frozen"}])
        );
    }
}
