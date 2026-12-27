use crate::view::*;
use reqwest::Method;
use serde_json::{Value as V, json};

const PATH: &str = "/api/shared-skills";

fn request(url: String) -> Cmd {
    post(PATH, json!({"url":url}), |_| {
        Cmd::Refresh("正在读取公开文档，预览仅自己可见。".into())
    })
}
fn detail(item: &V, share: bool) -> Cmd {
    let name = s(item, "name");
    let path = format!("{PATH}/{}", s(item, "id"));
    let link = first(item, &["source", "url"]);
    let delete = confirm(
        "移除技能",
        if item["state"] == "shared" {
            "从团队技能库移除这个技能？"
        } else {
            "删除这条私人预览？"
        },
        "确认移除",
        call(Method::DELETE, &path, V::Null, |_| {
            Cmd::Refresh("已移除".into())
        }),
    );
    if item["state"] == "choose" {
        return form(
            "选择技能",
            "仓库中有多个技能，可分别生成预览。",
            "继续",
            vec![
                select(
                    "file",
                    "文档",
                    options(arr(item, "candidates"), "url", "name"),
                    "",
                ),
                select(
                    "action",
                    "操作",
                    choices(&[("read", "生成所选预览"), ("remove", "移除目录列表")]),
                    "read",
                ),
            ],
            move |a| {
                Ok(if a.string("action") == "remove" {
                    delete.clone()
                } else {
                    request(a.required("file", "技能")?)
                })
            },
        );
    }
    if !matches!(item["state"].as_str(), Some("shared" | "preview")) {
        if item["state"] != "failed" {
            return delete;
        }
        return form(
            "未能生成预览",
            &s(item, "warning"),
            "继续",
            vec![
                field("url", "GitHub 链接", &link),
                select(
                    "action",
                    "操作",
                    choices(&[("retry", "重试"), ("delete", "移除预览")]),
                    "retry",
                ),
            ],
            move |a| {
                if a.string("action") == "delete" {
                    return Ok(delete.clone());
                }
                let url = a.required("url", "链接")?;
                let old = path.clone();
                Ok(post(PATH, json!({"url":url}), move |_| {
                    save(Method::DELETE, &old, V::Null)
                }))
            },
        );
    }
    let preview = item["state"] == "preview";
    let owner = share && yes(item, "mine");
    let usage = s(item, "usage");
    let mut actions = choices(&[("copy", "复制使用方法"), ("source", "在浏览器查看原文")]);
    if owner {
        actions.insert(
            0,
            (
                "publish".into(),
                if preview {
                    "确认分享"
                } else {
                    "保存修改"
                }
                .into(),
            ),
        );
    }
    if yes(item, "can_remove") {
        actions.push(("delete".into(), "移除".into()));
    }
    let mut inputs = if owner {
        vec![
            field("name", "技能名称", &name),
            field("description", "技能描述", s(item, "description")).kind("body"),
            field("usage", "使用方法", &usage).kind("body"),
        ]
    } else {
        vec![
            field(
                "read",
                "技能描述与使用方法",
                format!("{}\n\n{}", s(item, "description"), usage),
            )
            .kind("read"),
        ]
    };
    inputs.push(select(
        "action",
        "操作",
        actions,
        if preview { "publish" } else { "copy" },
    ));
    form(
        if preview { "核对技能" } else { &name },
        &format!("{}  ·  {}\n{}", s(item, "author"), s(item, "engine"), link),
        if preview { "确认并执行" } else { "执行" },
        inputs,
        move |a| {
            Ok(match a.string("action").as_str() {
                "delete" => delete.clone(),
                "source" => Cmd::Website(link.clone()),
                "publish" if owner => save(
                    Method::PUT,
                    &path,
                    json!({"name":a.required("name","技能名称")?,"description":a.required("description","技能描述")?,"usage":a.required("usage","使用方法")?}),
                ),
                _ => {
                    arboard::Clipboard::new()
                        .and_then(|mut c| {
                            c.set_text(if owner {
                                a.string("usage")
                            } else {
                                usage.clone()
                            })
                        })
                        .map_err(|_| "无法访问剪贴板")?;
                    Cmd::Refresh("已复制使用方法".into())
                }
            })
        },
    )
}
pub fn library() -> Page {
    Page::new("Skills 共享", PATH, |v, actor| {
        let items = arr(v, "items");
        let count = items.iter().filter(|i| i["state"] == "shared").count();
        let mut p = Panel::new(
            "Skills 共享",
            format!("团队技能库  ·  {count} 项    选择技能查看说明、复制用法或打开原文"),
        );
        if actor.can("skill-share") {
            p.btn(
                "分享技能",
                form(
                    "分享技能",
                    "粘贴公开仓库、技能目录或 SKILL.md 链接。只读取文档，不安装或执行技能。",
                    "生成预览",
                    vec![field("url", "GitHub 链接", "")],
                    |a| Ok(request(a.required("url", "GitHub 链接")?)),
                ),
            );
        }
        p.empty = if actor.can("skill-share") {
            "还没有人分享技能。点击「分享技能」生成可编辑的预览。"
        } else {
            "团队暂时没有已分享的技能。"
        }
        .into();
        if count != items.len() {
            p.section("我的预览  ·  仅自己可见，保留七天");
        }
        let mut heading = false;
        for item in items {
            let state = match s(item, "state").as_str() {
                "shared" => {
                    if !heading {
                        p.section("团队技能库");
                        heading = true;
                    }
                    s(item, "author")
                }
                "preview" => "核对并分享".into(),
                "failed" => "解析失败".into(),
                "choose" => "选择技能".into(),
                _ => "整理中".into(),
            };
            let title = first(item, &["name", "url"]);
            let label = first(item, &["warning", "description", "url"]);
            p.item(
                row(title, label).note(line([state, s(item, "engine"), when(item)])),
                detail(item, actor.can("skill-share")),
            );
        }
        p
    })
    .auto(5)
}
