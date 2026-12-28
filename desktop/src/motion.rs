//! Bounded login film decoder and a single playback clock for every visible surface.
//! No rendering work continues when a window is minimized or sent to the tray.
use crate::{Desk, shell, storage::DesktopMotion};
use slint::{ComponentHandle, Image, Rgb8Pixel, SharedPixelBuffer};
use std::{
    sync::mpsc::{Receiver, SyncSender, sync_channel},
    time::{Duration, Instant},
};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    IsWindowVisible, SPI_GETCLIENTAREAANIMATION, SystemParametersInfoW,
};

const FRAMES: usize = 240;
const FRAME_RATE: u128 = 24;
type Picture = SharedPixelBuffer<Rgb8Pixel>;

fn offsets(data: &[u8]) -> Option<Vec<usize>> {
    let mut result: Vec<_> = data
        .windows(3)
        .enumerate()
        .filter_map(|(i, b)| (b == [0xff, 0xd8, 0xff]).then_some(i))
        .collect();
    if result.len() != FRAMES || result.first() != Some(&0) || !data.ends_with(&[0xff, 0xd9]) {
        return None;
    }
    result.push(data.len());
    Some(result)
}

struct Film {
    request: SyncSender<usize>,
    frames: Receiver<Picture>,
    last: Option<usize>,
}
impl Film {
    fn start() -> Self {
        let (request, jobs) = sync_channel::<usize>(1);
        let (deliver, frames) = sync_channel(1);
        std::thread::spawn(move || {
            let Ok(exe) = std::env::current_exe() else {
                return;
            };
            let path = exe.with_file_name("login.mjpg");
            if !std::fs::metadata(&path).is_ok_and(|m| m.len() < 32 * 1024 * 1024) {
                return;
            }
            let Ok(data) = std::fs::read(path) else {
                return;
            };
            let Some(index) = offsets(&data) else { return };
            while let Ok(n) = jobs.recv() {
                let jpeg = &data[index[n]..index[n + 1]];
                let reader = image::ImageReader::with_format(
                    std::io::Cursor::new(jpeg),
                    image::ImageFormat::Jpeg,
                );
                if reader.into_dimensions().ok() != Some((942, 810)) {
                    return;
                }
                let Ok(frame) = image::load_from_memory_with_format(jpeg, image::ImageFormat::Jpeg)
                else {
                    return;
                };
                let pixels = frame.into_rgb8();
                if deliver
                    .send(SharedPixelBuffer::clone_from_slice(
                        pixels.as_raw(),
                        942,
                        810,
                    ))
                    .is_err()
                {
                    break;
                }
            }
        });
        Self {
            request,
            frames,
            last: None,
        }
    }
    fn present(&mut self, ui: &Desk, pos: usize) {
        if let Ok(buffer) = self.frames.try_recv() {
            ui.set_film(Image::from_rgb8(buffer));
            ui.set_film_ready(true);
        }
        if Some(pos) != self.last && self.request.try_send(pos).is_ok() {
            self.last = Some(pos);
        }
    }
}

fn animations_allowed() -> bool {
    let mut setting = 1i32;
    unsafe {
        SystemParametersInfoW(
            SPI_GETCLIENTAREAANIMATION,
            0,
            (&mut setting as *mut i32).cast(),
            0,
        );
    }
    setting != 0
}

pub struct Clock {
    pub actor: crate::companion::Player,
    elapsed: Duration,
    last: Instant,
    film: Option<Film>,
    system: bool,
    next_settings: Instant,
}
impl Default for Clock {
    fn default() -> Self {
        Self {
            actor: Default::default(),
            elapsed: Duration::ZERO,
            last: Instant::now(),
            film: None,
            system: true,
            next_settings: Instant::now(),
        }
    }
}
impl Clock {
    pub fn advance(&mut self, ui: &Desk, now: Instant, mode: DesktopMotion) {
        let reduced = mode == DesktopMotion::Still;
        let eco = mode == DesktopMotion::Eco;
        if now >= self.next_settings {
            self.system = animations_allowed();
            self.next_settings = now + Duration::from_secs(5);
        }
        let dt = now.saturating_duration_since(self.last);
        let gpu = ui.global::<crate::Studio>().get_ready() && ui.get_signed_in();
        let interval = if eco && ui.get_signed_in() {
            30
        } else if gpu {
            7
        } else if ui.get_signed_in() {
            24
        } else {
            16
        };
        if dt < Duration::from_millis(interval) {
            return;
        }
        self.last = now;
        let visible = ui.window().is_visible()
            && !ui.window().is_minimized()
            && shell::handle(ui.window()).is_some_and(|h| unsafe { IsWindowVisible(h) != 0 });
        if !ui.get_signed_in() {
            self.actor.reset();
        }
        let animate = visible && self.system && !reduced;
        if animate != ui.get_play_motion() {
            ui.set_play_motion(animate);
        }
        if (ui.get_signed_in() || !self.system || reduced) && self.film.take().is_some() {
            ui.set_film_ready(false);
            ui.set_film(Image::default());
        }
        if !animate {
            return;
        }
        self.elapsed += dt.min(Duration::from_millis(100));
        ui.set_clock((self.elapsed.as_micros() % 3_600_000_000) as f32 * 0.000001);
        if ui.get_signed_in() && !ui.get_showing_scene() && !ui.get_secondary() {
            self.actor.present(ui, dt.as_secs_f32());
        }
        if gpu && ui.get_stage_visible() {
            ui.window().request_redraw();
        }
        if !ui.get_signed_in() {
            let pos = (self.elapsed.as_millis() * FRAME_RATE / 1000) as usize % FRAMES;
            self.film.get_or_insert_with(Film::start).present(ui, pos);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn film_index_rejects_truncated_or_unexpected_frame_counts() {
        let frame = [0xff, 0xd8, 0xff, 0, 0xff, 0xd9];
        assert!(offsets(&frame.repeat(239)).is_none());
        assert_eq!(offsets(&frame.repeat(240)).unwrap().len(), 241);
        let mut cut = frame.repeat(240);
        cut.pop();
        assert!(offsets(&cut).is_none());
    }
}
