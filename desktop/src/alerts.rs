use serde::Deserialize;
use std::collections::HashMap;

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
    pub cue: String,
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
            cue: if changes.len() > 1 {
                "batch".into()
            } else {
                status.clone()
            },
            status,
            text,
            task: task.clone(),
        })
    }
}

// PlaySoundW takes a pointer without a length. Only hand it our server's
// canonical mono 24 kHz PCM format, with both sizes checked against the buffer.
fn scale_voice(wav: &mut [u8], volume: u8) -> bool {
    let n = wav.len();
    if !(46..=1_048_576).contains(&n)
        || !n.is_multiple_of(2)
        || &wav[..4] != b"RIFF"
        || wav[4..8] != ((n - 8) as u32).to_le_bytes()
        || &wav[8..40] != b"WAVEfmt \x10\0\0\0\x01\0\x01\0\xc0\x5d\0\0\x80\xbb\0\0\x02\0\x10\0data"
        || wav[40..44] != ((n - 44) as u32).to_le_bytes()
    {
        return false;
    }
    for sample in wav[44..].as_chunks_mut::<2>().0 {
        let value = i32::from(i16::from_le_bytes(*sample)) * i32::from(volume.min(100)) / 100;
        *sample = (value as i16).to_le_bytes();
    }
    true
}

pub fn voice(mut wav: Vec<u8>, volume: u8) -> bool {
    scale_voice(&mut wav, volume) && play(&wav)
}
pub fn silence() {
    unsafe {
        windows_sys::Win32::Media::Audio::PlaySoundW(std::ptr::null(), std::ptr::null_mut(), 0);
    }
}

pub fn passages(text: &str) -> Vec<String> {
    let mut result = Vec::new();
    let mut part = String::new();
    let mut code = false;
    for line in text.lines() {
        if line.trim_start().starts_with("~~~") || line.trim_start().starts_with("\x60\x60\x60") {
            code = !code;
            continue;
        }
        if code {
            continue;
        }
        for ch in line.trim().chars().chain(['\n']) {
            if "*#\x60".contains(ch) {
                continue;
            }
            part.push(ch);
            let n = part.chars().count();
            if n >= 50 || (n >= 24 && "，。？！；\n".contains(ch)) {
                if !part.trim().is_empty() {
                    result.push(part.trim().to_owned());
                }
                part.clear();
            }
        }
    }
    if !part.trim().is_empty() {
        result.push(part.trim().to_owned());
    }
    result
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
    play(&tone(volume))
}

fn play(data: &[u8]) -> bool {
    use windows_sys::Win32::Media::Audio::{PlaySoundW, SND_MEMORY, SND_NODEFAULT, SND_SYNC};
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
    fn reading_splits_unicode_and_skips_code() {
        let parts = passages(&format!(
            "## 测试\n~~~\nprivate\n~~~\n{}",
            "语音".repeat(70)
        ));
        assert!(parts.iter().all(|s| s.chars().count() <= 50));
        assert_eq!(
            parts.join("").replace('\n', ""),
            format!("测试{}", "语音".repeat(70))
        );
    }
    #[test]
    fn cloud_audio_validates_lengths_and_scales_only_samples() {
        let mut data = tone(80);
        let original = data.clone();
        assert!(scale_voice(&mut data, 50));
        assert_eq!(&data[..44], &original[..44]);
        for (a, b) in data[44..]
            .as_chunks::<2>()
            .0
            .iter()
            .zip(original[44..].as_chunks::<2>().0)
        {
            assert_eq!(i16::from_le_bytes(*a), i16::from_le_bytes(*b) / 2);
        }
        assert!(!scale_voice(&mut data[..42], 50));
        for i in [0, 4, 20, 22, 24, 34, 36, 40] {
            let mut bad = original.clone();
            bad[i] ^= 1;
            assert!(!scale_voice(&mut bad, 50));
        }
    }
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
        assert_eq!(n.cue, "batch");
    }
    #[test]
    fn no_free_text_as_speech() {
        assert_eq!(description("<speak>"), None);
    }
}
