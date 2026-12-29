//! Native counterpart of TaskWorkflow and TaskDialog. Build the route from the same
//! receipts as the board, but keep the selected tab separate from the running stage.
use crate::{TaskData, TaskFact, TaskStage, tasks, view::*};
use serde_json::{Value as V, json};
use slint::Model;

fn duration(v: &V) -> String {
    match v["duration_seconds"].as_u64() {
        Some(n) if n >= 86400 => format!("{} 天 {} 小时", n / 86400, n % 86400 / 3600),
        Some(n) if n >= 3600 => format!("{} 小时 {} 分", n / 3600, n % 3600 / 60),
        Some(n) if n >= 60 => format!("{} 分 {} 秒", n / 60, n % 60),
        Some(n) => format!("{n} 秒"),
        None => String::new(),
    }
}
fn date(v: &V, key: &str) -> String {
    when(&json!({"at":v[key]}))
}
fn acceptance_label(r: &V) -> &'static str {
    match r["acceptance_progress"]["status"].as_str() {
        Some("accepted") => "验收通过",
        Some("partial") => "部分通过",
        Some("changes_requested") => "需返修",
        _ => "待验收",
    }
}
fn stage(r: &V, key: &str, short: &str, selected: bool) -> TaskStage {
    let trace = &r["task_trace"];
    let milestones = &trace["milestones"];
    let release = &trace["release"];
    let repos = arr(r, "repository_states");
    let prs = || {
        repos
            .iter()
            .filter(|repo| !first(repo, &["pr_id", "pr_url"]).is_empty())
    };
    let deployment = s(release, "deployment_status");
    let services = arr(r, "deployment_services");
    let (label, code, receipt) = match key {
        "intake" => (
            "识别需求",
            "validate",
            !milestones["tfs.validated"].is_null(),
        ),
        "requirement" => (
            "需求拆解",
            "prepare",
            r["repository_plan"]["status"] == "planned"
                || yes(r, "repository_plan_recorded")
                || !milestones["workspace.plan_recorded"].is_null()
                || !arr(&r["acceptance_progress"], "items").is_empty()
                || !arr(r, "acceptance_ledger").is_empty(),
        ),
        "development" => (
            if short == "分析" {
                "问题分析"
            } else {
                "研发验证"
            },
            "develop",
            false,
        ),
        "submit" => (
            "提交代码",
            "submit",
            !s(r, "commit_hash").is_empty() || !milestones["git.pushed"].is_null(),
        ),
        "merge" => (
            "审核合并",
            "",
            if prs().next().is_some() {
                prs().all(|repo| !s(repo, "merge_commit").is_empty())
            } else {
                !s(r, "merge_commit").is_empty() || !milestones["pr.merged"].is_null()
            },
        ),
        "release" => (
            if short == "构建" {
                "本地构建"
            } else {
                "发版构建"
            },
            "release",
            release["result"] == "succeeded" || !milestones["build.completed"].is_null(),
        ),
        "deploy" => (
            "部署验证",
            "",
            matches!(deployment.as_str(), "deployed" | "already-current")
                || services
                    .iter()
                    .any(|sv| sv["readiness_status"] == "verified"),
        ),
        "delivery" => (
            if r["task_type"] == "analysis" {
                "报告交付"
            } else {
                "交付结果"
            },
            "deliver",
            r["status"] == "delivered",
        ),
        _ => (
            "验收反馈",
            "",
            r["acceptance_progress"]["status"] == "accepted",
        ),
    };
    let step = arr(r, "steps")
        .iter()
        .find(|t| !code.is_empty() && t["step_code"] == code);
    let visible = first(r, &["display_status", "status"]);
    let done = receipt || step.is_some_and(|s| s["status"] == "completed");
    let active = selected && !matches!(visible.as_str(), "delivered" | "cancelled") && !done;
    let (badge, tone) = if key == "acceptance" && r["status"] == "delivered" {
        if done {
            ("任务完成", 1)
        } else {
            (acceptance_label(r), 3)
        }
    } else if key == "deploy" && (deployment == "blocked" || deployment.starts_with("failed")) {
        ("未完成", 2)
    } else if done {
        ("已完成", 1)
    } else if active && matches!(visible.as_str(), "failed" | "rejected") {
        ("未完成", 2)
    } else if active
        && (visible.starts_with("waiting_")
            || matches!(visible.as_str(), "queued" | "runner_disconnected")
            || r["runner_online"] == false)
    {
        ("待处理", 3)
    } else if active {
        ("进行中", 4)
    } else if step.is_some_and(|s| s["status"] == "skipped") {
        ("已跳过", 0)
    } else if key == "deploy" && !services.is_empty() {
        ("待核验", 3)
    } else if r["status"] == "delivered" {
        ("无记录", 0)
    } else {
        ("未开始", 0)
    };
    let timing = &trace["stage_timings"][key];
    let start = date(timing, "started_at");
    TaskStage {
        key: key.into(),
        label: label.into(),
        badge: badge.into(),
        tone,
        active,
        started: start.get(5..).unwrap_or("").into(),
        elapsed: duration(timing).into(),
    }
}

