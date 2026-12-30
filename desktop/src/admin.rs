use crate::view::*;
use base64::{Engine, engine::general_purpose::STANDARD};
use reqwest::Method;
use rsa::{Oaep, RsaPublicKey, pkcs8::DecodePublicKey, sha2::Sha256};
use serde_json::{Value as V, json};

pub fn users() -> Page {
    account_list(String::new(), String::new(), String::new())
}
fn account_list(role: String, state: String, pat: String) -> Page {
    Page::new("账号管理", "/api/users", move |v, actor| {
        let mut p = Panel::new("账号管理", "");
        p.btn("新增账号", edit_user(&V::Null, false));
        p.btn(
            "筛选账号",
            form(
                "筛选账号",
                "可同时使用页面搜索查找姓名、用户名或邮箱。",
                "应用筛选",
                vec![
                    select(
                        "role",
                        "角色",
                        choices(&[("", "全部角色"), ("pm", "项目经理"), ("admin", "管理员")]),
                        &role,
                    ),
                    select(
                        "state",
                        "状态",
                        choices(&[
                            ("", "全部状态"),
                            ("active", "启用中"),
                            ("disabled", "已停用"),
                        ]),
                        &state,
                    ),
                    select(
                        "pat",
                        "个人 PAT",
                        choices(&[("", "全部"), ("yes", "已配置"), ("no", "未配置")]),
                        &pat,
                    ),
                ],
                |a| Ok(account_list(a.string("role"), a.string("state"), a.string("pat")).go()),
            ),
        );
        if yes(v, "can_manage_role_menus") {
            p.btn("角色菜单", crate::navigation::role_menus());
        }
        p.btn("菜单权限", crate::navigation::permissions(v, actor));
        if !role.is_empty() || !state.is_empty() || !pat.is_empty() {
            p.btn("清空条件", users().go());
        }
        for u in arr(v, "users") {
            let has_pat = !arr(u, "pats").is_empty();
            if (!role.is_empty() && u["role"] != role)
                || (!state.is_empty() && (state == "active") != yes(u, "active"))
                || (!pat.is_empty() && (pat == "yes") != has_pat)
            {
                continue;
            }
            let who = if u["role"] == "admin" {
                "管理员"
            } else {
                "项目经理"
            };
            p.item(
                row(
                    format!("{}   ·   {}", s(u, "display_name"), s(u, "username")),
                    s(u, "emails"),
                )
                .stamp(if has_pat {
                    "PAT 已配置"
                } else {
                    "PAT 未配置"
                })
                .note(format!(
                    "{who}    ·    任务 {}    ·    已交付 {}    ·    需求草稿 {}",
                    s(u, "tasks"),
                    s(u, "delivered"),
                    s(u, "stories")
                ))
                .badge(
                    if yes(u, "active") {
                        "启用中"
                    } else {
                        "已停用"
                    },
                    if yes(u, "active") { 1 } else { 2 },
                ),
                edit_user(u, u["id"] == actor.id),
            );
        }
        p.subtitle = format!(
            "显示 {} / {} 个账号    ·    选择账号可编辑资料或重置密码",
            p.items.len(),
            arr(v, "users").len()
        );
        p.empty = "没有符合条件的账号，可清空筛选后重试。".into();
        p
    })
}
fn edit_user(u: &V, myself: bool) -> Cmd {
    let id = s(u, "id");
    let create = id.is_empty();
    let mut fields = vec![
        field("username", "用户名", s(u, "username")).group("account"),
        field("name", "姓名", s(u, "display_name")),
        field(
            "emails",
            "通知邮箱，每行一个",
            join(arr(u, "emails").iter().map(text), "\n"),
        )
        .kind("body"),
        field(
            "password",
            if create {
                "初始密码（至少 8 位）"
            } else {
                "重置密码（留空则保留原密码）"
            },
            "",
        )
        .kind("secret"),
    ];
    if !myself {
        fields.push(select(
            "role",
            "账号角色",
            choices(&[("pm", "项目经理"), ("admin", "管理员")]),
            &s(u, "role"),
        ));
        fields.push(check("active", "启用账号", create || yes(u, "active")));
    }
    fields.push(check(
        "qa",
        "允许系统问答访问本机资料",
        yes(u, "qa_local_access"),
    ));
    form(
        if create {
            "新增平台账号"
        } else {
            "编辑账号"
        },
        "停用或重置密码会立即撤销该账号的登录会话。",
        "保存账号",
        fields,
        move |a| {
            let pw = a.value("password");
            if (create || !pw.is_empty()) && pw.chars().count() < 8 {
                return Err("密码至少需要 8 位".into());
            }
            let mut body = json!({"username":a.required("username","用户名")?,"display_name":a.required("name","姓名")?,
            "emails":a.lines("emails"),"role":if myself{"admin".to_string()}else{a.string("role")},
            "active":myself||a.on("active"),"qa_local_access":a.on("qa")});
            if !pw.is_empty() {
                body["password"] = pw.into()
            }
            let write = if create {
                save(Method::POST, "/api/users", body)
            } else {
                save(Method::PUT, format!("/api/users/{id}"), body)
            };
            Ok(if !create && !myself && !a.on("active") {
                confirm(
                    "确认停用账号",
                    format!("将停用 {} 并清除当前会话。", a.string("name")),
                    "停用",
                    write,
                )
            } else {
                write
            })
        },
    )
}

