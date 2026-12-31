use crate::{tasks, view::*};
use reqwest::Method;
use serde_json::{Value as V, json};

pub fn stories() -> Page {
    Page::new("需求助手", "/api/stories", |v, actor| {
        let mut p = Panel::new("需求助手", "梳理需求、确认验收条件，再创建 TFS 用户情景");
        let list = options(arr(v, "projects"), "project_key", "name");
        p.btn("新建需求", start_story(list.clone(), ""));
        p.btn(
            "识别项目",
            form(
                "识别项目",
                "输入需求线索，核对识别结果后再新建。",
                "识别",
                vec![
                    field("text", "描述", "").kind("body"),
                    field("item", "已有编号（可选）", ""),
                ],
                move |f| {
                    let mut body = json!({"text":f.string("text")});
                    if f.number("item") > 0 {
                        body["item"] = f.number("item").into()
                    }
                    let options = list.clone();
                    Ok(post("/api/stories/identify", body, move |r| {
                        start_story(options.clone(), &s(r, "project_key"))
                    }))
                },
            ),
        );
        if actor.admin && actor.can("story-review") {
            p.btn(
                "审阅对话",
                reviews(true, 0, String::new(), String::new()).go(),
            )
        }
        for d in arr(v, "drafts") {
            let number = s(d, "created_item");
            let proj = arr(v, "projects")
                .iter()
                .find(|t| t["project_key"] == d["project_key"])
                .map(|t| s(t, "name"))
                .unwrap_or_default();
            let title = s(d, "title");
            let r = row(
                if number.is_empty() {
                    title
                } else {
                    format!("#{number} {title}")
                },
                proj,
            )
            .stamp(when(d));
            p.item(
                if number.is_empty() {
                    r.badge("草稿", 0)
                } else {
                    r.badge(format!("#{number}"), 1)
                },
                story(&s(d, "id")).go(),
            )
        }
        p.empty = "还没有需求草稿。选择项目开始整理需求。".into();
        p
    })
}
fn start_story(list: Choices, key: &str) -> Cmd {
    form(
        "新建需求",
        "项目决定需求归属及可用的研发资料。",
        "创建草稿",
        vec![select("project", "所属项目", list, key)],
        |a| {
            Ok(post(
                "/api/stories",
                json!({"project_key":a.required("project","所属项目")?}),
                |r| story(&s(r, "id")).go(),
            ))
        },
    )
}
pub(crate) fn story(id: &str) -> Page {
    let url = format!("/api/stories/{id}");
    Page::new("需求草稿",url.clone(),move|v,_|{
        let mut p=Panel::new(s(v,"title"),line([s(v,"project"),format!("修订 {}",s(v,"revision")),when(v)]));
        let doc=&v["document"];let rev=v["revision"].clone();let job=&v["job"];let review=&v["review"];
        let jobs=format!("{url}/jobs");
        let busy=matches!(job["status"].as_str(),Some("queued"|"running"));
        if !s(doc,"title").is_empty() {
            p.btn("复制草稿",Cmd::Copy(draft_text(v)));
        }
        if busy{
            p.btn("停止处理",confirm("停止当前处理","TFS 创建一旦开始不能撤销。","停止",save(Method::POST,format!("{url}/stop"),V::Null)));
        }else if !s(v,"created_item").is_empty(){
            p.btn("发起研发",tasks::new_task(s(v,"created_item")));p.btn("查看 TFS",Cmd::Website(s(v,"item_url")));
        }else if !yes(v,"locked"){
            let questions=arr(v,"pending");
            if !questions.is_empty(){
                let fields=questions.iter().enumerate().map(|(i,q)|field(&i.to_string(),text(q),"").kind("body")).collect::<Vec<_>>();
                let j=jobs.clone();let version=rev.clone();let count=fields.len();
                p.btn("回答待确认项",form("回答待确认问题","请逐项填写。","提交",fields,move|a|{
                    let mut answers=vec![];
                    for i in 0..count{
                        answers.push(json!({"index":i,"answer":a.required(&i.to_string(),&format!("第 {} 项",i+1))?}));
                    }
                    Ok(save(Method::POST,&j,json!({"id":new_id(),"revision":version,"kind":"ask","pending_answers":answers})))
                }));
            }
            let edit=url.clone();let version=rev.clone();
            let mut fields=vec![field("title","标题",s(doc,"title")),field("background","需求背景",s(doc,"background")).kind("body"),
                field("scope","适用范围",s(doc,"scope")).kind("body"),field("checks","验收清单，每行一项",join(arr(doc,"checks").iter().map(text),"\n")).kind("body")];
            if !questions.is_empty(){fields.push(check("resolved","已在草稿中解决全部待确认问题",false));}
            p.btn("编辑草稿",form("编辑需求","保留版本校验，避免覆盖其他终端的修改。","保存",fields,move|a|{
                Ok(save(Method::PATCH,&edit,json!({"revision":version,"resolved":a.on("resolved"),"document":{"title":a.string("title"),"background":a.string("background"),"scope":a.string("scope"),"checks":a.lines("checks")}})))
            }));
            let j=jobs.clone();let version=rev.clone();
            p.btn("导入 TFS",form("导入用户情景","请核对当前草稿和导入的用户情景。","导入",vec![field("item","TFS 编号","")],move|a|{
                if a.number("item")<=0{return Err("请输入有效的 TFS 编号".into())}
                Ok(save(Method::POST,&j,json!({"id":new_id(),"revision":version,"kind":"import","item":a.number("item")})))
            }));
            let epic=yes(review,"needs_epic");
            let fields=if epic{["项目编号","项目名称","项目类型"].iter().map(|k|field(k,*k,"")).collect()}else{vec![]};
            let j=jobs.clone();let version=rev.clone();
            p.btn("核对创建",form("核对 TFS 信息","检查相似需求、创建身份及所属特性，此步骤仅预检。","开始核对",fields,move|a|{
                Ok(save(Method::POST,&j,json!({"id":new_id(),"revision":version,"kind":"review","epic_fields":a.0})))
            }));
            if review["id"].is_string() && review["feature"]["id"].is_number(){
                p.btn("创建用户情景",create_story(review,jobs,&rev,v["imported_id"].is_number()));
            }
        }
        p.block("处理状态",line([s(job,"progress"),s(job,"partial"),s(job,"error_message")]));
        p.block("待确认",join(arr(v,"pending").iter().map(text),"\n"));
        p.block("核对提示",s(v,"blockers"));
        for attachment in arr(v,"files"){
            let path=format!("{url}/assets/{}?revision={rev}",s(attachment,"id"));
            p.item(row(s(attachment,"name"),s(attachment,"note")).badge("移除",2),
                confirm("移除附件",s(attachment,"name"),"移除",save(Method::DELETE,path,V::Null)));
        }
        render_notes(&mut p,v);
        p
    }).auto(5)
}
fn render_notes(p: &mut Panel, v: &V) {
    let doc = &v["document"];
    p.show(
        doc,
        &[
            ("title", "需求标题"),
            ("background", "需求背景"),
            ("scope", "适用范围"),
        ],
    );
    p.block(
        "验收清单",
        join(
            arr(doc, "checks")
                .iter()
                .enumerate()
                .map(|(i, v)| format!("{}. {}", i + 1, text(v))),
            "\n",
        ),
    );
    for m in arr(v, "messages").iter().rev() {
        p.message(
            m["role"] == "user",
            if m["role"] == "user" {
                "提问"
            } else {
                "需求助手"
            },
            first(m, &["text", "content", "answer"]),
        );
    }
}
fn draft_text(v: &V) -> String {
    let doc = &v["document"];
    let mut lines = vec![
        s(doc, "title"),
        String::new(),
        "需求背景".into(),
        s(doc, "background"),
        String::new(),
        "适用范围".into(),
        s(doc, "scope"),
        String::new(),
        "需求与验收".into(),
    ];
    lines.extend(
        arr(doc, "checks")
            .iter()
            .enumerate()
            .map(|(i, check)| format!("{}. {}", i + 1, text(check))),
    );
    if !arr(v, "pending").is_empty() {
        lines.extend([String::new(), "待确认".into()]);
        lines.extend(arr(v, "pending").iter().map(text));
    }
    lines.join("\n")
}

