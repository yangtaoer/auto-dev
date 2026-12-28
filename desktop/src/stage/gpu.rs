//! Native GL pass executed inside Slint's rendering callback, never on a worker.
//! All resources are per-window. Textures are borrowed in the same context and
//! stay allocated until teardown. We never read back pixels to the CPU.
use super::rig::{Frame, Model};
use glam::{Mat4, Vec3, vec3};
use glow::{self as gl, Context, HasContext};
use slint::{BorrowedOpenGLTextureBuilder, BorrowedOpenGLTextureOrigin, Image};

const CAPS: [u32; 6] = [
    gl::DEPTH_TEST,
    gl::CULL_FACE,
    gl::BLEND,
    gl::SCISSOR_TEST,
    gl::STENCIL_TEST,
    gl::POLYGON_OFFSET_FILL,
];

/// Restore the caller's state on initialization failure as well as on success.
/// Element bindings belong to our own VAO. Unmodified stencil, cull and
/// scissor parameters stay on Slint's context.
fn isolated<T>(g: &Context, op: impl FnOnce() -> T) -> T {
    // SAFETY: Called only from the rendering notifier with a current GL 3.3+ context.
    unsafe {
        let mut viewport = [0; 4];
        g.get_parameter_i32_slice(gl::VIEWPORT, &mut viewport);
        let mut clear = [0.; 4];
        g.get_parameter_f32_slice(gl::COLOR_CLEAR_VALUE, &mut clear);
        let depth = g.get_parameter_f32(gl::DEPTH_CLEAR_VALUE);
        let mask = g.get_parameter_bool(gl::DEPTH_WRITEMASK);
        let [r, green, b, a] = g.get_parameter_bool_array(gl::COLOR_WRITEMASK);
        let test = g.get_parameter_i32(gl::DEPTH_FUNC);
        let [src, dst, src_a, dst_a, mode, alpha] = [
            gl::BLEND_SRC_RGB,
            gl::BLEND_DST_RGB,
            gl::BLEND_SRC_ALPHA,
            gl::BLEND_DST_ALPHA,
            gl::BLEND_EQUATION_RGB,
            gl::BLEND_EQUATION_ALPHA,
        ]
        .map(|p| g.get_parameter_i32(p) as u32);
        let flags = CAPS.map(|f| g.is_enabled(f));
        let program = g.get_parameter_program(gl::CURRENT_PROGRAM);
        let vao = g.get_parameter_vertex_array(gl::VERTEX_ARRAY_BINDING);
        let buffer = g.get_parameter_buffer(gl::ARRAY_BUFFER_BINDING);
        let rb = g.get_parameter_renderbuffer(gl::RENDERBUFFER_BINDING);
        let draw = g.get_parameter_framebuffer(gl::DRAW_FRAMEBUFFER_BINDING);
        let read = g.get_parameter_framebuffer(gl::READ_FRAMEBUFFER_BINDING);
        let slot = g.get_parameter_i32(gl::ACTIVE_TEXTURE);
        g.active_texture(gl::TEXTURE0);
        let texture = g.get_parameter_texture(gl::TEXTURE_BINDING_2D);

        for flag in CAPS {
            g.disable(flag);
        }
        g.color_mask(true, true, true, true);
        g.depth_mask(true);
        g.depth_func(gl::LESS);
        g.clear_depth(1.);
        g.clear_color(0., 0., 0., 0.);
        let result = op();

        g.bind_texture(gl::TEXTURE_2D, texture);
        g.active_texture(slot as u32);
        g.bind_framebuffer(gl::DRAW_FRAMEBUFFER, draw);
        g.bind_framebuffer(gl::READ_FRAMEBUFFER, read);
        g.bind_renderbuffer(gl::RENDERBUFFER, rb);
        g.bind_vertex_array(vao);
        g.bind_buffer(gl::ARRAY_BUFFER, buffer);
        g.use_program(program);
        g.blend_func_separate(src, dst, src_a, dst_a);
        g.blend_equation_separate(mode, alpha);
        g.color_mask(r, green, b, a);
        g.depth_mask(mask);
        g.depth_func(test as u32);
        g.clear_depth(depth as f64);
        g.clear_color(clear[0], clear[1], clear[2], clear[3]);
        g.viewport(viewport[0], viewport[1], viewport[2], viewport[3]);
        for (cap, on) in CAPS.into_iter().zip(flags) {
            if on { g.enable(cap) } else { g.disable(cap) }
        }
        result
    }
}

