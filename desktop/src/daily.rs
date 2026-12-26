use crate::view::*;
use reqwest::Method;
use serde_json::{Value as V, json};

fn roles() -> Choices {
    choices(&[("研发", "研发"), ("项目经理", "项目经理"), ("运维", "运维")])
}
fn kinds() -> Choices {
    choices(&[("任务", "任务"), ("用户情景", "用户情景")])
}
fn profile(v: &V) -> Cmd {
    let c = &v["config"];
    let rev = v["revision"].clone();
    let parent = c["parents"].clone();
    let mut fields = vec![
        select("role", "工作身份", roles(), &s(c, "role")),
        select(
            "project",
            "所属项目",
            options(arr(v, "projects"), "project_key", "name"),
            &s(c, "project_key"),
        ),
        select("kind", "工作项类型", kinds(), &s(c, "kind")),
    ];
    fields.extend(options_fields(
        c,
        &c["parents"][s(c, "project_key")][s(c, "kind")],
    ));
    fields.extend([
        field(
            "time",
            "自动执行时间（北京时间）",
            if c["time"].is_string() {
                s(c, "time")
            } else {
                "17:30".into()
            },
        ),
        check("weekends", "跳过周末", c["skip_weekends"] != false),
        check("holidays", "跳过法定节假日", c["skip_holidays"] != false),
        check("makeup", "补班日执行", yes(c, "makeup")),
    ]);
    form(
        "填报设置",
        "更改配置后需重新核对自动计划。父项编号应与当前选择的项目和类型一致。",
        "保存",
        fields,
        move |f| {
            let key = f.required("project", "项目")?;
            let mut parents = parent.clone();
            if !parents.is_object() {
                parents = json!({})
            }
            parents[&key][f.string("kind")] = json!(f.number("parent"));
            let mut config = options_data(f)?;
            config.as_object_mut().unwrap().remove("parent");
            config["parents"] = parents;
            config["project_key"] = key.into();
            config["time"] = f.string("time").into();
            config["skip_weekends"] = f.on("weekends").into();
            config["skip_holidays"] = f.on("holidays").into();
            config["makeup"] = f.on("makeup").into();
            Ok(call(
                Method::PUT,
                "/api/daily/profile",
                json!({"config":config,"revision":rev}),
                |_| today().go(),
            ))
        },
    )
}
fn options_fields(v: &V, parent: &V) -> Vec<Input> {
    vec![
        field("parent", "TFS 父项编号", text(parent)),
        field(
            "hours",
            "工时",
            if v["hours"].is_number() {
                s(v, "hours")
            } else {
                "8".into()
            },
        ),
        field("activity", "活动类型", s(v, "activity")),
        check("close", "创建任务后自动关闭", yes(v, "close_task")),
    ]
}
fn options_data(a: &Answers) -> Result<V, String> {
    let hours = a
        .string("hours")
        .parse::<f64>()
        .map_err(|_| "请输入有效的工时")?;
    if !(0.0 < hours && hours <= 24.0) {
        return Err("工时应大于 0 且不超过 24".into());
    }
    Ok(
        json!({"role":a.string("role"),"kind":a.string("kind"),"parent":a.number("parent"),"hours":hours,
        "activity":a.string("activity"),"close_task":a.string("kind")=="任务"&&a.on("close")}),
    )
}
fn edit(v: &V, date: &str, project: &str) -> Cmd {
    let entry = &v["entry"];
    let config = &v["config"];
    let version = entry["revision"].as_i64().unwrap_or(0);
    let opts = if entry["options"].is_object() {
        &entry["options"]
    } else {
        config
    };
    let parent = if opts["parent"].is_number() {
        &opts["parent"]
    } else {
        &config["parents"][project][s(opts, "kind")]
    };
    let mut fields = vec![
        select("role", "身份", roles(), &s(opts, "role")),
        select("kind", "类型", kinds(), &s(opts, "kind")),
    ];
    fields.extend(options_fields(opts, parent));
    let doc = &entry["document"];
    let day = date.to_string();
    let key = project.to_string();
    fields.extend([
        field("raw", "原始工作记录", s(entry, "raw")).kind("body"),
        field("title", "工作项标题", s(doc, "title")),
        field("body", "工作内容", s(doc, "body")).kind("body"),
        field(
            "checks",
            "用户情景验收条件，每行一项",
            join(arr(doc, "checks").iter().map(text), "\n"),
        )
        .kind("body"),
    ]);
    form(
        "编辑日报",
        &format!("{date}    ·    {project}    保存后可整理、核对并提交。"),
        "保存草稿",
        fields,
        move |a| {
            let options = options_data(a)?;
            let body = json!({"revision":version,"project_key":key,"day":day,"options":options,"raw":a.string("raw"),
            "document":{"title":a.string("title"),"body":a.string("body"),"checks":a.lines("checks")}});
            Ok(save(Method::PUT, "/api/daily/entry", body))
        },
    )
}