fn summary(r: &V) -> String {
    let state = s(r, "status");
    let mut candidates = Vec::new();
    if matches!(
        state.as_str(),
        "failed" | "rejected" | "waiting_approval" | "waiting_input"
    ) {
        candidates.extend([s(&r["blocker_summary"], "reason"), s(r, "error_message")]);
    }
    if matches!(
        state.as_str(),
        "delivered" | "failed" | "rejected" | "cancelled"
    ) {
        candidates.push(s(r, "result_summary"));
    }
    if r["runner_online"] == false {
        candidates.push(s(r, "display_message"));
    }
    candidates.push(s(&r["task_progress"], "message"));
    if state == "waiting_merge" {
        for repo in arr(r, "repository_states")
            .iter()
            .filter(|t| s(t, "merge_commit").is_empty())
        {
            if repo["pr_validation"]["check_status"] != "passed" {
                candidates.push(s(&repo["pr_validation"], "message"));
            }
        }
    }
    if let Some(last) = arr(r, "assistant_replies").last() {
        candidates.push(first(last, &["message", "text", "content"]));
    }
    candidates.push(first(
        r,
        &[
            "latest_reply",
            "current_activity",
            "result_summary",
            "display_message",
            "status_label",
        ],
    ));
    candidates
        .into_iter()
        .find(|s| !s.trim().is_empty())
        .unwrap_or_default()
}
fn basename(name: &str) -> &str {
    name.rsplit(['/', '\\'])
        .find(|p| !p.is_empty())
        .unwrap_or("交付文件")
}
fn visible_file(file: &V) -> bool {
    let kind = s(file, "kind");
    let name = basename(&s(file, "name")).to_lowercase();
    matches!(
        kind.as_str(),
        "package"
            | "release_artifact"
            | "sql"
            | "config"
            | "rollback_note"
            | "analysis_report"
            | "business_logic_diagram"
            | "menu_link"
    ) && name != "delivery-validation-manifest.json"
        && !(kind == "config"
            && (name == "pom.xml"
                || ["mapper.xml", "mapping.xml", ".view.xml", ".form.xml"]
                    .iter()
                    .any(|suffix| name.ends_with(suffix))))
}
fn artifact(p: &mut Panel, file: &V) {
    let kind = s(file, "kind");
    let name = s(file, "name");
    let ext = s(file, "external_url");
    let id = s(file, "id");
    if kind == "menu_link" {
        let path = if ext.is_empty() { name } else { ext };
        p.item(row("菜单链接", &path).badge("复制", 1), Cmd::Copy(path));
        return;
    }
    let (label, image) = match kind.as_str() {
        "package" => ("交付包", false),
        "sql" => ("SQL 脚本", false),
        "config" => ("配置文件", false),
        "release_artifact" => ("发版产物", false),
        "rollback_note" => ("回退说明", false),
        "analysis_report" => ("问题分析报告", false),
        "merge_screenshot" => ("合并截图", true),
        _ => ("业务逻辑图", true),
    };
    let endpoint = format!("/api/artifacts/{id}");
    let source = if ext.is_empty() {
        endpoint.clone()
    } else {
        ext.clone()
    };
    let mut item = row(basename(&name), label);
    item.kind = "artifact".into();
    // TFS reports the build's artifacts *page*, not the bytes of a package.
    if kind == "release_artifact"
        && url::Url::parse(&ext).is_ok_and(|u| {
            u.path()
                .trim_end_matches('/')
                .to_ascii_lowercase()
                .ends_with("/_build/results")
        })
    {
        p.item(item.badge("查看发版产物", 1), Cmd::Website(ext));
        return;
    }
    let bytes = file["size_bytes"].as_u64().unwrap_or_default();
    if bytes > 0 {
        let size = if bytes >= 1048576 {
            format!("{:.1} MB", bytes as f64 / 1048576.)
        } else if bytes >= 1024 {
            format!("{:.1} KB", bytes as f64 / 1024.)
        } else {
            format!("{bytes} 字节")
        };
        item.sub = format!("{label}   ·   {size}").into();
    }
    let download = Cmd::Download(source, name.clone());
    if (image || yes(file, "previewable")) && !id.is_empty() {
        let mut extra = row(&name, "");
        extra.kind = "download-action".into();
        p.item(extra, download);
        item.download_slot = p.items.len() as i32;
        let preview = if image && !ext.is_empty() {
            ext
        } else {
            format!("{endpoint}?preview=true")
        };
        p.item(item.badge("预览", 1), Cmd::Preview(preview, name, image));
    } else {
        p.item(item.badge("下载", 1), download);
    }
}
fn diagram(p: &mut Panel, r: &V) {
    if !yes(r, "can_generate_business_logic") {
        return;
    }
    let job = &r["business_logic_diagram"];
    let url = format!("/api/requests/{}/business-logic-diagram", s(r, "id"));
    let request = |label: &str, retry: bool| {
        confirm(
            label,
            "由执行器处理，结果随任务归档。",
            "确认",
            post(&url, json!({"retry_mail":retry}), |_| {
                Cmd::Refresh("已排队".into())
            }),
        )
    };
    match job["status"].as_str() {
        Some("completed") => {
            p.btn("查看业务逻辑图", Cmd::Tool("stage:delivery"));
            p.block("业务逻辑说明", s(job, "explanation"));
            if matches!(job["mail_status"].as_str(), Some("failed" | "uncertain")) {
                p.item(
                    row("重发邮件", s(job, "mail_error")),
                    request("重发邮件", true),
                );
            }
        }
        Some("queued" | "running") => p.btn("正在生成业务逻辑图", Cmd::None),
        _ => {
            p.block("生成失败", s(job, "error_message"));
            let label = if job["status"] == "failed" {
                "重新生成业务逻辑图"
            } else {
                "生成业务逻辑图"
            };
            p.btn(label, request(label, false));
        }
    }
}
fn disclosure(p: &mut Panel, title: &str, body: String) {
    if body.trim().is_empty() {
        return;
    }
    let mut entry = row(title, body.lines().next().unwrap_or("")).badge("查看", 0);
    entry.kind = "disclosure".into();
    p.item(entry, read(title, body));
}
fn receipt(p: &mut Panel, r: &V, key: &str, title: &str) {
    let event = &r["task_trace"]["milestones"][key];
    if event.is_object() {
        p.block(title, line([when(event), s(event, "message")]));
    }
}
fn stage_output(p: &mut Panel, r: &V) {
    let mut groups = std::collections::BTreeMap::<&str, Vec<String>>::new();
    let by_code = |code: &str| match code {
        "validate" => "intake",
        "prepare" => "requirement",
        "develop" | "clarify" => "development",
        "submit" => "submit",
        "release" => "release",
        "deliver" => "delivery",
        _ => "",
    };
    for step in arr(r, "steps") {
        let msg = s(step, "message");
        let tab = by_code(&s(step, "step_code"));
        if !tab.is_empty() && !msg.is_empty() {
            groups
                .entry(tab)
                .or_default()
                .push(line([s(step, "name"), msg]));
        }
    }
    for event in arr(r, "events").iter().rev() {
        let kind = s(event, "event_type");
        let tab = match kind.as_str() {
            "task.step" => {
                let metadata = &event["metadata"];
                let parsed = metadata
                    .as_str()
                    .and_then(|v| serde_json::from_str::<V>(v).ok());
                by_code(&s(parsed.as_ref().unwrap_or(metadata), "step"))
            }
            "request.created" | "runner.claimed" | "tfs.validated" => "intake",
            "development.requirements" => "requirement",
            "pr.created" => "submit",
            "devcore.reply" | "devcore.summary" => "development",
            name if name.starts_with("tfs.attachments_") => "intake",
            name if name.starts_with("tfs.delivery") => "delivery",
            name if name.starts_with("pr.java") => "development",
            _ => match kind.split('.').next().unwrap_or_default() {
                "workspace" => "requirement",
                "development" => "development",
                "git" | "verification" => "submit",
                "pr" => "merge",
                "release" | "build" => "release",
                "deployment" => "deploy",
                "delivery" | "mail" => "delivery",
                _ => "",
            },
        };
        if !tab.is_empty() {
            groups
                .entry(tab)
                .or_default()
                .push(line([when(event), s(event, "message")]));
        }
    }
    for (key, entries) in groups {
        p.tab = key;
        disclosure(
            p,
            &format!("阶段输出  ·  {} 条", entries.len()),
            join(entries, "\n\n"),
        );
    }
}
fn details(p: &mut Panel, r: &V, summary: &str, checks: &[V]) {
    p.tab = "overview";
    if summary.chars().count() > 120 {
        disclosure(p, "完整总结", summary.into());
    }
    if !checks.is_empty() {
        p.section("逐项完成与验证");
    }
    for check in checks {
        let title = first(check, &["criterion", "title", "description"]);
        let status = match first(check, &["development_status", "status"]).as_str() {
            "completed" => "已实现",
            "partial" => "部分完成",
            "blocked" => "受阻",
            "not_applicable" => "不适用",
            _ => "",
        };
        let manual = match check["human_status"].as_str() {
            Some("passed") => "人工通过",
            Some("failed") => "人工未通过",
            _ if r["status"] == "delivered" => "待人工验证",
            _ => "",
        };
        let evidence = join(["tests", "evidence", "files"].map(|k| s(check, k)), "\n");
        let sub = line([
            status.into(),
            manual.into(),
            evidence.lines().next().unwrap_or("").to_owned(),
        ]);
        p.item(row(&title, &sub), read(&title, join([sub, evidence], "\n")));
    }
    if arr(r, "joint_children").len() > 1 {
        p.section("联合项目");
        for child in arr(r, "joint_children")
            .iter()
            .filter(|t| t["id"] != r["id"])
        {
            tasks::task_row(p, child);
        }
    }
    p.tab = "intake";
    let collection = first(r, &["tfs_collection_url"]);
    let base = if collection.is_empty() {
        s(&r["policy_snapshot"], "tfs_collection_url")
    } else {
        collection
    };
    if !base.is_empty() {
        let id = s(r, "work_item_id");
        p.item(
            row(format!("查看 TFS #{id}"), s(r, "title")),
            Cmd::Website(format!(
                "{}/_workitems/edit/{id}",
                base.trim_end_matches('/')
            )),
        );
    }
    receipt(p, r, "tfs.validated", "需求校验");
    receipt(p, r, "tfs.attachments_prepared", "需求附件");
    receipt(p, r, "tfs.attachments_partial", "附件提示");
    disclosure(
        p,
        "项目归类依据",
        join(
            arr(r, "classification_summary")
                .iter()
                .map(|item| line([s(item, "project_key"), s(item, "matched_terms")])),
            "\n",
        ),
    );
    p.show(
        r,
        &[
            ("id", "运行编号"),
            ("requester_name", "提交人"),
            ("created_at", "创建时间"),
            ("completed_at", "完成时间"),
        ],
    );
    p.tab = "requirement";
    if !checks.is_empty() {
        p.block(
            "验收范围",
            join(checks.iter().map(|t| s(t, "criterion")), "\n"),
        );
    }
    let raw = s(r, "requirement_summary")
        .replace("&quot;", "\"")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&#39;", "'")
        .replace("&amp;", "&");
    disclosure(p, "需求原文", raw);
    disclosure(p, "仓库计划", describe(&r["repository_plan"]));
    receipt(p, r, "workspace.plan_recorded", "需求拆解");
    p.tab = "development";
    let replies = arr(r, "assistant_replies");
    if let Some(latest) = replies.last() {
        p.block("最新回复", first(latest, &["content", "text", "message"]));
    }
    if replies.len() > 1 {
        disclosure(
            p,
            "历史回复",
            join(
                replies[..replies.len() - 1]
                    .iter()
                    .rev()
                    .map(|t| line([when(t), first(t, &["message", "text", "content"])])),
                "\n\n",
            ),
        );
    }
    let analysis = &r["analysis_result"];
    p.show(
        analysis,
        &[
            ("summary", "分析结论"),
            ("root_cause", "根本原因"),
            ("affected_scope", "影响范围"),
            ("recommended_actions", "建议动作"),
            ("risks", "分析限制与风险"),
        ],
    );
    disclosure(p, "证据链", describe(&analysis["evidence"]));
    let repos = arr(r, "repository_states");
    let repo_name = |repo: &V| first(repo, &["name", "repository_name", "repository"]);
    let changes = join(
        repos
            .iter()
            .chain([r])
            .filter(|t| !arr(t, "changed_files").is_empty())
            .map(|t| {
                join(
                    [
                        repo_name(t),
                        join(arr(t, "changed_files").iter().map(text), "\n"),
                    ],
                    "\n",
                )
            }),
        "\n\n",
    );
    disclosure(p, "改动文件", changes);
    disclosure(
        p,
        "验证明细与历史依据",
        join(
            [
                describe(&r["quality_gate_result"]),
                describe(&r["history_context"]),
            ],
            "\n\n",
        ),
    );
    let records = arr(r, "steps")
        .iter()
        .filter(|e| !s(e, "message").is_empty())
        .map(|e| line([s(e, "name"), s(e, "message")]));
    let events = arr(r, "events")
        .iter()
        .rev()
        .filter(|e| {
            !matches!(
                e["event_type"].as_str(),
                Some("devcore.reply" | "devcore.summary" | "workspace.plan_recorded")
            )
        })
        .map(|e| line([when(e), s(e, "event_type"), s(e, "message")]));
    disclosure(p, "执行记录", join(records.chain(events), "\n\n"));
    p.tab = "submit";
    for repo in repos {
        p.block(
            repo_name(repo),
            line([
                s(repo, "commit_hash"),
                s(repo, "branch"),
                s(repo, "base_branch"),
            ]),
        );
    }
    p.show(r, &[("branch_name", "开发分支"), ("commit_hash", "提交")]);
    receipt(p, r, "git.pushed", "提交记录");
    p.tab = "merge";
    for repo in repos.iter().chain([r]) {
        let link = s(repo, "pr_url");
        if !link.is_empty() {
            p.item(
                row(
                    format!("{} · PR #{}", repo_name(repo), s(repo, "pr_id")),
                    &link,
                ),
                Cmd::Website(link),
            );
        }
        p.block(
            line([repo_name(repo), "合并记录".into()]),
            s(repo, "merge_commit"),
        );
    }
    receipt(p, r, "pr.merged", "合并完成");
    if r["status"] == "waiting_merge" {
        receipt(p, r, "pr.validation_failed", "验证未通过");
    }
    disclosure(p, "Sonar 修复记录", describe(&r["sonar_repairs"]));
    for f in arr(r, "artifacts")
        .iter()
        .filter(|f| f["kind"] == "merge_screenshot")
    {
        artifact(p, f);
    }
    p.tab = "release";
    let release = &r["task_trace"]["release"];
    let builds = release["deliveries"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or(std::slice::from_ref(release));
    for build in builds.iter().filter(|b| !s(b, "build_id").is_empty()) {
        let url = s(build, "results_url");
        let item = row(
            line([
                s(build, "pipeline_name"),
                format!("Build #{}", s(build, "build_id")),
            ]),
            if url.is_empty() { "" } else { "查看构建" },
        )
        .status(&s(build, "result"));
        p.item(
            item,
            if url.is_empty() {
                Cmd::None
            } else {
                Cmd::Website(url)
            },
        );
    }
    receipt(p, r, "build.completed", "构建完成");
    receipt(p, r, "release.started", "发版构建");
    p.tab = "deploy";
    for svc in arr(r, "deployment_services") {
        let url = first(svc, &["url", "access_url", "service_url"]);
        if url.is_empty() {
            continue;
        }
        p.item(
            row(first(svc, &["name", "service_name", "service"]), &url)
                .status(&first(svc, &["readiness_status", "status"])),
            Cmd::Website(url),
        );
    }
    p.tab = "delivery";
    for file in arr(r, "artifacts").iter().filter(|f| visible_file(f)) {
        artifact(p, file);
    }
    diagram(p, r);
    receipt(p, r, "tfs.delivery_completed", "TFS 同步");
    receipt(p, r, "mail.delivery_sent", "交付邮件");
    disclosure(p, "通知收件人", s(r, "notification_emails"));
    p.tab = "acceptance";
    p.block("人工验收", acceptance_label(r));
}

pub fn render(r: &V) -> Panel {
    let delivered = r["status"] == "delivered";
    let analysis = r["task_type"] == "analysis";
    let visible = first(r, &["display_status", "status"]);
    let mut p = Panel::new(
        format!("#{}    {}", s(r, "work_item_id"), s(r, "title")),
        line([
            s(r, "project_name"),
            s(r, "requester_name"),
            s(r, "task_type_label"),
            s(r, "delivery_mode_label"),
            if !s(r, "completed_at").is_empty() {
                format!("完成于 {}", date(r, "completed_at"))
            } else {
                date(r, "created_at")
            },
            duration(r),
        ]),
    );
    p.layout = Layout::Detail;
    p.status = s(r, "status_label");
    if p.status.is_empty() {
        p.status = status(&visible).0.into();
    }
    p.tone = status(&visible).1;
    p.empty = "此阶段暂无记录".into();
    let summary = summary(r);
    let checks = if !arr(&r["acceptance_progress"], "items").is_empty() {
        arr(&r["acceptance_progress"], "items")
    } else {
        arr(r, "acceptance_ledger")
    };
    let overview =
        summary.chars().count() > 120 || !checks.is_empty() || arr(r, "joint_children").len() > 1;
    let (route, pos, _) = tasks::route(r);
    let stages: Vec<_> = route
        .iter()
        .enumerate()
        .map(|(i, (key, label))| stage(r, key, label, i == pos as usize))
        .collect();
    let current = route[pos as usize].0;
    let initial = if delivered {
        if overview { "overview" } else { "delivery" }
    } else {
        current
    };
    let mut facts = vec![];
    let mut fact = |key: &str, label: &str, value: String| {
        facts.push(TaskFact {
            key: key.into(),
            label: label.into(),
            value: value.into(),
        })
    };
    if !delivered {
        fact(current, "当前节点", stages[pos as usize].label.to_string());
    }
    let files = arr(r, "repository_states")
        .iter()
        .map(|t| {
            t["changed_file_count"]
                .as_u64()
                .filter(|n| *n > 0)
                .unwrap_or(arr(t, "changed_files").len() as u64)
        })
        .filter(|n| *n > 0)
        .collect::<Vec<_>>();
    if !files.is_empty() {
        fact(
            "development",
            "实际改动",
            format!("{} 仓库 · {} 文件", files.len(), files.iter().sum::<u64>()),
        );
    }
    let count = arr(r, "artifacts")
        .iter()
        .filter(|f| visible_file(f))
        .count();
    if count > 0 {
        fact(
            "delivery",
            if analysis {
                "分析报告"
            } else {
                "交付产物"
            },
            format!("{count} 项可查看"),
        );
    }
    let services = arr(r, "deployment_services");
    if !analysis && !services.is_empty() {
        fact("deploy", "部署入口", format!("{} 个入口", services.len()));
    }
    if delivered {
        fact("acceptance", "人工验收", acceptance_label(r).into());
    }
    let headline = if delivered {
        if analysis {
            "分析结论"
        } else if arr(r, "joint_children").len() > 1 {
            "当前项目交付摘要"
        } else {
            "交付摘要"
        }
    } else if matches!(
        visible.as_str(),
        "failed"
            | "rejected"
            | "waiting_input"
            | "waiting_approval"
            | "runner_disconnected"
            | "waiting_stage_recovery"
    ) {
        "当前待处理"
    } else {
        "任务进展"
    };
    p.task = TaskData {
        id: s(r, "id").into(),
        initial: initial.into(),
        overview,
        delivered,
        can_ask: yes(r, "can_followup"),
        headline: headline.into(),
        summary: summary
            .lines()
            .collect::<Vec<_>>()
            .join(" ")
            .chars()
            .take(120)
            .collect::<String>()
            .into(),
        stages: model(stages),
        facts: model(facts),
    };
    p.tab = current;
    disclosure(&mut p, "技术详情", s(r, "error_message"));
    details(&mut p, r, &summary, checks);
    stage_output(&mut p, r);
    p
}

pub fn has_tab(p: &Panel, tab: &str) -> bool {
    match tab {
        "overview" => p.task.overview,
        "followup" => p.task.can_ask,
        "actions" => p.items.iter().any(|(r, _)| r.tab == "actions"),
        key => p.task.stages.iter().any(|node| node.key == key),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn delivery_matches_the_browser_and_keeps_secondary_actions() {
        let p = render(&json!({
            "id":"d","status":"delivered","can_followup":true,"delivery_mode":"local_package",
            "artifacts":[
                {"kind":"delivery_manifest","name":"delivery-validation-manifest.json","id":2},
                {"kind":"package","name":"dir/DELIVERY-validation-manifest.json","id":3},
                {"kind":"config","name":"a/Pom.xml","id":4},
                {"kind":"config","name":"dir/routeMapper.xml","id":5},
                {"kind":"release_artifact","name":"Build #23","external_url":"https://example.invalid/project/_build/results?buildId=23"},
                {"kind":"sql","name":"dir/data.sql","id":9,"previewable":true},
                {"kind":"package","name":"app.zip","id":8,"size_bytes":2048},
                {"kind":"menu_link","external_url":"/example","id":1}
            ]
        }));
        assert_eq!(p.task.initial, "delivery");
        assert!(has_tab(&p, "followup"));
        assert!(
            p.task
                .facts
                .iter()
                .any(|f| f.key == "delivery" && f.value == "4 项可查看")
        );
        assert!(
            !p.items
                .iter()
                .any(|(row, _)| row.title.ends_with(".json") || row.title.ends_with(".xml"))
        );
        let (sql, cmd) = p.items.iter().find(|(r, _)| r.title == "data.sql").unwrap();
        assert!(matches!(cmd,Cmd::Preview(path,_,false) if path=="/api/artifacts/9?preview=true"));
        assert!(
            matches!(&p.items[sql.download_slot as usize-1].1,Cmd::Download(path,_) if path=="/api/artifacts/9")
        );
        assert!(
            p.items
                .iter()
                .any(|(_, c)| matches!(c,Cmd::Website(url) if url.ends_with("buildId=23")))
        );
        assert!(
            p.items
                .iter()
                .any(|(_, c)| matches!(c,Cmd::Copy(url) if url=="/example"))
        );
    }
    #[test]
    fn archived_logs_are_grouped_and_the_current_stage_is_independent_of_selection() {
        let p = render(
            &json!({"status":"developing","id":"w","task_type":"analysis",
                "task_trace":{"stage_timings":{"development":{"duration_seconds":92}}},
                "steps":[{"step_code":"validate","status":"completed"}],
                "events":(0..140).map(|i|json!({"event_type":"development.log","message":format!("line {i}")})).collect::<Vec<_>>()
            }),
        );
        assert_eq!(p.task.initial, "development");
        assert!(!has_tab(&p, "submit") && !has_tab(&p, "followup"));
        assert!(
            p.task
                .stages
                .iter()
                .any(|s| s.active && s.label == "问题分析" && s.elapsed == "1 分 32 秒")
        );
        assert_eq!(
            p.items
                .iter()
                .filter(|(r, _)| r.tab == "development")
                .count(),
            2
        );
        let p = render(&json!({"status":"delivered","result_summary":"测试".repeat(101)}));
        assert_eq!(p.task.initial, "overview");
        assert_eq!(p.task.summary.chars().count(), 120);
    }
}
