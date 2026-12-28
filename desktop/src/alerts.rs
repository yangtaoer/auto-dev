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
    pub status: String,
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
        // Mixed batches should never play a celebration over a failure.
        let status = changes
            .iter()
            .filter_map(|(key, _)| self.states.get(key))
            .max_by_key(|v| match v.as_str() {
                "failed" | "rejected" => 2,
                "delivered" => 0,
                _ => 1,
            })?
            .clone();
        Some(Notice {
            status,
            text,
            task: task.clone(),
        })
    }
}

// SAPI runs on the main window's COM apartment. Never pass arbitrary page text or SSML to it.
#[derive(Default)]
pub struct Speaker(Option<ISpeechVoice>);

impl Speaker {
    pub fn say(&mut self, text: &str, volume: u8) -> Result<()> {
        unsafe {
            if self.0.is_none() {
                let voice: ISpeechVoice = CoCreateInstance(&SpVoice, None, CLSCTX_INPROC_SERVER)?;
                let voices = voice.GetVoices(&BSTR::from("Language=804"), &BSTR::default())?;
                voice.putref_Voice(&voices.Item(0)?)?;
                self.0 = Some(voice);
            }
            self.0.as_ref().unwrap().SetVolume(volume.min(100).into())?;
            let flags =
                SpeechVoiceSpeakFlags(SVSFlagsAsync.0 | SVSFPurgeBeforeSpeak.0 | SVSFIsNotXML.0);
            self.0.as_ref().unwrap().Speak(&BSTR::from(text), flags)?;
            Ok(())
        }
    }
}

// A short damped notification sound. Scale only our own PCM samples, never the mixer.
fn tone(volume: u8) -> Vec<u8> {
    const RATE: u32 = 24000;
    const N: u32 = RATE * 2 / 5;
    const LEN: u32 = N * 2;
    let mut data = Vec::with_capacity(44 + LEN as usize);
    data.extend(b"RIFF");
    data.extend((36 + LEN).to_le_bytes());
    data.extend(b"WAVEfmt ");
    data.extend(16u32.to_le_bytes());
    data.extend([1, 0, 1, 0]);
    data.extend(RATE.to_le_bytes());
    data.extend((RATE * 2).to_le_bytes());
    data.extend([2, 0, 16, 0]);
    data.extend(b"data");
    data.extend(LEN.to_le_bytes());
    for i in 0..N {
        let t = i as f32 / RATE as f32;
        let phase = std::f32::consts::TAU * 820.0 * t;
        let envelope = (t * 200.).min(1.) * (-13.0 * t).exp() * ((0.4 - t) * 50.).min(1.);
        let sound = phase.sin() + 0.22 * (phase * 2.035).sin();
        let sample = 190.0 * volume.min(100) as f32 * sound * envelope;
        data.extend((sample as i16).to_le_bytes());
    }
    data
}

pub fn chime(volume: u8) -> bool {
    use windows_sys::Win32::Media::Audio::{PlaySoundW, SND_MEMORY, SND_NODEFAULT, SND_SYNC};
    let data = tone(volume);
    // Synchronous only on the audio worker. Keep the entire buffer alive during playback.
    unsafe {
        PlaySoundW(
            data.as_ptr().cast(),
            std::ptr::null_mut(),
            SND_SYNC | SND_MEMORY | SND_NODEFAULT,
        ) != 0
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn tone_scales_in_app_only() {
        let pcm = |v| {
            tone(v)[44..]
                .as_chunks::<2>()
                .0
                .iter()
                .map(|b| i16::from_le_bytes([b[0], b[1]]).abs())
                .max()
                .unwrap()
        };
        let data = tone(65);
        assert_eq!(&data[..4], b"RIFF");
        assert_eq!(data.len(), 19244);
        assert_eq!(pcm(0), 0);
        assert!(pcm(50) > 1000 && pcm(100) > pcm(50));
        assert_eq!(pcm(100), pcm(255));
    }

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
    fn mixed_updates_prioritize_attention_over_celebrations() {
        let mut w = Watch::default();
        assert!(
            w.update(1, Role::Pm, tasks(&["developing", "developing"]))
                .is_none()
        );
        let n = w
            .update(1, Role::Pm, tasks(&["delivered", "failed"]))
            .unwrap();
        assert_eq!(n.status, "failed");
    }
    #[test]
    fn no_free_text_as_speech() {
        assert_eq!(description("<speak>"), None);
    }
}