struct Pass {
    program: gl::Program,
    params: [Option<gl::UniformLocation>; 7],
}
impl Pass {
    fn new(g: &Context, vs: &str, fs: &str) -> Result<Self, String> {
        unsafe {
            let program = g.create_program()?;
            for (ty, source) in [(gl::VERTEX_SHADER, vs), (gl::FRAGMENT_SHADER, fs)] {
                let s = match g.create_shader(ty) {
                    Ok(s) => s,
                    Err(e) => {
                        g.delete_program(program);
                        return Err(e);
                    }
                };
                if g.version().is_embedded {
                    let es=source.replacen("#version 330 core","#version 300 es\nprecision highp float;\nprecision highp int;\nprecision highp sampler2D;",1);
                    g.shader_source(s, &es);
                } else {
                    g.shader_source(s, source);
                }
                g.compile_shader(s);
                if !g.get_shader_compile_status(s) {
                    let info = g.get_shader_info_log(s);
                    g.delete_shader(s);
                    g.delete_program(program);
                    return Err(info);
                }
                g.attach_shader(program, s);
                g.delete_shader(s);
            }
            g.link_program(program);
            if !g.get_program_link_status(program) {
                let info = g.get_program_info_log(program);
                g.delete_program(program);
                return Err(info);
            }
            let params = ["joints[0]", "vp", "sun", "eye", "pulse", "tempo", "camera"]
                .map(|name| g.get_uniform_location(program, name));
            Ok(Self { program, params })
        }
    }
    fn backdrop(&self, g: &Context, f: Frame, energy: f32) {
        unsafe {
            g.use_program(Some(self.program));
            g.uniform_4_f32(
                self.params[5].as_ref(),
                f.t,
                f.scene as f32,
                f.wide.abs(),
                energy,
            );
            g.uniform_4_f32(
                self.params[6].as_ref(),
                if f.wide < 0. { 0.5 } else { 0.716 },
                f.yaw + f.gaze * 0.27,
                f.pitch,
                f.age,
            );
        }
    }
}
struct Target {
    multisample: Option<gl::Framebuffer>,
    fbo: gl::Framebuffer,
    tex: gl::Texture,
    w: i32,
    h: i32,
}
impl Target {
    fn bind(&self, g: &Context) {
        unsafe {
            g.bind_framebuffer(gl::FRAMEBUFFER, Some(self.fbo));
            g.viewport(0, 0, self.w, self.h);
        }
    }
    fn image(&self) -> Image {
        let mut size = Image::default().size();
        size.width = self.w as u32;
        size.height = self.h as u32;
        // SAFETY: Image never leaves the Desk owning this GL texture.
        unsafe { BorrowedOpenGLTextureBuilder::new_gl_2d_rgba_texture(self.tex.0, size) }
            .origin(BorrowedOpenGLTextureOrigin::BottomLeft)
            .build()
    }
}
#[derive(Default)]
struct Owned {
    programs: Vec<gl::Program>,
    targets: Vec<gl::Framebuffer>,
    textures: Vec<gl::Texture>,
    renderbuffers: Vec<gl::Renderbuffer>,
    buffers: Vec<gl::Buffer>,
    vao: Option<gl::VertexArray>,
}
impl Owned {
    fn pass(&mut self, g: &Context, vs: &str, fs: &str) -> Result<Pass, String> {
        let p = Pass::new(g, vs, fs)?;
        self.programs.push(p.program);
        Ok(p)
    }
    fn target(
        &mut self,
        g: &Context,
        w: i32,
        h: i32,
        shadow: bool,
        depth: bool,
    ) -> Result<Target, String> {
        unsafe {
            let fbo = g.create_framebuffer()?;
            self.targets.push(fbo);
            let tex = g.create_texture()?;
            self.textures.push(tex);
            let mut fb = Target {
                fbo,
                tex,
                w,
                h,
                multisample: None,
            };
            fb.bind(g);
            g.bind_texture(gl::TEXTURE_2D, Some(tex));
            let (format, base, ty, attachment) = if shadow {
                (
                    gl::DEPTH_COMPONENT24,
                    gl::DEPTH_COMPONENT,
                    gl::UNSIGNED_INT,
                    gl::DEPTH_ATTACHMENT,
                )
            } else {
                (
                    gl::RGBA8,
                    gl::RGBA,
                    gl::UNSIGNED_BYTE,
                    gl::COLOR_ATTACHMENT0,
                )
            };
            g.tex_image_2d(
                gl::TEXTURE_2D,
                0,
                format as i32,
                w,
                h,
                0,
                base,
                ty,
                gl::PixelUnpackData::Slice(None),
            );
            for k in [gl::TEXTURE_WRAP_S, gl::TEXTURE_WRAP_T] {
                g.tex_parameter_i32(gl::TEXTURE_2D, k, gl::CLAMP_TO_EDGE as i32);
            }
            for k in [gl::TEXTURE_MIN_FILTER, gl::TEXTURE_MAG_FILTER] {
                g.tex_parameter_i32(gl::TEXTURE_2D, k, gl::LINEAR as i32);
            }
            g.framebuffer_texture_2d(gl::FRAMEBUFFER, attachment, gl::TEXTURE_2D, Some(tex), 0);
            if shadow {
                g.draw_buffers(&[gl::NONE]);
                g.read_buffer(gl::NONE);
            }
            if depth {
                // A separate multisampled color/depth target resolves once into
                // the shared texture. Mipmaps keep tiny task thumbnails smooth.
                if g.check_framebuffer_status(gl::FRAMEBUFFER) != gl::FRAMEBUFFER_COMPLETE {
                    return Err("incomplete resolve target".into());
                }
                g.tex_parameter_i32(
                    gl::TEXTURE_2D,
                    gl::TEXTURE_MIN_FILTER,
                    gl::LINEAR_MIPMAP_LINEAR as i32,
                );
                let samples = g.get_parameter_i32(gl::MAX_SAMPLES).min(4);
                if samples >= 2 {
                    let ms = g.create_framebuffer()?;
                    self.targets.push(ms);
                    fb.multisample = Some(ms);
                    g.bind_framebuffer(gl::FRAMEBUFFER, Some(ms));
                }
                for (kind, attachment) in [
                    (gl::RGBA8, gl::COLOR_ATTACHMENT0),
                    (gl::DEPTH_COMPONENT24, gl::DEPTH_ATTACHMENT),
                ] {
                    if samples < 2 && kind == gl::RGBA8 {
                        continue;
                    }
                    let rb = g.create_renderbuffer()?;
                    self.renderbuffers.push(rb);
                    g.bind_renderbuffer(gl::RENDERBUFFER, Some(rb));
                    if samples >= 2 {
                        g.renderbuffer_storage_multisample(gl::RENDERBUFFER, samples, kind, w, h);
                    } else {
                        g.renderbuffer_storage(gl::RENDERBUFFER, kind, w, h);
                    }
                    g.framebuffer_renderbuffer(
                        gl::FRAMEBUFFER,
                        attachment,
                        gl::RENDERBUFFER,
                        Some(rb),
                    );
                }
            }
            if g.check_framebuffer_status(gl::FRAMEBUFFER) != gl::FRAMEBUFFER_COMPLETE {
                return Err("incomplete framebuffer".into());
            }
            Ok(fb)
        }
    }
    fn release(&mut self, g: &Context) {
        unsafe {
            for p in self.programs.drain(..) {
                g.delete_program(p);
            }
            for fb in self.targets.drain(..) {
                g.delete_framebuffer(fb);
            }
            for tex in self.textures.drain(..) {
                g.delete_texture(tex);
            }
            for rb in self.renderbuffers.drain(..) {
                g.delete_renderbuffer(rb);
            }
            if let Some(vao) = self.vao.take() {
                g.delete_vertex_array(vao);
            }
            for b in self.buffers.drain(..) {
                g.delete_buffer(b);
            }
        }
    }
}

