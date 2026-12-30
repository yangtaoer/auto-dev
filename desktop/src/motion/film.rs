//! Public login media. One verified file per selection, decoded off the UI thread.
use rand::seq::SliceRandom;
use rsa::sha2::{Digest, Sha256};
use serde::Deserialize;
use slint::{Image, Rgb8Pixel, SharedPixelBuffer};
use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
    sync::{
        LazyLock,
        mpsc::{Receiver, SyncSender, sync_channel},
    },
    time::Duration,
};
use windows::{
    Win32::{
        Media::MediaFoundation::*,
        System::Com::{COINIT_MULTITHREADED, CoInitializeEx, CoUninitialize},
    },
    core::HSTRING,
};

const BASE: &str = "https://auto-dev-oss.oss-cn-chengdu.aliyuncs.com/autodev-static/v1/login";
const STREAM: u32 = MF_SOURCE_READER_FIRST_VIDEO_STREAM.0 as u32;
const WIDTH: usize = 1600;
const HEIGHT: usize = 900;
type Picture = SharedPixelBuffer<Rgb8Pixel>;

#[derive(Deserialize)]
pub(super) struct Clip {
    pub id: String,
    sha256: String,
    bytes: u64,
}

static CLIPS: LazyLock<Vec<Clip>> = LazyLock::new(|| {
    let mut config: serde_json::Value =
        serde_json::from_str(include_str!("../../../app/static/brand-media.json"))
            .expect("brand media manifest");
    serde_json::from_value(config["login"]["clips"].take()).expect("login clips")
});

pub(super) fn choose() -> &'static Clip {
    CLIPS
        .choose(&mut rand::thread_rng())
        .expect("login film selection")
}

impl Clip {
    fn file_name(&self) -> String {
        format!("{}.{}.mp4", self.id, &self.sha256[..20])
    }
    fn cached(&self, file: &Path) -> bool {
        let Ok(mut reader) = fs::File::open(file) else {
            return false;
        };
        if !reader.metadata().is_ok_and(|m| m.len() == self.bytes) {
            return false;
        }
        let mut sha = Sha256::new();
        std::io::copy(&mut reader, &mut sha).is_ok()
            && format!("{:x}", sha.finalize()) == self.sha256
    }
    async fn acquire(&self, dir: &Path) -> Option<PathBuf> {
        let name = self.file_name();
        let file = dir.join(&name);
        if self.cached(&file) {
            return Some(file);
        }
        if cfg!(feature = "local-fixture") {
            return None;
        }
        fs::create_dir_all(dir).ok()?;
        let mut tmp = tempfile::NamedTempFile::new_in(dir).ok()?;
        let client = reqwest::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .connect_timeout(Duration::from_secs(8))
            .timeout(Duration::from_secs(45))
            .build()
            .ok()?;
        let mut response = client.get(format!("{BASE}/{name}")).send().await.ok()?;
        if response.status() != reqwest::StatusCode::OK
            || response.content_length() != Some(self.bytes)
        {
            return None;
        }
        let mut length = 0;
        let mut sha = Sha256::new();
        while let Some(chunk) = response.chunk().await.ok()? {
            length += chunk.len() as u64;
            if length > self.bytes {
                return None;
            }
            tmp.write_all(&chunk).ok()?;
            sha.update(&chunk);
        }
        if length != self.bytes || format!("{:x}", sha.finalize()) != self.sha256 {
            return None;
        }
        tmp.persist(&file).ok()?;
        Some(file)
    }
}

pub(super) struct Film {
    frames: Receiver<Picture>,
    next: Duration,
}

impl Film {
    pub fn start(clip: &'static Clip, dir: PathBuf, runtime: &tokio::runtime::Runtime) -> Self {
        let (tx, frames) = sync_channel(2);
        let handle = runtime.handle().clone();
        std::thread::spawn(move || {
            if let Some(file) = handle.block_on(clip.acquire(&dir)) {
                decode(&file, tx);
            }
        });
        Self {
            frames,
            next: Duration::ZERO,
        }
    }
    pub fn present(&mut self, ui: &crate::Desk, now: Duration) {
        if now >= self.next
            && let Ok(buffer) = self.frames.try_recv()
        {
            ui.set_film(Image::from_rgb8(buffer));
            ui.set_film_ready(true);
            let step = Duration::from_nanos(1_000_000_000 / 24);
            self.next = if now > self.next + step {
                now + step
            } else {
                self.next + step
            };
        }
    }
}

// Media Foundation receives only a previously verified local file. The bounded
// sender blocks when the surface is hidden and disconnects when login closes.
fn decode(file: &Path, tx: SyncSender<Picture>) {
    unsafe {
        if CoInitializeEx(None, COINIT_MULTITHREADED).is_err() {
            return;
        }
        if MFStartup(MF_VERSION, MFSTARTUP_FULL).is_ok() {
            while play_once(file, &tx) == Some(true) {}
            let _ = MFShutdown();
        }
        CoUninitialize();
    }
}

