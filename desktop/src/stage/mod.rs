//! Slint borrows the current window's native texture. The autonomous rail and
//! optional full-screen preview use different cameras and resolution targets.
mod gpu;
mod rig;
use crate::{Desk, Studio};
use slint::{ComponentHandle, GraphicsAPI, Image, RenderingState};
use std::time::{Duration, Instant};

#[derive(Default)]
struct Meter {
    prev: Option<Instant>,
    samples: Vec<f32>,
}
impl Meter {
    fn sample(&mut self, studio: &Studio<'_>) {
        let now = Instant::now();
        let Some(prev) = self.prev.replace(now) else {
            return;
        };
        let dt = now.duration_since(prev);
        if dt > Duration::from_millis(300) {
            self.samples.clear();
            return;
        }
        self.samples.push(dt.as_secs_f32() * 1000.);
        let total = self.samples.iter().sum::<f32>();
        if total >= 1000. {
            let fps = (self.samples.len() as f32 * 1000. / total).round() as i32;
            studio.set_fps(fps);
            #[cfg(feature = "local-fixture")]
            {
                self.samples.sort_by(f32::total_cmp);
                let p95 = self.samples[self.samples.len() * 95 / 100];
                diagnostic(&format!(
                    "{} fps={} p95={:.2} frames={} scene={} deck={}",
                    chrono::Local::now().format("%H:%M:%S%.3f"),
                    fps,
                    p95,
                    self.samples.len(),
                    studio.get_subject(),
                    studio.get_expanded()
                ));
            }
            self.samples.clear();
        }
    }
}
#[cfg(feature = "local-fixture")]
pub(crate) fn diagnostic(s: &str) {
    use std::io::Write;
    if let Some(path) = std::env::var_os("AUTODEV_RENDER_LOG")
        && let Ok(mut f) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(path)
    {
        let _ = writeln!(f, "{s}");
    }
}
fn detach(studio: &Studio<'_>) {
    studio.set_ready(false);
    studio.set_model(Image::default());
    studio.set_landscape(Image::default());
}
pub fn bind(ui: &Desk, actor: std::rc::Rc<std::cell::Cell<crate::companion::Body>>) {
    let tap_window = ui.as_weak();
    ui.global::<Studio>().on_greet(move || {
        let Some(ui) = tap_window.upgrade() else {
            return;
        };
        let studio = ui.global::<Studio>();
        let (action, text, cue) =
            crate::companion::greeting(studio.get_action(), &mut rand::thread_rng());
        let tap = studio.get_taps().wrapping_add(1);
        studio.set_taps(tap);
        studio.set_saying(text.into());
        ui.invoke_tool(format!("greet-{cue}").into());
        if studio.get_moving() {
            studio.invoke_perform(action);
        }
        let handle = ui.as_weak();
        slint::Timer::single_shot(Duration::from_millis(2800), move || {
            if let Some(ui) = handle.upgrade() {
                let s = ui.global::<Studio>();
                if s.get_taps() == tap {
                    s.set_saying("".into());
                }
            }
        });
    });
    let handle = ui.as_weak();
    let mut renderer: Option<gpu::Renderer> = None;
    let mut meter = Meter::default();
    let mut preview = false;
    // On software / remote desktop the notifier may be unsupported. The UI
    // immediately falls back to the cached Blender atlas and vector effects.
    let _ = ui.window().set_rendering_notifier(move |event, api| {
        let GraphicsAPI::NativeOpenGL { get_proc_address } = api else {
            return;
        };
        if matches!(event, RenderingState::RenderingTeardown) {
            if let Some(ui) = handle.upgrade() {
                detach(&ui.global::<Studio>());
            }
            if let Some(mut r) = renderer.take() {
                r.release();
            }
            return;
        }
        let Some(ui) = handle.upgrade() else { return };
        let s = ui.global::<Studio>();
        match event {
            RenderingState::RenderingSetup => {
                // SAFETY: the loader and this context are only used inside
                // Slint's native rendering callbacks for this specific window.
                let gl = unsafe { glow::Context::from_loader_function_cstr(get_proc_address) };
                #[cfg(feature = "local-fixture")]
                {
                    use glow::HasContext;
                    diagnostic(&format!(
                        "GL {} {}",
                        unsafe { gl.get_parameter_string(glow::RENDERER) },
                        unsafe { gl.get_parameter_string(glow::VERSION) }
                    ));
                }
                match gpu::Renderer::new(gl) {
                    Ok(r) => {
                        renderer = Some(r);
                    }
                    Err(reason) => {
                        #[cfg(feature = "local-fixture")]
                        diagnostic(&reason);
                        eprintln!("Live scene unavailable: {reason}");
                    }
                }
            }
            RenderingState::BeforeRendering if ui.get_signed_in() && ui.get_stage_visible() => {
                let Some(r) = renderer.as_mut() else { return };
                let moving = ui.get_play_motion();
                let frame = rig::Frame {
                    t: if moving { ui.get_clock() } else { 0. },
                    actor: (!s.get_expanded()).then(|| {
                        if moving {
                            actor.get()
                        } else {
                            Default::default()
                        }
                    }),
                    scene: s.get_subject().clamp(0, 9),
                    active: ui.get_stage_active(),
                    yaw: if s.get_expanded() { s.get_yaw() } else { 0. },
                    pitch: if s.get_expanded() { s.get_pitch() } else { 0. },
                    gaze: if moving { s.get_gaze() } else { 0. },
                    tilt: if moving { s.get_tilt() } else { 0. },
                    action: s.get_action(),
                    age: if moving { s.get_age().min(9.) } else { 9. },
                    zoom: if s.get_expanded() { s.get_zoom() } else { 0. },
                    wide: ui.get_stage_width(),
                };
                if !r.draw(frame) {
                    detach(&s);
                    return;
                }
                if !s.get_ready() || preview != s.get_expanded() {
                    preview = s.get_expanded();
                    let (model, sky) = r.images();
                    s.set_model(model);
                    s.set_landscape(sky);
                    s.set_ready(true);
                }
            }
            RenderingState::AfterRendering
                if s.get_ready()
                    && ui.get_play_motion()
                    && ui.get_signed_in()
                    && ui.get_stage_visible() =>
            {
                meter.sample(&s)
            }
            _ => {}
        }
    });
}