pub struct Renderer {
    g: Context,
    owned: Owned,
    sky: Pass,
    paint: Pass,
    light: Pass,
    spark: Pass,
    scene: Target,
    rail: Target,
    panorama: Target,
    shadow: Target,
    n: i32,
    last: Option<Frame>,
}
impl Renderer {
    pub fn new(g: Context) -> Result<Self, String> {
        let version = g.version();
        if (version.major, version.minor) < if version.is_embedded { (3, 0) } else { (3, 3) } {
            return Err("OpenGL 3.3 / ES 3.0".into());
        }
        let mut res = Owned::default();
        let data = isolated(&g, || -> Result<_, String> {
            let sky = res.pass(&g, include_str!("sky.vert"), include_str!("sky.frag"))?;
            let spark = res.pass(&g, include_str!("spark.vert"), include_str!("spark.frag"))?;
            let light = res.pass(
                &g,
                include_str!("model.vert"),
                "#version 330 core\nvoid main(){}",
            )?;
            let paint = res.pass(&g, include_str!("model.vert"), include_str!("model.frag"))?;
            // The rail is at most 215 logical pixels tall. Use a smaller
            // resolve buffer at 2x DPI and only draw the selected actor.
            let rail = res.target(&g, 448, 448, false, true)?;
            let scene = res.target(&g, 896, 896, false, true)?;
            let panorama = res.target(&g, 1600, 704, false, false)?;
            let shadow = res.target(&g, 1024, 1024, true, false)?;
            unsafe {
                res.vao = Some(g.create_vertex_array()?);
                g.bind_vertex_array(res.vao);
                res.buffers.push(g.create_buffer()?);
                res.buffers.push(g.create_buffer()?);
                g.bind_buffer(gl::ARRAY_BUFFER, Some(res.buffers[0]));
                g.bind_buffer(gl::ELEMENT_ARRAY_BUFFER, Some(res.buffers[1]));
                for (i, len) in [3, 3, 3, 3, 2].into_iter().enumerate() {
                    g.enable_vertex_attrib_array(i as u32);
                    g.vertex_attrib_pointer_f32(i as u32, len, gl::FLOAT, false, 56, i as i32 * 12);
                }
            }
            Ok((sky, spark, paint, light, scene, rail, panorama, shadow))
        });
        let (sky, spark, paint, light, scene, rail, panorama, shadow) =
            data.inspect_err(|_| res.release(&g))?;
        Ok(Self {
            g,
            owned: res,
            sky,
            spark,
            paint,
            light,
            scene,
            rail,
            panorama,
            shadow,
            n: 0,
            last: None,
        })
    }
    pub fn images(&self) -> (Image, Image) {
        let img = if self.last.is_some_and(|f| f.actor.is_some()) {
            &self.rail
        } else {
            &self.scene
        };
        (img.image(), self.panorama.image())
    }
    pub fn release(&mut self) {
        self.owned.release(&self.g);
    }
    pub fn draw(&mut self, mut f: Frame) -> bool {
        // A refresh-rate independent damping filter keeps wheel and pointer
        // events smooth. Manual control remains immediate in reduced mode.
        if let Some(old) = self.last
            && f.t > 0.
            && old.scene == f.scene
        {
            let dt = (f.t - old.t).clamp(0., 0.1);
            let k = 1. - (-dt * 22.).exp();
            let glide = |a: f32, b: f32| {
                if (b - a).abs() < 0.0001 {
                    b
                } else {
                    a + (b - a) * k
                }
            };
            f.gaze = glide(old.gaze, f.gaze);
            f.tilt = glide(old.tilt, f.tilt);
            f.yaw = glide(old.yaw, f.yaw);
            f.pitch = glide(old.pitch, f.pitch);
            f.zoom = glide(old.zoom, f.zoom);
        }
        if self.last == Some(f) {
            return true;
        }
        let g = &self.g;
        let model = if self
            .last
            .is_none_or(|last| last.scene != f.scene || last.actor.is_some() != f.actor.is_some())
        {
            let Some(m) = Model::load(f.scene, f.actor.is_some()) else {
                return false;
            };
            self.n = m.indices.len() as i32;
            Some(m)
        } else {
            None
        };
        let pose = f.pose();
        let sun = Mat4::orthographic_rh_gl(-2.25, 2.25, -2.25, 2.25, 4., 14.)
            * Mat4::look_at_rh(vec3(-3.7, -4.6, 8.3), vec3(0., 0., 1.3), Vec3::Z);
        let light = sun.to_cols_array();
        // SAFETY: current window GL, uploaded vertex and index ranges validated
        // by Model::load. These passes don't allocate resources per frame.
        isolated(g, || unsafe {
            g.bind_vertex_array(self.owned.vao);
            if let Some(m) = model {
                g.bind_buffer(gl::ARRAY_BUFFER, Some(self.owned.buffers[0]));
                g.buffer_data_u8_slice(
                    gl::ARRAY_BUFFER,
                    bytemuck::cast_slice(&m.vertices),
                    gl::STATIC_DRAW,
                );
                g.buffer_data_u8_slice(
                    gl::ELEMENT_ARRAY_BUFFER,
                    bytemuck::cast_slice(&m.indices),
                    gl::STATIC_DRAW,
                );
            }
            g.enable(gl::DEPTH_TEST);
            let output = if f.actor.is_some() {
                &self.rail
            } else {
                &self.scene
            };
            for (pass, target) in [(&self.light, &self.shadow), (&self.paint, output)] {
                let main = target.tex == output.tex;
                target.bind(g);
                if let Some(ms) = target.multisample {
                    g.bind_framebuffer(gl::FRAMEBUFFER, Some(ms));
                }
                g.clear(if main {
                    gl::COLOR_BUFFER_BIT | gl::DEPTH_BUFFER_BIT
                } else {
                    gl::DEPTH_BUFFER_BIT
                });
                g.use_program(Some(pass.program));
                let loc = &pass.params;
                g.uniform_matrix_4_f32_slice(
                    loc[0].as_ref(),
                    false,
                    bytemuck::cast_slice(&pose.joints),
                );
                g.uniform_matrix_4_f32_slice(
                    loc[1].as_ref(),
                    false,
                    &if main {
                        pose.view.to_cols_array()
                    } else {
                        light
                    },
                );
                if main {
                    g.uniform_matrix_4_f32_slice(loc[2].as_ref(), false, &light);
                    g.uniform_3_f32_slice(loc[3].as_ref(), &pose.eye.to_array());
                    g.uniform_4_f32(loc[4].as_ref(), f.t, pose.jump, pose.energy, f.scene as f32);
                    g.bind_texture(gl::TEXTURE_2D, Some(self.shadow.tex));
                }
                g.draw_elements(gl::TRIANGLES, self.n, gl::UNSIGNED_INT, 0);
            }
            if let Some(ms) = output.multisample {
                let (w, h) = (output.w, output.h);
                g.bind_framebuffer(gl::READ_FRAMEBUFFER, Some(ms));
                g.bind_framebuffer(gl::DRAW_FRAMEBUFFER, Some(output.fbo));
                g.blit_framebuffer(0, 0, w, h, 0, 0, w, h, gl::COLOR_BUFFER_BIT, gl::NEAREST);
            }
            g.bind_texture(gl::TEXTURE_2D, Some(output.tex));
            g.generate_mipmap(gl::TEXTURE_2D);
            if f.wide != 0. {
                g.disable(gl::DEPTH_TEST);
                self.panorama.bind(g);
                self.sky.backdrop(g, f, pose.energy);
                g.draw_arrays(gl::TRIANGLES, 0, 3);
                g.enable(gl::BLEND);
                g.blend_equation(gl::FUNC_ADD);
                g.blend_func_separate(
                    gl::SRC_ALPHA,
                    gl::ONE_MINUS_SRC_ALPHA,
                    gl::ONE,
                    gl::ONE_MINUS_SRC_ALPHA,
                );
                self.spark.backdrop(g, f, pose.energy);
                g.draw_arrays_instanced(
                    gl::TRIANGLE_STRIP,
                    0,
                    4,
                    if f.age < 2.75 { 476 } else { 202 },
                );
            }
        });
        self.last = Some(f);
        true
    }
}
