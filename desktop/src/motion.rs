//! Bounded login film decoder and a single playback clock for every visible surface.
//! No rendering work continues when a window is minimized or sent to the tray.
use crate::{Desk, shell, storage::DesktopMotion};
mod film;
use film::{Clip, Film};
use slint::{ComponentHandle, Image};
use std::{
    path::PathBuf,
    time::{Duration, Instant},
};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    IsWindowVisible, SPI_GETCLIENTAREAANIMATION, SystemParametersInfoW,
};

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
    cache: PathBuf,
    clip: Option<&'static Clip>,
    film: Option<Film>,
    system: bool,
    next_settings: Instant,
}
impl Clock {
    pub fn new(cache: PathBuf) -> Self {
        Self {
            actor: Default::default(),
            elapsed: Duration::ZERO,
            last: Instant::now(),
            cache,
            clip: None,
            film: None,
            system: true,
            next_settings: Instant::now(),
        }
    }

    pub fn advance(
        &mut self,
        ui: &Desk,
        now: Instant,
        mode: DesktopMotion,
        runtime: &tokio::runtime::Runtime,
    ) {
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
        if ui.get_signed_in() {
            self.clip = None;
        } else {
            self.actor.reset();
            self.clip.get_or_insert_with(|| {
                let clip = film::choose();
                ui.set_login_surf(clip.id == "surf");
                clip
            });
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
        if let Some(clip) = self.clip {
            self.film
                .get_or_insert_with(|| Film::start(clip, self.cache.clone(), runtime))
                .present(ui, self.elapsed);
        }
    }
}
