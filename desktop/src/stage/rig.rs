//! Decoder for our embedded Blender scenes and the procedural joint rig.
//! Positions are in Blender units (Z up). No network resources or scripts.
use flate2::read::ZlibDecoder;
use glam::{Mat4, Vec3, vec3};
use std::{f32::consts::TAU, io::Read};

pub const BONES: usize = 18;
const MODELS: [&[u8]; 10] = [
    include_bytes!("../../../app/static/desktop-scenes/models/mint-garden.meshz"),
    include_bytes!("../../../app/static/desktop-scenes/models/moon-courtyard.meshz"),
    include_bytes!("../../../app/static/desktop-scenes/models/sky-atelier.meshz"),
    include_bytes!("../../../app/static/desktop-scenes/models/autumn-court.meshz"),
    include_bytes!("../../../app/static/desktop-scenes/models/paper-workshop.meshz"),
    include_bytes!("../../../app/static/desktop-scenes/models/deep-ocean.meshz"),
    include_bytes!("../../../app/static/desktop-scenes/models/orbital-station.meshz"),
    include_bytes!("../../../app/static/desktop-scenes/models/porcelain-studio.meshz"),
    include_bytes!("../../../app/static/desktop-scenes/models/pixel-arcade.meshz"),
    include_bytes!("../../../app/static/desktop-scenes/models/ink-gallery.meshz"),
];
// All ten workshops and the sidebar use the same Citrus mesh. The workshop
// files also contain the former actor, which must never enter a draw buffer.
const CITRUS: &[u8] = include_bytes!("../../stage/companions/citrus.meshz");
const CHANNELS: [usize; 9] = [1, 2, 3, 4, 5, 6, 10, 11, 17];
const STRIDE: usize = (CHANNELS.len() * 16 + 1) * 4;
const POSES: &[u8; STRIDE * 420] = include_bytes!("../../stage/companions/citrus.poses");

// Column-major joint transforms, sampled at 30 Hz. The last float is foot lift.
fn sample(joints: &mut [Mat4; BONES], clip: u8, phase: f32, time: f32, base: Mat4) -> f32 {
    let (start, count, f) = match clip {
        1 => (180, 75, phase * 75.),
        2 => (255, 90, phase * 90.),
        3 => (345, 75, phase * 75.),
        _ => (0, 180, time * 30.),
    };
    let i = f.floor() as usize % count;
    let a = (start + i) * STRIDE;
    let b = (start + (i + 1) % count) * STRIDE;
    let read = |offset: usize| {
        let at = |n| f32::from_le_bytes(POSES[n..n + 4].try_into().unwrap());
        let x = at(a + offset);
        x + (at(b + offset) - x) * f.fract()
    };
    for (index, slot) in CHANNELS.iter().enumerate() {
        let matrix = std::array::from_fn(|k| read((16 * index + k) * 4));
        joints[*slot] = base * Mat4::from_cols_array(&matrix);
    }
    read(STRIDE - 4)
}

pub struct Model {
    pub vertices: Vec<[f32; 14]>,
    pub indices: Vec<u32>,
}

fn take<'a>(p: &mut &'a [u8], n: usize) -> Option<&'a [u8]> {
    let (data, tail) = p.split_at_checked(n)?;
    *p = tail;
    Some(data)
}
fn count(p: &mut &[u8], max: usize) -> Option<usize> {
    let n = u32::from_le_bytes(take(p, 4)?.try_into().ok()?) as usize;
    (1..=max).contains(&n).then_some(n)
}

impl Model {
    pub fn load(scene: i32) -> Option<Self> {
        let mut model = Self {
            vertices: Vec::new(),
            indices: Vec::new(),
        };
        model.append(MODELS.get(scene as usize)?, false)?;
        model.append(CITRUS, true)?;
        Some(model)
    }

