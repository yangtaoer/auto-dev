use crate::view::*;
use reqwest::Method;
use serde_json::{Value as V, json};

pub fn themes() -> Page {
    Page::new("主题外观", "/api/ui/themes", |v, _| {
        let mut p = Panel::new(
            "工作台外观",
            "应用平台配色到本机侧栏，同时同步网页端外观偏好",
        );
        for theme in arr(v, "themes") {
            let t = theme.clone();
            let action = get("/api/me/appearance", move |v| {
                let a = &v["appearance"];
                let id = s(&t, "id");
                let rail = if t["mode"] == "dark" {
                    s(&t["tokens"], "skin-sidebar")
                } else {
                    s(&t["tokens"], "skin-ink")
                };
                form(
                    &s(&t, "name"),
                    &s(&t, "subtitle"),
                    "应用主题",
                    vec![
                        select(
                            "size",
                            "网页字号",
                            choices(&[("normal", "标准"), ("large", "较大")]),
                            &s(a, "font_size"),
                        ),
                        select(
                            "density",
                            "网页版面",
                            choices(&[("compact", "紧凑"), ("comfortable", "舒适")]),
                            &s(a, "density"),
                        ),
                        select(
                            "motion",
                            "网页动效",
                            choices(&[("full", "完整"), ("reduced", "减少"), ("static", "静态")]),
                            &s(a, "motion"),
                        ),
                    ],
                    move |f| {
                        let hex = rail.clone();
                        Ok(call(
                            Method::PUT,
                            "/api/me/appearance",
                            json!({"theme_id":id,"font_size":f.string("size"),
                            "density":f.string("density"),"motion":f.string("motion")}),
                            move |_| Cmd::Theme(hex.clone()),
                        ))
                    },
                )
            });
            let mut card = row(s(theme, "name"), s(theme, "subtitle")).badge(
                if theme["mode"] == "dark" {
                    "深色"
                } else {
                    "浅色"
                },
                0,
            );
            let palette = &theme["tokens"];
            card.kind = "swatch".into();
            card.swatch_bg = crate::color(&s(palette, "skin-bg"));
            card.swatch_face = crate::color(&s(palette, "skin-surface"));
            card.swatch_rail = crate::color(&s(palette, "skin-sidebar"));
            card.swatch_text = crate::color(&s(palette, "skin-ink"));
            card.swatch_accent = crate::color(&s(palette, "skin-accent"));
            p.item(card, action);
            let preview = s(theme, "preview");
            if preview.starts_with("/api/workshop/assets/") {
                p.item(
                    row("预览主题", s(theme, "name")),
                    Cmd::Preview(preview, "预览".into(), true),
                );
            }
        }
        p
    })
}
pub fn studio() -> Page {
    Page::new("创意工坊","/api/workshop",|v,_|{
        let mut p=Panel::new("创意工坊",if yes(v,"runner_online"){"执行器在线"}else{"执行器离线，近期作品仍可查看"});
        p.btn("新建作品",get("/api/ui/themes",|v|{
            let list=arr(v,"themes").iter().filter(|t|!yes(t,"is_custom")).map(|t|(s(t,"id"),s(t,"name"))).collect();
            form("新建作品","基于系统主题设计工作台背景。","创建",vec![field("name","作品名",""),select("theme","基础主题",list,"mint-garden")],|a|
                Ok(post("/api/workshop",json!({"name":a.required("name","作品名")?,"base_theme_id":a.string("theme"),"idempotency_key":new_id()}),
                    |v|design(&s(&v["design"],"id")).go())))
        }));
        p.btn("主题外观",themes().go());
        p.btn("主题排行",Page::new("主题排行","/api/workshop/usage",|v,_|{
            let mut p=Panel::new("主题排行","使用人数与启用次数");
            for t in arr(v,"rankings"){p.item(row(s(t,"name"),line([s(t,"author"),format!("启用 {} 次",s(t,"activations"))])).badge(format!("{} 人",s(t,"users")),1),Cmd::None)}
            p.block("使用记录",describe(&v["history"]));p
        }).go());
        p.btn("推荐邮件",form("推荐邮件","","保存",vec![check("mail","接收创意工坊推荐邮件",yes(v,"recommendations_enabled"))],|a|
            Ok(save(Method::PUT,"/api/workshop/mail-preference",json!({"enabled":a.on("mail")})))));
        p.empty="还没有作品。点击「新建作品」选择基础主题，开始设计。".into();
        for t in arr(v,"items"){
            p.item(row(s(t,"name"),s(t,"author")).stamp(when(t)).status(&s(t,"status")),design(&s(t,"id")).go());
        }
        p
    }).auto(25)
}
fn design(id: &str) -> Page {
    let url = format!("/api/workshop/designs/{id}");
    Page::new("作品详情",url.clone(),move |v,_|{
        let t=&v["design"];
        let can_edit=yes(t,"can_edit");
        let mut p=Panel::new(s(t,"name"),line([s(t,"author"),status(&s(t,"status")).0.into(),when(t)]));
        p.empty=if can_edit {"选择「继续设计」描述想法，或先添加参考图。"}else{"这个作品还没有可见的设计稿。"}.into();
        if can_edit {
            let mut inputs=vec![field("prompt","描述希望的设计效果","").kind("body")];
            if !s(t,"approved_design_id").is_empty(){inputs.push(check("production","基于已确认设计继续制作",false));}
            let mut ids=vec![];
            for asset in arr(t,"assets").iter().rev(){
                let id=s(asset,"id");
                inputs.push(check(&id,format!("参考图    {}",s(asset,"name")),false));ids.push(id);
            }
            let rounds=format!("{url}/rounds");
            p.btn("继续设计",form("设计新一轮","最多可选择 5 张参考图。","提交制作",inputs,move|a|{
                let refs:Vec<_>=ids.iter().filter(|id|a.on(id)).collect();
                if refs.len()>5{return Err("最多可选择 5 张参考图".into())}
                Ok(save(Method::POST,&rounds,json!({"stage":if a.on("production"){"production"}else{"design"},"description":a.required("prompt","设计说明")?,"reference_ids":refs,"idempotency_key":new_id()})))
            }));
            p.btn("添加参考图",upload(Method::POST,format!("{url}/references"),V::Null));
            for (label,cmd,version,condition) in [
                ("确认设计","approve_design","current_revision_id",t["status"]=="design_review"),
                ("发布作品","publish","current_revision_id",t["status"]=="production_review"),
                ("分享给所有人","share","live_revision_id",!yes(t,"is_public")),
                ("发送推荐邮件","recommend","live_revision_id",yes(t,"is_public"))]{
                if condition && !s(t,version).is_empty(){
                    let warning=if cmd=="recommend"{"会向已订阅的用户发送作品推荐邮件。"}else{"确认对所选作品执行此操作？"};
                    p.btn(label,confirm(label,warning,label,save(Method::POST,format!("{url}/actions"),json!({"action":cmd,"revision_id":t[version],"idempotency_key":new_id()}))));
                }
            }
        }
        for a in arr(t,"assets").iter().rev(){
            p.item(row(s(a,"name"),format!("{} × {}",s(a,"width"),s(a,"height"))).badge("预览",1),Cmd::Preview(s(a,"url"),s(a,"name"),true));
            p.item(row(format!("保存 {}",s(a,"name")),"下载图片"),Cmd::Download(s(a,"url"),s(a,"name")));
        }
        for j in arr(t,"jobs").iter().rev(){
            p.block(s(j,"question"),first(j,&["answer","progress","error_message"]));
            if can_edit && j["status"]=="failed" {
                p.item(row("重试此轮",when(j)),confirm("重新生成","将重新提交制作请求。","确认重试",
                    save(Method::POST,format!("/api/workshop/jobs/{}/retry",s(j,"id")),idempotent())));
            }
        }
        p
    }).auto(10)
}
