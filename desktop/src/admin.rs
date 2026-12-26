use crate::{storage::Preferences, view::*};
use base64::{Engine, engine::general_purpose::STANDARD};
use reqwest::Method;
use rsa::{Oaep, RsaPublicKey, pkcs8::DecodePublicKey, sha2::Sha256};
use serde_json::{Value as V, json};

pub fn users() -> Page {
    Page::new("账号管理", "/api/users", |v, actor| {
        let mut p = Panel::new(
            "账号管理",
            format!(
                "{} 个账号    ·    选择账号可编辑角色、邮箱或重置密码",
                arr(v, "users").len()
            ),
        );
        p.btn("新增账号", edit_user(&V::Null, false));
        for u in arr(v, "users") {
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
        p
    })
}
fn edit_user(u: &V, myself: bool) -> Cmd {
    let id = s(u, "id");
    let create = id.is_empty();
    let mut fields = vec![
        field("username", "用户名", s(u, "username")),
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
                    p.show(
                        t,
                        &[
                            ("routing_title_keywords", "识别别名"),
                            ("delivery_mode", "交付方式"),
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
        for (k, label) in [
            ("project_distribution", "项目分布"),
            ("requester_distribution", "发起人分布"),
            ("daily_trend", "按日趋势"),
            ("status_distribution", "状态分布"),
            ("mode_distribution", "交付方式"),
        ] {
            p.section(label);
            for x in arr(v, k) {
                let count = first(x, &["total", "value", "created"]);
                let desc = if x["delivered"].is_null() {
                    String::new()
                } else {
                    format!("已交付 {}    失败 {}", s(x, "delivered"), s(x, "failed"))
                };
                let name = first(x, &["name", "day"]);
                p.item(
                    row(status(&name).0, desc).badge(format!("{count} 项"), 0),
                    read(&name, describe(x)),
                );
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
pub fn experiences() -> Page {
    experience_page(String::new(), String::new(), 0)
}
fn experience_page(q: String, state: String, offset: i64) -> Page {
    let path = query(
        "/api/admin/project-experiences",
        &[
            ("q", q.clone()),
            ("status", state.clone()),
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
        p.btn(
            "筛选经验",
            form(
                "项目经验",
                "",
                "查询",
                vec![
                    field("q", "关键词", &q),
                    select("state", "状态", all, &state),
                ],
                |f| Ok(experience_page(f.string("q"), f.string("state"), 0).go()),
            ),
        );
        if offset > 0 {
            p.btn(
                "上一页",
                experience_page(q.clone(), state.clone(), offset - 30).go(),
            );
        }
        if offset + 30 < v["total"].as_i64().unwrap_or_default() {
            p.btn(
                "下一页",
                experience_page(q.clone(), state.clone(), offset + 30).go(),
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
                p.block("项目经验", describe(t));
                p
            });
            p.item(
                row(
                    first(x, &["title", "summary", "project_name"]),
                    line([s(x, "project_name"), s(x, "project_key"), s(x, "summary")]),
                )
                .stamp(when(x))
                .status(&s(x, "status")),
                page.go(),
            )
        }
        p
    })
}
pub fn settings(prefs: &Preferences, tray: bool) -> Panel {
    let mut p = Panel::new("桌面设置", "偏好按账号在当前电脑保存");
    let mut fields = vec![
        check("popup", "任务弹窗", prefs.popup),
        check(
            "voice",
            "中文语音播报（只读状态，不读需求内容）",
            prefs.voice,
        ),
    ];
    fields.push(check(
        "motion",
        "减少动态效果（登录短片、角色与波纹）",
        prefs.reduced_motion,
    ));
    if tray {
        fields.push(check(
            "tray",
            "关闭后驻留系统托盘，右键可完全退出",
            prefs.tray,
        ));
    }
    let color = prefs.color.clone();
    p.item(
        row(
            "任务通知与托盘",
            format!(
                "弹窗 {}   ·   语音 {}   ·   托盘 {}",
                toggle(prefs.popup),
                toggle(prefs.voice),
                toggle(prefs.tray)
            ),
        ),
        form(
            "通知与托盘",
            "在首次同步后提醒任务交付、失败及待处理状态。",
            "保存",
            fields,
            move |a| {
                Ok(Cmd::Prefs(Preferences {
                    popup: a.on("popup"),
                    reduced_motion: a.on("motion"),
                    voice: a.on("voice"),
                    tray: a.on("tray"),
                    color: color.clone(),
                }))
            },
        ),
    );
    p.item(
        row("试听中文语音", "使用本机 Windows 中文语音包"),
        Cmd::Tool("preview"),
    );
    p.item(
        row("工作台外观", "选择平台主题和显示偏好"),
        crate::workshop::themes().go(),
    );
    p.item(
        row("个人 TFS 凭据", "由执行器提供公钥，在本机加密后提交"),
        pat().go(),
    );
    p.item(row("快捷键","Ctrl + N  发起任务     Ctrl + F  查找     Ctrl + J  下载     Ctrl + ,  设置"),
        read("快捷键","Ctrl + N     发起任务\nCtrl + 1 / 2     任务总览 / 交付记录\nCtrl + Tab     下一个标签\nCtrl + W     关闭标签\nCtrl + F     查找\nCtrl + J     下载中心\nCtrl + ,     设置\nF5     刷新\nEsc     关闭弹窗"));
    p.item(
        row(
            "在线升级",
            format!(
                "当前版本 {}    ·    检查更新并在原目录安装",
                crate::VERSION.trim()
            ),
        ),
        Cmd::Tool("updates"),
    );
    p.item(
        row("退出登录", "清除此电脑上的会话和任务快照"),
        Cmd::Tool("logout"),
    );
    p
}
fn toggle(b: bool) -> &'static str {
    if b { "开启" } else { "关闭" }
}
fn pat() -> Page {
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