fn review_summary(r: &V) -> String {
    let item = |value: &V| {
        let number = s(value, "id");
        let title = s(value, "title");
        line([
            if number.is_empty() {
                title
            } else {
                format!("#{number} {title}")
            },
            s(value, "state"),
            s(value, "area"),
        ])
    };
    let feature = &r["feature"];
    let mut lines = vec![format!("所属特性　{}", item(feature))];
    if feature["epic"].is_object() {
        lines.push(format!("长篇故事　{}", item(&feature["epic"])));
    }
    let identity = &r["identity"];
    if !s(identity, "name").is_empty() {
        lines.push(format!(
            "TFS 创建人　{} · {}",
            s(identity, "name"),
            if yes(identity, "personal") {
                "本人 PAT"
            } else {
                "平台服务账号"
            }
        ));
    }
    if !arr(r, "duplicates").is_empty() {
        lines.push("相似的未完成需求".into());
        lines.extend(arr(r, "duplicates").iter().map(item));
    } else {
        lines.push("未发现高度相似的活动需求".into());
    }
    lines.join("\n")
}

#[cfg(test)]
mod story_tests {
    use super::*;
    #[test]
    fn clipboard_contents_and_confirmation_use_their_own_fields() {
        let data = json!({
            "document":{"title":"标题","background":"原因","scope":"范围","checks":["甲","乙"]},
            "pending":["是否显示？"],
            "review":{"feature":{"id":23,"title":"所属特性名称"},"identity":{"name":"小江","personal":true},
                "choices":{"迭代路径":["2026-12-5"]}}
        });
        assert_eq!(
            draft_text(&data),
            "标题\n\n需求背景\n原因\n\n适用范围\n范围\n\n需求与验收\n1. 甲\n2. 乙\n\n待确认\n是否显示？"
        );
        let summary = review_summary(&data["review"]);
        assert!(summary.contains("#23 所属特性名称") && summary.contains("小江"));
        assert!(!summary.contains("choices") && !summary.contains("2026-12-5"));
    }
}
fn create_story(r: &V, path: String, rev: &V, imported: bool) -> Cmd {
    let mut fields = vec![field("preview", "核对信息", review_summary(r)).kind("read")];
    let mut names = Vec::new();
    if let Some(values) = r["fields"].as_object() {
        for (k, v) in values {
            let list = arr(&r["choices"], k);
            names.push(k.clone());
            fields.push(if list.is_empty() {
                field(k, k, text(v))
            } else {
                select(
                    k,
                    k,
                    list.iter().map(|v| (text(v), text(v))).collect(),
                    &text(v),
                )
            });
        }
    }
    let duplicate = !arr(r, "duplicates").is_empty();
    let closed = r["feature"]["state"] == "已关闭";
    if duplicate {
        fields.push(check("duplicate", "已核对相似需求，仍需新建", false));
    }
    if imported {
        fields.push(check("as_new", "另建新单，保留原用户情景", false));
    }
    if closed {
        fields.push(check("closed", "确认关联已关闭的特性", false));
    }
    let review = r["id"].clone();
    let revision = rev.clone();
    form(
        "确认创建用户情景",
        "本操作将在 TFS 创建正式记录，请确认范围、身份和字段。",
        "确认创建",
        fields,
        move |a| {
            if (duplicate && !a.on("duplicate"))
                || (imported && !a.on("as_new"))
                || (closed && !a.on("closed"))
            {
                return Err("请核对并明确选择创建选项".into());
            }
            let mut fields = json!({});
            for key in &names {
                fields[key] = a.required(key, key)?.into();
            }
            Ok(save(
                Method::POST,
                &path,
                json!({"id":new_id(),"revision":revision,"review_id":review,"kind":"create","confirmed":true,
            "allow_duplicate":a.on("duplicate"),"as_new":a.on("as_new"),"closed_feature":a.on("closed"),"fields":fields}),
            ))
        },
    )
}