pub fn projects() -> Page {
    Page::new("自主项目", "/api/projects", |v, user| {
        let mut p = Panel::new(
            if user.admin {
                "自主项目"
            } else {
                "支持项目"
            },
            format!(
                "{} 个已启用项目    ·    可搜索项目名和别名",
                arr(v, "projects").len()
            ),
        );
        for proj in arr(v, "projects") {
            let title = s(proj, "name");
            let id = s(proj, "id");
            let open = Page::new(
                "项目信息",
                format!("/api/projects?detail={id}"),
                move |v, actor| {
                    let Some(t) = arr(v, "projects").iter().find(|x| s(x, "id") == id) else {
                        return Panel::new("未找到项目", "请刷新项目列表");
                    };
                    let mut p = Panel::new(s(t, "name"), s(t, "project_key"));
                    p.block("交付方式", status(&s(t, "delivery_mode")).0);
                    p.show(
                        t,
                        &[
                            ("routing_title_keywords", "识别别名"),
                            ("tfs_project", "TFS 项目"),
                            ("tfs_area_path", "区域路径"),
                            ("base_branch", "默认分支"),
                            ("runner_id", "执行器"),
                        ],
                    );
                    if actor.admin {
                        p.block("各仓库分支", describe(&t["repository_base_branches"]));
                        p.block("项目治理", describe(&t["quality_profile"]));
                        p.block("交付策略", describe(&t["artifact_policy"]));
                        for link in arr(t, "repository_tfs_paths") {
                            p.item(row("打开代码仓库", text(link)), Cmd::Website(text(link)));
                        }
                    }
                    p
                },
            );
            p.item(
                row(
                    title,
                    line([s(proj, "project_key"), s(proj, "routing_title_keywords")]),
                )
                .badge(
                    if yes(proj, "simulation_mode") {
                        "模拟"
                    } else {
                        "正式"
                    },
                    1,
                ),
                open.go(),
            );
        }
        p
    })
}
pub fn analytics() -> Page {
    Page::new("统计看板", "/api/admin/analytics", |v, _| {
        let data = &v["overview"];
        let mut p = Panel::new(
            "统计看板",
            format!(
                "交付成功率 {}%    ·    平均用时 {} 秒",
                s(data, "success_rate"),
                s(data, "avg_duration_seconds")
            ),
        );
        for (k, label, t) in [
            ("total", "累计任务", 0),
            ("active", "运行中", 3),
            ("delivered", "已交付", 1),
            ("failed", "失败", 2),
        ] {
            p.metric(label, s(data, k), t)
        }
        for day in arr(v, "daily_trend") {
            let date = s(day, "day");
            let count = |key: &str| day[key].as_i64().unwrap_or(0).clamp(0, i32::MAX as i64) as i32;
            p.days.push(crate::Volume {
                day: date.clone().into(),
                short_date: date
                    .chars()
                    .skip(5)
                    .collect::<String>()
                    .replace('-', "/")
                    .into(),
                created: count("created"),
                delivered: count("delivered"),
                failed: count("failed"),
            });
        }
        for (k, label) in [
            ("project_distribution", "项目分布"),
            ("requester_distribution", "发起人分布"),
            ("status_distribution", "状态分布"),
            ("mode_distribution", "交付方式"),
        ] {
            if arr(v, k).is_empty() {
                continue;
            }
            p.section(label);
            for x in arr(v, k) {
                let count = first(x, &["total", "value", "created"]);
                let desc = if x["delivered"].is_null() {
                    String::new()
                } else if x["failed"].is_null() {
                    format!("已交付 {}", s(x, "delivered"))
                } else {
                    format!("已交付 {}    失败 {}", s(x, "delivered"), s(x, "failed"))
                };
                let name = first(x, &["name", "day"]);
                let mut r = row(status(&name).0, desc).badge(format!("{count} 项"), 0);
                let n = count.parse::<f64>().unwrap_or_default();
                let total = data["total"].as_f64().unwrap_or_default();
                r.progress = if total > 0. {
                    (100. * n / total).round().clamp(0., 100.) as i32
                } else {
                    0
                };
                r.kind = "share".into();
                p.item(r, read(status(&name).0, describe(x)));
            }
        }
        p
    })
}
pub fn models() -> Page {
    let path = "/api/admin/model-settings";
    Page::new("研发设置", path, move |v, _| {
        let active = &v["settings"];
        let mut p = Panel::new(
            "研发设置",
            format!(
                "当前配置    {}  /  {}  /  {}",
                s(active, "model"),
                s(active, "effort"),
                s(active, "service_tier")
            ),
        );
        p.empty = "暂未收到执行器上报的可用模型。".into();
        p.btn("语音音色", Cmd::Page(voice_settings()));
        for m in arr(v, "models") {
            let name = s(m, "model");
            let opts = arr(m, "efforts")
                .iter()
                .map(|v| (text(v), text(v)))
                .collect();
            let mut speeds = choices(&[("default", "标准")]);
            if arr(m, "service_tiers")
                .iter()
                .any(|tier| tier == "priority")
            {
                speeds.push(("priority".into(), "Fast".into()));
            }
            let dialog = form(
                "设置研发模型",
                &name,
                "保存",
                vec![
                    select("effort", "思考深度", opts, &s(active, "effort")),
                    select("tier", "运行速度", speeds, &s(active, "service_tier")),
                ],
                {
                    let name = name.clone();
                    move |a| {
                        Ok(save(
                            Method::PUT,
                            path,
                            json!({"model":name,"effort":a.string("effort"),"service_tier":a.string("tier")}),
                        ))
                    }
                },
            );
            p.item(
                row(&name, s(m, "efforts")).badge(
                    if active["model"] == name {
                        "使用中"
                    } else {
                        "配置"
                    },
                    1,
                ),
                dialog,
            );
        }
        p
    })
}
fn voice_settings() -> Page {
    let path = "/api/admin/voice-settings";
    Page::new("语音音色", path, move |v, _| {
        let active = s(v, "voice");
        let mut panel = Panel::new(
            "语音音色",
            format!(
                "千问 3.1   ·   当前音色 {}   ·   点击下方音色试听，保存后网页与桌面端同步生效",
                s(v, "label")
            ),
        );
        if v["configured"] == true {
            panel.btn(
                "设置全局音色",
                form(
                    "设置全局音色",
                    "用于小橙子互动和任务提醒。每位用户可单独开关播报。",
                    "应用到两端",
                    vec![select(
                        "voice",
                        "千问 3.1 音色",
                        options(arr(v, "voices"), "id", "label"),
                        &active,
                    )],
                    move |a| Ok(save(Method::PUT, path, json!({"voice":a.string("voice")}))),
                ),
            );
        } else {
            panel.block("语音服务未配置", "请先在服务端配置阿里云百炼密钥。");
        }
        for entry in arr(v, "voices") {
            let key = s(entry, "id");
            let action = if key == active {
                "当前 · 试听"
            } else {
                "试听"
            };
            panel.item(
                row(s(entry, "label"), s(entry, "style"))
                    .badge(action, if key == active { 1 } else { 0 }),
                Cmd::PreviewVoice(key),
            );
        }
        panel
    })
}
pub fn experiences() -> Page {
    experience_page(String::new(), String::new(), String::new(), 0)
}
fn experience_page(q: String, state: String, project: String, offset: i64) -> Page {
    let path = query(
        "/api/admin/project-experiences",
        &[
            ("q", q.clone()),
            ("status", state.clone()),
            ("project_id", project.clone()),
            ("offset", offset.to_string()),
        ],
    );
    Page::new("项目经验", path, move |v, _| {
        let mut p = Panel::new("项目经验", format!("共 {} 条记录", s(v, "total")));
        for k in ["candidate", "verified", "deprecated"] {
            p.metric(status(k).0, s(&v["counts"], k), status(k).1)
        }
        let statuses = choices(&[
            ("candidate", "候选"),
            ("verified", "已验证"),
            ("deprecated", "已停用"),
        ]);
        let mut all = choices(&[("", "全部")]);
        all.extend(statuses.clone());
        let (term, filter, selected) = (q.clone(), state.clone(), project.clone());
        p.btn(
            "筛选经验",
            get_catalog(move |catalog| {
                form(
                    "项目经验",
                    "",
                    "查询",
                    vec![
                        field("q", "关键词", &term),
                        select("state", "状态", all.clone(), &filter),
                        select(
                            "project",
                            "所属项目",
                            project_choices(catalog, "id", &selected),
                            &selected,
                        ),
                    ],
                    |f| {
                        Ok(experience_page(
                            f.string("q"),
                            f.string("state"),
                            f.string("project"),
                            0,
                        )
                        .go())
                    },
                )
            }),
        );
        if !q.is_empty() || !state.is_empty() || !project.is_empty() {
            p.btn("清空条件", experiences().go());
        }
        p.empty = "未找到匹配的项目经验，可调整关键词、项目或状态。".into();
        if offset > 0 {
            p.btn(
                "上一页",
                experience_page(q.clone(), state.clone(), project.clone(), offset - 30).go(),
            );
        }
        if offset + 30 < v["total"].as_i64().unwrap_or_default() {
            p.btn(
                "下一页",
                experience_page(q.clone(), state.clone(), project.clone(), offset + 30).go(),
            );
        }
        for x in arr(v, "items") {
            let path = format!("/api/admin/project-experiences/{}", s(x, "id"));
            let states = statuses.clone();
            let page = Page::new("经验详情", path.clone(), move |v, _| {
                let t = &v["experience"];
                let mut p = Panel::new(
                    first(t, &["title", "summary", "project_name"]),
                    status(&s(t, "status")).0,
                );
                let url = path.clone();
                p.btn("调整状态",form("调整经验状态","","确认保存",vec![select("status","状态",states.clone(),&s(t,"status")),field("reason","原因","").kind("body")],
                    move|a|Ok(save(Method::PATCH,&url,json!({"status":a.string("status"),"reason":a.required("reason","变更原因")?})))));
                p.show(
                    t,
                    &[
                        ("project_name", "所属项目"),
                        ("scope_summary", "适用范围"),
                        ("implementation_summary", "实施摘要"),
                        ("verification_label", "验证说明"),
                    ],
                );
                let mut other = t.clone();
                if let Some(fields) = other.as_object_mut() {
                    for key in [
                        "title",
                        "project_name",
                        "scope_summary",
                        "implementation_summary",
                        "verification_label",
                        "id",
                        "request_id",
                        "project_id",
                        "revisions",
                    ] {
                        fields.remove(key);
                    }
                }
                p.block("经验依据", describe(&other));
                p.block("变更记录", describe(&t["revisions"]));
                p
            });
            p.item(
                row(
                    first(x, &["title", "summary", "project_name"]),
                    line([
                        s(x, "project_name"),
                        first(x, &["scope_summary", "summary", "implementation_summary"]),
                    ]),
                )
                .stamp(when(x))
                .status(&s(x, "status")),
                page.go(),
            )
        }
        p
    })
}
pub fn settings(wallpaper: bool) -> Panel {
    let mut p = Panel::new(
        "桌面设置",
        "自动保存    ·    启动选项跟随 Windows 用户，其余按账号保存",
    );
    if wallpaper {
        p.item(
            row("工作台外观", "选择平台主题和显示偏好"),
            crate::workshop::themes().go(),
        );
    }
    p.item(
        row("个人 TFS 凭据", "由执行器提供公钥，在本机加密后提交"),
        pat().go(),
    );
    p.item(row("快捷键","Ctrl + N  发起任务     Ctrl + F  查找     Ctrl + J  下载     Ctrl + ,  设置"),
        read("快捷键","Ctrl + N     发起任务\nCtrl + 1 / 2     任务总览 / 交付记录\nAlt + ←     返回上一页\nCtrl + F     查找\nCtrl + J     下载中心\nCtrl + ,     设置\nF5     刷新\nEsc     关闭弹窗"));
    p.item(
        row("退出登录", "清除此电脑上的会话和任务快照"),
        Cmd::Tool("logout"),
    );
    p
}
pub fn pat() -> Page {
    let path = "/api/me/story-pat";
    Page::new("个人 PAT", path, move |v, _| {
        let mut p = Panel::new("个人 TFS 凭据", "凭据以执行器公钥加密，不保存到离线缓存。");
        p.empty = "未找到已配置 TFS 集合的执行器。".into();
        for item in arr(v, "workers") {
            let worker = item.clone();
            let rid = s(item, "runner");
            let uid = v["user"].clone();
            let mut fields = vec![field("pat", "个人访问令牌", "").kind("secret")];
            if yes(item, "intranet") {
                fields.push(check("consent", "允许执行器连接所列内网 HTTP 集合", false));
            }
            let edit = form(
                "设置个人 PAT",
                &s(item, "collections"),
                "加密保存",
                fields,
                move |a| {
                    let pat = a.required("pat", "令牌")?;
                    if yes(&worker, "intranet") && !a.on("consent") {
                        return Err("请先确认内网集合访问范围".into());
                    }
                    let clear = json!({"user":uid,"runner":worker["runner"],"collections":worker["collections"],"intranet":a.on("consent"),"pat":pat});
                    let key = STANDARD
                        .decode(s(&worker, "spki"))
                        .ok()
                        .and_then(|b| RsaPublicKey::from_public_key_der(&b).ok())
                        .ok_or("执行器公钥不可用，请刷新")?;
                    let encrypted = key
                        .encrypt(
                            &mut rand::rngs::OsRng,
                            Oaep::new_with_label::<Sha256, _>("AutoDev story PAT v1"),
                            clear.to_string().as_bytes(),
                        )
                        .map_err(|_| "加密失败，请检查令牌长度和公钥")?;
                    Ok(save(
                        Method::PUT,
                        path,
                        json!({"runner":worker["runner"],"key_id":worker["key_id"],"envelope":STANDARD.encode(encrypted)}),
                    ))
                },
            );
            p.item(
                row(&rid, s(item, "collections")).badge(
                    if yes(item, "changed") {
                        "需更新"
                    } else if yes(item, "configured") {
                        "已设置"
                    } else {
                        "未设置"
                    },
                    0,
                ),
                edit,
            );
            if yes(item, "configured") {
                p.item(
                    row("删除凭据", &rid),
                    confirm(
                        "删除此执行器的个人 PAT",
                        &rid,
                        "删除",
                        save(Method::DELETE, path, json!({"runner":rid})),
                    ),
                );
            }
        }
        p
    })
}
