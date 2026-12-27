//! Cards carry the same slot as the filtered list. A heading never consumes a
//! grid cell or changes the command associated with its children.
use crate::{CardGroup, RowData, view::model};
use slint::SharedString;

fn style(page: &str) -> Option<(&'static str, &'static str)> {
    Some(match page {
        "账号管理" => ("people", "\u{e77b}"),
        "自主项目" => ("projects", "\u{e8b7}"),
        "Skills 共享" => ("skills", "\u{e735}"),
        "创意工坊" => ("studio", "\u{e790}"),
        "主题外观" => ("themes", "\u{e790}"),
        "项目经验" => ("experience", "\u{e82d}"),
        "研发设置" => ("models", "\u{e950}"),
        "系统发版" => ("release", "\u{e7b8}"),
        "桌面设置" => ("settings", ""),
        "个人 PAT" => ("pat", "\u{e72e}"),
        "统计看板" => ("stats", ""),
        _ => return None,
    })
}

pub fn groups(name: &str, rows: &[RowData]) -> Vec<CardGroup> {
    let Some((mode, glyph)) = style(name) else {
        return vec![];
    };
    let mut result = Vec::new();
    let mut label = SharedString::default();
    let mut cards = Vec::new();
    let mut push = |title: &SharedString, items: &mut Vec<RowData>| {
        if items.is_empty() {
            return;
        }
        result.push(CardGroup {
            title: title.clone(),
            mode: mode.into(),
            glyph: glyph.into(),
            cards: model(std::mem::take(items)),
        });
    };
    for row in rows {
        if row.kind == "section" {
            push(&label, &mut cards);
            label = row.title.clone();
        } else {
            cards.push(row.clone());
        }
    }
    push(&label, &mut cards);
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use slint::Model;
    #[test]
    fn filtered_indices_survive_grouping() {
        let rows = vec![
            RowData {
                kind: "section".into(),
                title: "预览".into(),
                slot: 0,
                ..Default::default()
            },
            RowData {
                slot: 1,
                ..Default::default()
            },
            RowData {
                kind: "section".into(),
                title: "已发布".into(),
                slot: 2,
                ..Default::default()
            },
            RowData {
                slot: 3,
                ..Default::default()
            },
        ];
        let groups = groups("Skills 共享", &rows);
        assert_eq!(groups.len(), 2);
        assert_eq!(groups[1].cards.row_data(0).unwrap().slot, 3);
        assert_eq!(groups[0].title, "预览");
        assert_eq!(groups[1].title, "已发布");
    }
    #[test]
    fn lists_and_empty_sections_do_not_create_blank_cards() {
        let rows = vec![RowData {
            kind: "section".into(),
            title: "班组".into(),
            ..Default::default()
        }];
        assert!(groups("自主项目", &rows).is_empty());
        assert!(groups("任务详情", &rows).is_empty());
        assert!(groups("填报历史", &rows).is_empty());
    }
}