pub fn today() -> Page {
    report(String::new(), String::new())
}
fn report(day: String, project: String) -> Page {
    Page::new("每日填报",query("/api/daily",&[("day",day.clone()),("project_key",project.clone())]),move|v,_|{
        let c=&v["config"];let entry=&v["entry"];
        let key=if project.is_empty(){s(c,"project_key")}else{project.clone()};
        let date=if day.is_empty(){s(v,"today")}else{day.clone()};
        let project_name=arr(v,"projects").iter().find(|t|t["project_key"]==key).map(|t|s(t,"name")).unwrap_or_else(||key.clone());
        let mut p=Panel::new("每日填报",line([date.clone(),project_name,s(c,"role"),if yes(v,"enabled"){"已启用自动填报".into()}else{"手动填报".into()}]));
        let rev=v["revision"].as_i64().unwrap_or_default();
        if !c["role"].is_string(){
            p.btn("设置工作身份",profile(v));p.empty="请先设置工作身份、项目与工作项类型。".into();return p;
        }
        let state=s(entry,"state");
        if entry["job"]["id"].is_string(){
            p.btn("处理进度",job(&s(&entry["job"],"id"),"entry",rev,c).go());
        }else if state=="uncertain"{p.btn("核对原单",entry_action(entry,"verify",false))}
        else if state=="close_failed"{p.btn("重试关闭",confirm("重试关闭","只会关闭已创建的原任务。","确认",entry_action(entry,"close",true)))}
        else if !entry["item_id"].is_number(){
            p.btn("填写日报",edit(v,&date,&key));
            if entry["id"].is_string(){
                let item=entry.clone();
                p.btn("整理内容",form("整理日报","交给执行器整理已保存的工作记录。","开始整理",vec![check("use","使用本人已确认模板",false)],move|a|{
                    let path=format!("/api/daily/entries/{}/organize",s(&item,"id"));
                    Ok(save(Method::POST,path,json!({"revision":item["revision"],"use_template":a.on("use")})))
                }));
                p.btn("核对 TFS",entry_action(entry,"review",false));
                if entry["review"]["title"].is_string(){
                    let next=entry_action(entry,"submit",true);
                    p.btn("创建工作项",form("确认写入 TFS","将按以下身份、父项和内容创建正式工作项。","确认创建",
                        vec![field("preview","提交内容",format!("{}\n{}",describe(&entry["review"]),describe(&entry["document"]))).kind("read")],move|_|Ok(next.clone())));
                }
            }
        }
        p.btn("切换日期",form("查询日报","","打开",vec![field("date","日期 YYYY-MM-DD",&date),select("key","项目",options(arr(v,"projects"),"project_key","name"),&key)],|a|Ok(report(a.string("date"),a.string("key")).go())));
        p.btn("填报设置",profile(v));
        p.btn("历史记录",history(date.chars().take(7).collect()).go());
        if entry.is_object(){
            p.block("填报状态",line([status(&state).0.into(),s(entry,"message"),s(entry,"mail")]));
            if !s(entry,"item_url").is_empty(){p.item(row(format!("查看 TFS #{}",s(entry,"item_id")),"打开对应工作项"),Cmd::Website(s(entry,"item_url")))}
            p.block("工作内容",describe(&entry["document"]));
            p.block("核对结果",describe(&entry["review"]));p.block("工作记录",s(entry,"raw"));
        }
        p.section("个人模板与自动计划");
        let k=format!("{}/{}",s(c,"role"),s(c,"kind"));
        let template=if v["templates"][&k].is_object(){&v["templates"][&k]}else{&v["defaults"][&k]};
        p.item(row("编辑填报模板",&k),template_editor(template,rev,c));
        let config=c.clone();let draft=template.clone();
        p.item(row("AI 解析模板","用自然语言描述期望的栏目与格式"),form("描述模板需求","","解析",vec![field("request","格式要求","").kind("body")],move|a|{
            let payload=json!({"project_key":config["project_key"],"role":config["role"],"kind":config["kind"],"template":draft,"messages":[a.required("request","格式要求")?]});
            let prefs=config.clone();
            Ok(post("/api/daily/parse",payload,move|v|job(&s(v,"id"),"parse",rev,&prefs).go()))
        }));
        let config=c.clone();
        p.item(row("查询父项","从 TFS 查询可用父项编号"),form("查找父项","","查询",vec![field("q","标题或编号","")],move|a|{
            let prefs=config.clone();
            Ok(post("/api/daily/lookup",json!({"project_key":config["project_key"],"kind":config["kind"],"search":a.string("q")}),
                move|r|job(&s(r,"id"),"lookup",rev,&prefs).go()))
        }));
        if yes(v,"enabled"){
            p.item(row("暂停自动填报",format!("当前执行时间 {}（北京时间）",s(c,"time"))),confirm("暂停自动填报","仅停用当前账号的自动计划。","暂停",save(Method::POST,"/api/daily/pause",json!({"revision":rev}))));
        }else{
            let prefs=c.clone();
            p.item(row("核对自动计划","预览触发时间和模板，需另行确认启用"),post("/api/daily/plan",json!({"revision":rev}),move|r|job(&s(r,"id"),"plan",rev,&prefs).go()));
        }
        p.block("近期计划",describe(&v["schedule"]));p.block("执行回执",describe(&v["run"]));
        p
    }).auto(15)
}
fn entry_action(entry: &V, kind: &str, confirmed: bool) -> Cmd {
    let path = format!("/api/daily/entries/{}/{kind}", s(entry, "id"));
    save(
        Method::POST,
        path,
        json!({"revision":entry["revision"],"confirmed":confirmed}),
    )
}
fn job(id: &str, kind: &'static str, rev: i64, config: &V) -> Page {
    let c = config.clone();
    let plan_id = id.to_string();
    Page::new("日报处理",format!("/api/daily/jobs/{id}"),move|v,_|{
        let r=&v["result"];
        let mut p=Panel::new("日报处理",line([status(&s(v,"status")).0.into(),s(v,"message")]));
        if kind=="parse"&&r["template"].is_object(){p.btn("核对模板",template_editor(&r["template"],rev,&c));}
        if kind=="plan"&&v["status"]=="completed"{
            p.btn("确认启用自动创建",confirm("启用定时填报",format!("每天北京时间 {} 按当前计划自动在 TFS 创建一条{}并发送邮件，无需逐日确认。",s(&c,"time"),s(&c,"kind")),"确认启用",
                call(Method::POST,"/api/daily/enable",json!({"revision":rev,"plan_id":plan_id,"confirmed":true}),|_|today().go())));
        }
        p.btn("返回填报",today().go());p.block("处理结果",describe(r));p.block("计划配置",describe(&c));p
    }).auto(5)
}
fn history(month: String) -> Page {
    Page::new(
        "填报历史",
        query("/api/daily/history", &[("month", month.clone())]),
        move |v, _| {
            let mut p = Panel::new("填报历史", &month);
            p.btn(
                "选择月份",
                form(
                    "选择月份",
                    "",
                    "查询",
                    vec![field("m", "月份 YYYY-MM", &month)],
                    |a| Ok(history(a.string("m")).go()),
                ),
            );
            p.empty = "本月还没有填报记录，可以切换月份查看。".into();
            for t in arr(v, "records") {
                p.item(
                    row(
                        line([
                            s(t, "day"),
                            first(t, &["title", "project_name", "project_key"]),
                        ]),
                        s(t, "message"),
                    )
                    .status(&s(t, "state")),
                    report(s(t, "day"), s(t, "project_key")).go(),
                );
            }
            p
        },
    )
}
fn template_editor(t: &V, rev: i64, c: &V) -> Cmd {
    let role = c["role"].clone();
    let kind = c["kind"].clone();
    let mut inputs = vec![
        field("title", "标题规则", s(t, "title")),
        field("instruction", "整理要求", s(t, "instruction")).kind("body"),
        select(
            "style",
            "段落格式",
            choices(&[
                ("numbered", "编号"),
                ("blocks", "分段"),
                ("lines", "逐行"),
                ("brackets", "括号"),
            ]),
            &s(t, "style"),
        ),
    ];
    for n in 0..12 {
        let section = &t["sections"][n];
        inputs.push(field(
            &format!("name{n}"),
            format!("第 {} 栏（留空跳过）", n + 1),
            s(section, "name"),
        ));
        inputs.push(select(
            &format!("src{n}"),
            "内容来源",
            choices(&[
                ("input", "工作记录"),
                ("records", "平台记录"),
                ("fixed", "固定文字"),
            ]),
            &s(section, "source"),
        ));
        inputs.push(field(
            &format!("text{n}"),
            "固定内容或补充说明",
            s(section, "text"),
        ));
        if kind == "用户情景" {
            inputs.push(check(
                &format!("check{n}"),
                "设为验收条件",
                yes(section, "acceptance"),
            ));
        }
    }
    form(
        "填报模板",
        "调整后预览，通过核对再保存模板。",
        "预览",
        inputs,
        move |a| {
            let mut parts = Vec::new();
            for n in 0..12 {
                let name = a.string(&format!("name{n}"));
                if name.is_empty() {
                    continue;
                }
                parts.push(json!({"name":name,"source":a.string(&format!("src{n}")),"text":a.string(&format!("text{n}")),"acceptance":a.on(&format!("check{n}"))}));
            }
            let data = json!({"role":role,"kind":kind,"template":{"title":a.required("title","标题")?,"style":a.string("style"),"instruction":a.string("instruction"),"sections":parts}});
            Ok(post(
                "/api/daily/template-preview",
                data.clone(),
                move |r| {
                    let mut body = data.clone();
                    body["revision"] = rev.into();
                    body["confirmed"] = true.into();
                    form(
                        "确认模板",
                        "保存后需要重新核对自动计划。",
                        "确认保存",
                        vec![field("preview", "示例", describe(r)).kind("read")],
                        move |_| {
                            Ok(call(
                                Method::PUT,
                                "/api/daily/template",
                                body.clone(),
                                |_| today().go(),
                            ))
                        },
                    )
                },
            ))
        },
    )
}
