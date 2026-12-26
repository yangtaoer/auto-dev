use serde::Deserialize;
use std::collections::HashMap;
use windows::{
    Win32::{
        Media::Speech::{
            ISpeechVoice, SVSFIsNotXML, SVSFPurgeBeforeSpeak, SVSFlagsAsync, SpVoice,
            SpeechVoiceSpeakFlags,
        },
        System::Com::{CLSCTX_INPROC_SERVER, CoCreateInstance},
    },
    core::{BSTR, Result},
};

#[derive(Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    Admin,
    Pm,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Task {
    id: String,
    status: String,
}

#[derive(Debug, Deserialize)]
#[serde(tag = "action", rename_all = "camelCase", deny_unknown_fields)]
pub enum Command {
    SignedOut {},
    Preferences {
        tray: bool,
    },
    PreviewVoice {},
    Snapshot {
        account: u64,
        role: Role,
        tasks: Vec<Task>,
        popup: bool,
        voice: bool,
    },
}

#[derive(Default)]
pub struct Watch {
    owner: Option<(u64, Role)>,
    states: HashMap<String, String>,
}

fn description(status: &str) -> Option<&'static str> {
    Some(match status {
        "delivered" => "任务已交付，请查收。",
        "waiting_merge" => "有任务正在等待合并。",
        "waiting_input" => "有任务需要补充信息。",
        "waiting_approval" => "有任务需要确认。",
        "waiting_retry" | "waiting_stage_recovery" | "waiting_analysis_sync" => "有任务需要处理。",
        "failed" => "任务执行失败，请查看详情。",
        "rejected" => "有任务已被驳回。",
        _ => return None,
    })
}

pub struct Notice {
    pub text: String,
    pub task: String,
}

impl Watch {
    pub fn update(&mut self, account: u64, role: Role, tasks: Vec<Task>) -> Option<Notice> {
        // Treat first login and scope changes as a baseline. Only keep opaque IDs and states in RAM.
        let owner = (account, role);
        let current = self.owner.as_ref() == Some(&owner);
        self.owner = Some(owner);
        let mut changes = Vec::new();
        let mut next = HashMap::new();
        for Task { id, status } in tasks.into_iter().take(100) {
            if id.len() != 36 || !id.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-') {
                continue;
            }
            if current
                && self.states.get(&id) != Some(&status)
                && let Some(text) = description(&status)
            {
                changes.push((id.clone(), text));
            }
            next.insert(id, status);
        }
        self.states = next;
        let (task, first) = changes.first()?;
        let text = if changes.len() > 1 {
            format!("有 {} 项任务状态更新，请查看工作台。", changes.len())
        } else {
            (*first).into()
        };
        Some(Notice {
            text,
            task: task.clone(),
        })
    }
}

// SAPI runs on the WebView's COM apartment. Never pass arbitrary page text or SSML to it.
#[derive(Default)]
pub struct Speaker(Option<ISpeechVoice>);

impl Speaker {
    pub fn say(&mut self, text: &str) -> Result<()> {
        unsafe {
            if self.0.is_none() {
                let voice: ISpeechVoice = CoCreateInstance(&SpVoice, None, CLSCTX_INPROC_SERVER)?;
                let voices = voice.GetVoices(&BSTR::from("Language=804"), &BSTR::default())?;
                voice.putref_Voice(&voices.Item(0)?)?;
                self.0 = Some(voice);
            }
            let flags =
                SpeechVoiceSpeakFlags(SVSFlagsAsync.0 | SVSFPurgeBeforeSpeak.0 | SVSFIsNotXML.0);
            self.0.as_ref().unwrap().Speak(&BSTR::from(text), flags)?;
            Ok(())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn tasks(states: &[&str]) -> Vec<Task> {
        states
            .iter()
            .enumerate()
            .map(|(i, s)| Task {
                id: format!("aaaaaaaa-aaaa-aaaa-aaaa-{i:012}"),
                status: (*s).into(),
            })
            .collect()
    }

    #[test]
    fn first_load_switches_and_unchanged_states_are_silent() {
        let mut w = Watch::default();
        assert!(w.update(1, Role::Pm, tasks(&["failed"])).is_none());
        assert!(w.update(1, Role::Pm, tasks(&["failed"])).is_none());
        assert!(w.update(1, Role::Admin, tasks(&["delivered"])).is_none());
        assert!(w.update(2, Role::Pm, tasks(&["waiting_input"])).is_none());
        assert!(w.update(2, Role::Pm, tasks(&["developing"])).is_none());
        let n = w.update(2, Role::Pm, tasks(&["delivered"])).unwrap();
        assert!(n.text.contains("交付"));
        assert!(w.update(2, Role::Pm, tasks(&["delivered"])).is_none());
        assert!(
            w.update(2, Role::Pm, tasks(&["failed", "waiting_input"]))
                .unwrap()
                .text
                .contains("2 项")
        );
    }

    #[test]
    fn no_free_text_or_arbitrary_commands() {
        for message in [
            r#"{"action":"previewVoice","text":"run"}"#,
            r#"{"action":"open","url":"file:///C:/"}"#,
        ] {
            assert!(serde_json::from_str::<Command>(message).is_err());
        }
        assert_eq!(description("<speak>"), None);
    }
}