fn play_once(file: &Path, tx: &SyncSender<Picture>) -> Option<bool> {
    unsafe {
        let mut attrs = None;
        MFCreateAttributes(&mut attrs, 1).ok()?;
        let attrs = attrs?;
        attrs
            .SetUINT32(&MF_SOURCE_READER_ENABLE_VIDEO_PROCESSING, 1)
            .ok()?;
        let reader = MFCreateSourceReaderFromURL(&HSTRING::from(file.as_os_str()), &attrs).ok()?;
        let format = MFCreateMediaType().ok()?;
        format.SetGUID(&MF_MT_MAJOR_TYPE, &MFMediaType_Video).ok()?;
        format.SetGUID(&MF_MT_SUBTYPE, &MFVideoFormat_RGB32).ok()?;
        reader.SetCurrentMediaType(STREAM, None, &format).ok()?;
        let output = reader.GetCurrentMediaType(STREAM).ok()?;
        let size = output.GetUINT64(&MF_MT_FRAME_SIZE).ok()?;
        if size != ((WIDTH as u64) << 32 | HEIGHT as u64) {
            return None;
        }
        let stride = output
            .GetUINT32(&MF_MT_DEFAULT_STRIDE)
            .map(|v| v as i32)
            .unwrap_or(-((WIDTH * 4) as i32));
        let mut sent = false;
        loop {
            let mut sample = None;
            let mut flags = 0;
            reader
                .ReadSample(STREAM, 0, None, Some(&mut flags), None, Some(&mut sample))
                .ok()?;
            if flags & MF_SOURCE_READERF_ENDOFSTREAM.0 as u32 != 0 {
                return Some(sent);
            }
            if flags & MF_SOURCE_READERF_ERROR.0 as u32 != 0 {
                return None;
            }
            let Some(sample) = sample else { continue };
            let buffer = sample.ConvertToContiguousBuffer().ok()?;
            let mut ptr = std::ptr::null_mut();
            let mut len = 0;
            buffer.Lock(&mut ptr, None, Some(&mut len)).ok()?;
            // Lock guarantees this contiguous byte range until Unlock. Copy
            // before posting the frame, never carry a COM pointer to Slint.
            // Some H.264 decoders pad 900 visible scanlines to 912 and
            // align row pitch. Never include that padding in the displayed image.
            let pitch = stride.unsigned_abs() as usize;
            let picture = if !ptr.is_null() && pitch >= WIDTH * 4 && len as usize >= pitch * HEIGHT
            {
                let bytes = std::slice::from_raw_parts(ptr, len as usize);
                Some(rgb(bytes, pitch, stride < 0))
            } else {
                None
            };
            buffer.Unlock().ok()?;
            tx.send(picture?).ok()?;
            sent = true;
        }
    }
}

fn rgb(bytes: &[u8], pitch: usize, bottom_up: bool) -> Picture {
    let mut output = Picture::new(WIDTH as u32, HEIGHT as u32);
    for (y, line) in output
        .make_mut_bytes()
        .chunks_exact_mut(WIDTH * 3)
        .enumerate()
    {
        let offset = (if bottom_up { HEIGHT - y - 1 } else { y }) * pitch;
        for (pixel, bgr) in line
            .chunks_exact_mut(3)
            .zip(bytes[offset..].chunks_exact(4))
        {
            pixel.copy_from_slice(&[bgr[2], bgr[1], bgr[0]]);
        }
    }
    output
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn login_cache_requires_the_exact_object_even_when_lengths_match() {
        let dir = tempfile::tempdir().unwrap();
        let clip = Clip {
            id: "test".into(),
            bytes: 5,
            sha256: format!("{:x}", Sha256::digest(b"valid")),
        };
        let file = dir.path().join(clip.file_name());
        assert!(!clip.cached(&file));
        for contents in ["bad", "wrong", "valid"] {
            fs::write(&file, contents).unwrap();
            assert_eq!(clip.cached(&file), contents == "valid");
        }
        assert_eq!(CLIPS.len(), 2);
        assert_ne!(CLIPS[0].file_name(), CLIPS[1].file_name());
    }

    #[test]
    #[cfg(not(feature = "local-fixture"))]
    #[ignore = "downloads the two public OSS films and uses Windows Media Foundation"]
    fn login_oss_decode_matches_posters_and_loops() {
        let runtime = tokio::runtime::Runtime::new().unwrap();
        let dir = tempfile::tempdir().unwrap();
        for clip in CLIPS.iter() {
            let path = runtime
                .block_on(clip.acquire(dir.path()))
                .expect("OSS download");
            assert!(clip.cached(&path));
            let modified = fs::metadata(&path).unwrap().modified().unwrap();
            assert_eq!(runtime.block_on(clip.acquire(dir.path())).unwrap(), path);
            assert_eq!(fs::metadata(&path).unwrap().modified().unwrap(), modified);
            let (tx, rx) = sync_channel(2);
            let worker = std::thread::spawn(move || decode(&path, tx));
            let first = rx
                .recv_timeout(Duration::from_secs(10))
                .expect("first RGB frame");
            let poster = image::open(format!("../app/static/citrus/login-{}.jpg", clip.id))
                .unwrap()
                .into_rgb8();
            let mut error = 0u64;
            for y in (0..HEIGHT).step_by(10) {
                for x in (0..WIDTH).step_by(10) {
                    let i = (y * WIDTH + x) * 3;
                    let p = poster.get_pixel((x * 4 / 5) as u32, (y * 4 / 5) as u32);
                    for c in 0..3 {
                        error += first.as_bytes()[i + c].abs_diff(p[c]) as u64;
                    }
                }
            }
            let mean = error / (WIDTH * HEIGHT * 3 / 100) as u64;
            println!("{} poster mean error {mean}", clip.id);
            assert!(mean < 10, "check stride and channel order");
            for _ in 1..433 {
                rx.recv_timeout(Duration::from_secs(3)).unwrap();
            }
            let again = rx.recv_timeout(Duration::from_secs(5)).expect("loop");
            assert!(again.as_bytes() == first.as_bytes());
            drop(rx);
            worker.join().unwrap();
        }
    }
}