    fn append(&mut self, source: &[u8], actor: bool) -> Option<()> {
        let mut bytes = Vec::new();
        ZlibDecoder::new(source)
            .take(8 << 20)
            .read_to_end(&mut bytes)
            .ok()?;
        let mut p = bytes.strip_prefix(b"AD3D\x01")?;
        let Self { vertices, indices } = self;
        for _ in 0..count(&mut p, 256)? {
            let nv = count(&mut p, 65535)?;
            let ni = count(&mut p, 1_000_000)?;
            let shape = take(&mut p, nv * 9)?
                .as_chunks::<9>()
                .0
                .iter()
                .map(|b| {
                    let coord = |i: usize| i16::from_le_bytes([b[i], b[i + 1]]) as f32 / 8192.;
                    let unit = |i: usize| b[i] as i8 as f32 / 127.;
                    (
                        vec3(coord(0), coord(2), coord(4)),
                        vec3(unit(6), unit(7), unit(8)),
                    )
                })
                .collect::<Vec<_>>();
            let faces = take(&mut p, ni * 2)?
                .as_chunks::<2>()
                .0
                .iter()
                .map(|b| u16::from_le_bytes([b[0], b[1]]) as u32)
                .collect::<Vec<_>>();
            if !ni.is_multiple_of(3) || faces.iter().any(|&n| n as usize >= nv) {
                return None;
            }
            for _ in 0..count(&mut p, 512)? {
                let b = take(&mut p, 8)?;
                if b[0] as usize >= BONES
                    || vertices.len() + nv > 1_000_000
                    || indices.len() + ni > 5_000_000
                {
                    return None;
                }
                let mut a = [0f32; 16];
                for f in &mut a {
                    *f = f32::from_le_bytes(take(&mut p, 4)?.try_into().ok()?);
                }
                if actor != CHANNELS.contains(&(b[0] as usize)) {
                    continue;
                }
                let mat = Mat4::from_cols_array(&a);
                let norm = mat.inverse().transpose();
                if !norm.is_finite() {
                    return None;
                }
                let base = vertices.len() as u32;
                let c = |i: usize| b[i] as f32 / 255.;
                let material = [c(2), c(3), c(4), c(5), c(6), c(7), b[0] as f32, b[1] as f32];
                vertices.extend(shape.iter().map(|&(v, n)| {
                    let mut result = [0.; 14];
                    result[..3].copy_from_slice(&mat.transform_point3(v).to_array());
                    result[3..6]
                        .copy_from_slice(&norm.transform_vector3(n).normalize_or_zero().to_array());
                    result[6..].copy_from_slice(&material);
                    result
                }));
                indices.extend(faces.iter().map(|n| base + n));
            }
        }
        p.is_empty().then_some(())
    }
}