const QA: &str = "/api/project-qa/conversations";
pub fn questions() -> Page {
    chats(String::new(), 0)
}
fn chats(search: String, offset: i64) -> Page {
    Page::new(
        "系统问答",
        query(
            QA,
            &[("search", search.clone()), ("offset", offset.to_string())],
        ),
        move |v, user| {
            let mut p = Panel::new("系统问答", "项目资料问答、图片生成与历史会话");
            p.empty = "未找到会话。可清空搜索或新建会话开始提问。".into();
            p.btn(
                "新建会话",
                get("/api/stories", |v| {
                    let mut list = vec![(String::new(), "自动识别".to_string())];
                    list.extend(options(arr(v, "projects"), "project_key", "name"));
                    form(
                        "新建会话",
                        "",
                        "开始",
                        vec![select("project", "项目", list, "")],
                        |a| {
                            Ok(post(
                                QA,
                                json!({"id":new_id(),"project_key":a.string("project")}),
                                |v| chat(&s(&v["conversation"], "id"), false).go(),
                            ))
                        },
                    )
                }),
            );
            p.btn(
                "新建分组",
                form(
                    "新建分组",
                    "",
                    "保存",
                    vec![field("name", "分组名称", "")],
                    |a| {
                        Ok(save(
                            Method::POST,
                            "/api/project-qa/groups",
                            json!({"name":a.required("name","分组名称")?}),
                        ))
                    },
                ),
            );
            p.btn(
                "搜索会话",
                form(
                    "搜索会话",
                    "",
                    "搜索",
                    vec![field("q", "关键词", &search)],
                    |a| Ok(chats(a.string("q"), 0).go()),
                ),
            );
            if user.admin && user.can("qa-review") {
                p.btn(
                    "审阅对话",
                    reviews(false, 0, String::new(), String::new()).go(),
                )
            }
            if offset > 0 {
                p.btn("上一页", chats(search.clone(), offset - 40).go())
            }
            if yes(v, "has_more") {
                p.btn("下一页", chats(search.clone(), offset + 40).go())
            }
            for item in arr(v, "conversations") {
                let group = arr(v, "groups")
                    .iter()
                    .find(|g| g["id"] == item["group_id"])
                    .map(|g| s(g, "name"))
                    .unwrap_or_default();
                p.item(
                    row(s(item, "title"), line([group, s(item, "project_name")]))
                        .stamp(when(item))
                        .status(&s(item, "latest_status")),
                    chat(&s(item, "id"), false).go(),
                );
            }
            p
        },
    )
}
pub(crate) fn chat(id: &str, review: bool) -> Page {
    let url = format!("{QA}/{id}");
    let path = if review {
        format!("/api/project-qa/review/conversations/{id}")
    } else {
        url.clone()
    };
    Page::new(if review{"问答审阅"}else{"项目会话"},path,move|v,_|{
        let conversation=&v["conversation"];
        let mut p=Panel::new(s(conversation,"title"),if review{"管理员只读审阅"}else{"新消息与处理进度自动同步"});
        let mut attachments=arr(v,"draft_assets").iter().collect::<Vec<_>>();
        if !review{
            let c=conversation.clone();let target=url.clone();
            p.btn("重命名与分组",get(QA,move|result|{
                let mut groups=vec![(String::new(),"不分组".to_string())];groups.extend(options(arr(result,"groups"),"id","name"));
                let edit=target.clone();
                form("编辑会话","","保存",vec![field("title","会话标题",s(&c,"title")),select("group","分组",groups,&s(&c,"group_id"))],move|a|{
                    let g=a.string("group");Ok(save(Method::PATCH,&edit,json!({"title":a.required("title","会话标题")?,"group_id":(!g.is_empty()).then_some(g)})))
                })
            }));
            for file in &attachments{
                p.item(row(s(file,"filename"),"待发送").badge("移除",2),confirm("移除附件",s(file,"filename"),"移除",
                    save(Method::DELETE,format!("{url}/assets/{}",s(file,"id")),V::Null)));
            }
        }
        for turn in arr(v,"turns").iter().rev(){
            let state=s(turn,"status");
            p.message(true,format!("提问    {}",when(turn)),s(turn,"question"));
            p.message(false,format!("助手    {}",status(&state).0),first(turn,&["answer","error_message","progress"]));
            p.block("来源",describe(&turn["sources"]));
            attachments.extend(arr(turn,"inputs"));attachments.extend(arr(turn,"assets"));
            if !review && matches!(state.as_str(),"queued"|"running"|"failed"|"stopped"){
                let (label,key)=if matches!(state.as_str(),"queued"|"running"){("停止回答","stop")}else{("重试回答","retry")};
                p.item(row(label,when(turn)),confirm(label,"将操作当前这一轮问答。",label,
                    save(Method::POST,format!("{url}/turns/{}/actions",s(turn,"id")),json!({"action":key,"attempt":turn["attempt"]}))));
            }
        }
        for file in attachments{
            let name=first(file,&["filename","name"]);
            let path=format!("{url}/assets/{}",s(file,"id"));
            let preview=if s(file,"mime").starts_with("image/"){Cmd::Preview(format!("{path}?review={review}"),name.clone(),true)}
                else{let title=name.clone();get(format!("{path}/preview?review={review}"),move|v|read(&title,describe(v)))};
            p.item(row(&name,"预览附件"),preview);
            p.item(row(&name,"另存文件").badge("下载",1),Cmd::Download(format!("{path}?review={review}&download=true"),name));
        }
        p.empty=if review {"这段会话还没有问答记录。"}else{"点击「提问」开始会话。"}.into();p
    }).auto(if review{0}else{6})
}
pub(crate) fn reviews(story_review: bool, offset: i64, owner: String, search: String) -> Page {
    let base = if story_review {
        "/api/stories/review/conversations"
    } else {
        "/api/project-qa/review/conversations"
    };
    let path = query(
        base,
        &[
            ("offset", offset.to_string()),
            ("owner_id", owner.clone()),
            ("search", search.clone()),
        ],
    );
    Page::new(
        if story_review {
            "需求审阅"
        } else {
            "问答审阅"
        },
        path,
        move |v, _| {
            let mut p = Panel::new(
                if story_review {
                    "需求审阅"
                } else {
                    "问答审阅"
                },
                "管理员只读视图",
            );
            p.empty = "没有符合筛选条件的对话。".into();
            let mut owners = choices(&[("", "全部用户")]);
            owners.extend(options(arr(v, "owners"), "id", "display_name"));
            p.btn(
                "筛选",
                form(
                    "筛选对话",
                    "",
                    "搜索",
                    vec![
                        field("q", "关键词", &search),
                        select("owner", "用户", owners, &owner),
                    ],
                    move |a| Ok(reviews(story_review, 0, a.string("owner"), a.string("q")).go()),
                ),
            );
            if offset > 0 {
                p.btn(
                    "返回首页",
                    reviews(story_review, 0, owner.clone(), search.clone()).go(),
                )
            }
            let conversations = arr(v, "conversations");
            if yes(v, "has_more") {
                p.btn(
                    "下一页",
                    reviews(
                        story_review,
                        offset + conversations.len() as i64,
                        owner.clone(),
                        search.clone(),
                    )
                    .go(),
                )
            }
            for item in conversations {
                let id = s(item, "id");
                let page = if story_review {
                    Page::new("审阅草稿", format!("{base}/{id}"), |v, _| {
                        let mut p = Panel::new(s(&v["conversation"], "title"), "只读");
                        render_notes(&mut p, v);
                        p.block("待确认", s(v, "pending"));
                        p
                    })
                } else {
                    chat(&id, true)
                };
                p.item(
                    row(
                        s(item, "title"),
                        line([
                            first(item, &["owner_name", "display_name", "owner"]),
                            s(item, "project_name"),
                        ]),
                    )
                    .stamp(when(item)),
                    page.go(),
                );
            }
            p
        },
    )
}