#[derive(PartialEq, Clone, Copy, Default)]
pub struct Frame {
    pub actor: Option<crate::companion::Body>,
    pub t: f32,
    pub scene: i32,
    pub active: bool,
    pub yaw: f32,
    pub pitch: f32,
    pub gaze: f32,
    pub tilt: f32,
    pub age: f32,
    pub action: i32,
    pub zoom: f32,
    pub wide: f32,
}
pub struct Pose {
    pub joints: [[f32; 16]; BONES],
    pub eye: Vec3,
    pub view: Mat4,
    pub energy: f32,
    pub jump: f32,
}
fn at(p: Vec3, rotation: Mat4) -> Mat4 {
    Mat4::from_translation(p) * rotation * Mat4::from_translation(-p)
}
fn smooth(v: f32) -> f32 {
    let s = v.clamp(0., 1.);
    s * s * (3. - 2. * s)
}
impl Frame {
    // Rails and full previews share the complete rig and its prop choreography.
    pub fn pose(self) -> Pose {
        let Self {
            t,
            active,
            yaw,
            pitch,
            gaze,
            tilt,
            age,
            action,
            zoom,
            ..
        } = self;
        let gaze = self.actor.map_or(gaze, |a| a.eyes * 0.53);
        let tilt = self.actor.map_or(tilt, |a| -a.nod);
        let energy = smooth(age * 7.) * (1. - smooth((age - 1.35) * 1.35));
        let spin = if action == 1 {
            smooth((age - 0.12) / 1.28) * TAU
        } else {
            0.
        };
        let dance = if action == 2 { energy } else { 0. };
        let fly = if action == 3 { energy } else { 0. };
        let wave = |freq: f32| (t * freq).sin();
        let beat = if active { 3.8 } else { 2.55 };
        let hop = wave(beat).max(0.).powi(2);
        let step = (age * 9.).sin();
        let jump = hop * (if active { 0.205 } else { 0.12 }) + (0.33 + 0.095 * step) * energy;
        let squash = 1. + 0.043 * wave(beat - 0.32) + 0.04 * energy * step;
        let roll = 0.115 * wave(beat * 0.5) + 0.23 * step * dance;
        let nod = 0.08 * wave(beat + 0.37) - tilt * 0.18;
        let turn = 0.29 * wave(1.45) + gaze * 0.42 + spin;
        let rx = Mat4::from_rotation_x;
        let ry = Mat4::from_rotation_y;
        let rz = Mat4::from_rotation_z;
        let tr = Mat4::from_translation;
        let mut j = [Mat4::IDENTITY; BONES];
        let body = tr(vec3(
            0.079 * wave(beat * 0.5) + 0.18 * step * dance,
            0.,
            jump,
        )) * at(
            vec3(0., -0.13, 0.61),
            Mat4::from_scale(vec3(1. / squash.sqrt(), 1. / squash.sqrt(), squash)),
        ) * at(vec3(0., -0.13, 1.38), rz(turn) * ry(roll) * rx(nod));
        // The exhibit retains its themed turntable, jump and props. Only the
        // character joints use the new pivot locations and expression clips.
        let cycle = t.rem_euclid(8.5);
        let reaction = if action == 4 && age < 2.5 {
            Some((1, age / 2.5))
        } else if action == 5 && age < 3. {
            Some((2, age / 3.))
        } else if age < 3. {
            None
        } else {
            self.actor
                .filter(|a| a.cue != 0)
                .map(|a| (a.cue, a.progress))
        };
        if let Some((cue, phase)) = reaction {
            sample(&mut j, cue, phase, t, body);
        } else if cycle < 6. {
            sample(&mut j, 0, 0., cycle, body);
        } else {
            sample(&mut j, 1, (cycle - 6.) / 2.5, t, body);
        }
        j[7] = rz(t * 0.43 + spin);
        j[8] = tr(vec3(0., 0., 0.133 * wave(2.71)))
            * at(
                vec3(0., 0.26, 1.54),
                rz(0.53 * wave(1.43) + spin) * ry(0.095 * wave(2.36)),
            );
        j[9] = j[8] * at(vec3(-1.23, 0.11, 1.856), ry(t * 4.));
        let flight = t * 1.06 + 1.02 + spin;
        let x = 1.22 * flight.sin();
        j[12] = tr(vec3(
            x,
            0.89 + 0.35 * flight.cos(),
            2.30 + 0.145 * wave(3.91) + 0.15 * flight.cos() - 0.26 * fly + 0.07 * energy,
        )) * rz(-x * 0.26 + 0.2 * wave(3.03))
            * ry(0.19 * flight.cos() + 0.12 * wave(6.))
            * rx(-0.12 + 0.11 * wave(2.));
        for (i, s) in [-1., 1.].into_iter().enumerate() {
            j[13 + i] = j[12] * at(vec3(0.358 * s, 0., 0.033), rz(s * t * 21.));
        }
        j[15] = rz(-t * 0.49 + spin);
        j[16] = j[8] * at(vec3(1.29, -0.1, 1.81), rz(t * 1.84) * rx(0.3 * wave(1.46)));
        if self.actor.is_some() {
            // Match the desktop preview sheet framing; leave room for the
            // flying courier and the character's highest jump.
            let eye = vec3(0.60 * wave(1.05), -9.4, 4.4);
            let view = Mat4::orthographic_rh_gl(-2.04, 2.04, -2.04, 2.04, 1., 26.)
                * Mat4::look_at_rh(eye, vec3(0., 0., 1.41 + energy * 0.12), Vec3::Z);
            return Pose {
                joints: j.map(|m| m.to_cols_array()),
                eye,
                view,
                energy,
                jump,
            };
        }
        let angle = yaw + 0.235 * wave(0.71) - 0.31 * fly * step;
        let elevation = (0.30 + pitch + 0.04 * wave(1.19) + fly * 0.15).clamp(-0.045, 1.08);
        let target = vec3(0., 0., 1.34 + 0.146 * energy);
        let eye = target
            + vec3(
                angle.sin() * elevation.cos(),
                -angle.cos() * elevation.cos(),
                elevation.sin(),
            ) * (9.95 - zoom * 1.21 - 0.22 * wave(0.91) + 0.32 * energy);
        let view =
            Mat4::perspective_rh_gl(0.399, 1., 1., 26.) * Mat4::look_at_rh(eye, target, Vec3::Z);
        Pose {
            joints: j.map(|m| m.to_cols_array()),
            eye,
            view,
            energy,
            jump,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn every_embedded_scene_is_a_complete_articulated_model() {
        for n in 0..10 {
            let m = Model::load(n).unwrap();
            let mut present = [false; BONES];
            for v in &m.vertices {
                assert!(v.iter().all(|c| c.is_finite()));
                present[v[12] as usize] = true;
            }
            println!(
                "scene {n}: {} vertices {} triangles {:?}",
                m.vertices.len(),
                m.indices.len() / 3,
                present
            );
            for i in [0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12, 13, 14, 15, 17] {
                assert!(present[i], "scene {n} joint {i}");
            }
        }
        assert!(Model::load(10).is_none());
    }

    #[test]
    fn rail_and_preview_use_the_same_moving_platform() {
        for scene in 0..10 {
            let preview = Frame {
                scene,
                t: 1.7,
                age: 9.,
                ..Default::default()
            };
            let rail = Frame {
                actor: Some(Default::default()),
                ..preview
            };
            assert_eq!(rail.pose().joints, preview.pose().joints);
            let model = Model::load(scene).unwrap();
            assert!(model.vertices.iter().any(|v| v[12] == 7.));
            assert!(
                model
                    .indices
                    .iter()
                    .all(|&n| (n as usize) < model.vertices.len())
            );
        }
    }
    #[test]
    fn citrus_replaces_all_old_character_joints_and_loops() {
        let mut actor = Model {
            vertices: vec![],
            indices: vec![],
        };
        actor.append(CITRUS, true).unwrap();
        assert!(actor.vertices.iter().all(|v| v[13] >= 2.));
        for id in 0..10 {
            let scene = Model::load(id).unwrap();
            let selected: Vec<_> = scene
                .vertices
                .into_iter()
                .filter(|v| CHANNELS.contains(&(v[12] as usize)))
                .collect();
            assert_eq!(selected, actor.vertices);
        }
        for cue in 0..=3 {
            let mut j = [Mat4::IDENTITY; BONES];
            for frame in 0..=180 {
                let f = frame as f32 / 180.;
                let jump = sample(&mut j, cue, f, f * 6., Mat4::IDENTITY);
                assert!(j.iter().all(|m| m.is_finite()) && jump.is_finite());
            }
            assert!(j.iter().all(|m| m.abs_diff_eq(Mat4::IDENTITY, 0.0001)));
        }
    }

    #[test]
    fn smooth_continuous_motion_and_settling() {
        let f = Frame {
            action: 1,
            age: 0.47,
            t: 1.19,
            ..Frame::default()
        };
        let a = f.pose();
        let b = Frame {
            t: f.t + 1. / 60.,
            age: f.age + 1. / 60.,
            ..f
        }
        .pose();
        assert_ne!(a.joints[1], b.joints[1]);
        assert_ne!(a.joints[12], b.joints[12]);
        assert_ne!(a.eye, b.eye);
        assert!(a.energy > 0.9 && Frame { age: 3., ..f }.pose().energy == 0.);
    }
}
