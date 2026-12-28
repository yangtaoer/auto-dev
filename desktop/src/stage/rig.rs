//! Decoder for our embedded Blender scenes and the procedural joint rig.
//! Positions are in Blender units (Z up). No network resources or scripts.
use flate2::read::ZlibDecoder;
use glam::{Mat4, Vec3, vec3};
use std::{f32::consts::TAU, io::Read};

pub const BONES: usize = 18;
const MODELS: [&[u8]; 10] = [
    include_bytes!("../../stage/mint-garden.meshz"),
    include_bytes!("../../stage/moon-courtyard.meshz"),
    include_bytes!("../../stage/sky-atelier.meshz"),
    include_bytes!("../../stage/autumn-court.meshz"),
    include_bytes!("../../stage/paper-workshop.meshz"),
    include_bytes!("../../stage/deep-ocean.meshz"),
    include_bytes!("../../stage/orbital-station.meshz"),
    include_bytes!("../../stage/porcelain-studio.meshz"),
    include_bytes!("../../stage/pixel-arcade.meshz"),
    include_bytes!("../../stage/ink-gallery.meshz"),
];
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
    pub fn load(scene: i32, solo: bool) -> Option<Self> {
        let mut bytes = Vec::new();
        ZlibDecoder::new(*MODELS.get(scene as usize)?)
            .take(8 << 20)
            .read_to_end(&mut bytes)
            .ok()?;
        let mut p = bytes.strip_prefix(b"AD3D\x01")?;
        let mut vertices = Vec::new();
        let mut indices = Vec::new();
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
                if solo && !matches!(b[0], 1..=6 | 10 | 11 | 17) {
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
        p.is_empty().then_some(Self { vertices, indices })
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
    /// Single character for the rail. Use its own close-up camera and
    /// independent body channels, without loading the display turntable.
    fn companion(self, b: crate::companion::Body) -> Pose {
        let tr = Mat4::from_translation;
        let rx = Mat4::from_rotation_x;
        let ry = Mat4::from_rotation_y;
        let rz = Mat4::from_rotation_z;
        let base = vec3(0., -0.13, 0.61);
        let mut joints = [Mat4::IDENTITY; BONES];
        let stretch = 1. + b.tall;
        let root = tr(vec3(b.dx, 0., b.rise + 0.19 * b.roll.abs()))
            * at(
                base,
                Mat4::from_scale(vec3(1. / stretch.sqrt(), 1. / stretch.sqrt(), stretch)),
            )
            * at(vec3(0., -0.13, 1.38), rz(b.yaw) * ry(b.roll) * rx(b.nod));
        joints[1] = root;
        for (i, side) in [-1., 1.].into_iter().enumerate() {
            let lift = b.arms[i];
            let wrist = vec3(side * 0.678, -0.194, 1.207);
            joints[2 + i] = root
                * tr(vec3(side * 0.078 * lift.sin(), -0.07 * lift, 0.167 * lift))
                * at(wrist, ry(-side * lift * 0.86) * rx(0.19 * lift));
            joints[4 + i] = root
                * tr(vec3(0.034 * b.eyes, side * 0.011 * b.eyes, 0.007 * b.smile))
                * at(
                    vec3(side * 0.249, -0.787, 1.496),
                    Mat4::from_scale(vec3(1., 1., 1. - b.lids[i])),
                );
            joints[10 + i] = root
                * tr(vec3(0., b.feet[i] * 0.137, 0.12 * b.feet[i].abs()))
                * at(
                    vec3(side * 0.301, -0.335, 0.716),
                    rx(b.feet[i]) * rz(side * 0.085),
                );
        }
        joints[6] = root
            * at(
                vec3(0., -0.13, 2.191),
                ry(b.leaf) * rz(0.14 * (self.t * 2.24).sin()),
            );
        joints[17] = root
            * at(
                vec3(0., -0.83, 1.24),
                Mat4::from_scale(vec3(1. + b.smile, 1., 1. + 0.44 * b.smile)),
            );
        let eye = vec3(0., -8.1, 2.37);
        let view = Mat4::perspective_rh_gl(0.356, 1., 1., 26.)
            * Mat4::look_at_rh(eye, vec3(0., -0.13, 1.696), Vec3::Z);
        Pose {
            joints: joints.map(|m| m.to_cols_array()),
            eye,
            view,
            energy: b.rise,
            jump: b.rise,
        }
    }

    pub fn pose(self) -> Pose {
        if let Some(actor) = self.actor {
            return self.companion(actor);
        }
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
        j[1] = body;
        let blink = 1. - 0.967 * (1. - ((t + 0.7).rem_euclid(3.71) - 0.119).abs() / 0.116).max(0.);
        for (i, s) in [-1., 1.].into_iter().enumerate() {
            let lift = 0.39
                + 0.29 * (beat * t + s).sin()
                + 0.87 * energy
                + if i == 1 {
                    (wave(1.54) + 0.26).max(0.) * (0.83 + 0.33 * wave(12.))
                } else {
                    0.
                };
            j[i + 2] = body
                * at(
                    vec3(s * 0.678, -0.194, 1.207),
                    ry(-s * lift) * rx(-0.32 * wave(beat)),
                );
            j[i + 4] = body
                * tr(vec3(0.031 * gaze, 0., 0.024 * tilt))
                * at(
                    vec3(s * 0.249, -0.787, 1.496),
                    Mat4::from_scale(vec3(1., 1., blink)),
                );
            j[i + 10] = body
                * at(
                    vec3(s * 0.301, -0.335, 0.716),
                    rx(0.36 * s * (jump * 3.).min(1.) * wave(beat * 2.)) * rz(s * 0.1),
                );
        }
        j[6] = body
            * at(
                vec3(0., -0.13, 2.191),
                ry(0.28 * wave(beat * 1.63) + 0.31 * step * energy) * rz(0.27 * wave(1.95)),
            );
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
        j[17] = body
            * at(
                vec3(0., -0.83, 1.24),
                Mat4::from_scale(vec3(1. + 0.15 * wave(3.), 1., 1. + 0.33 * energy)),
            );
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
            let m = Model::load(n, false).unwrap();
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
        assert!(Model::load(10, false).is_none());
    }

    #[test]
    fn rail_uses_only_character_geometry() {
        let model = Model::load(0, true).unwrap();
        assert!(
            model
                .vertices
                .iter()
                .all(|v| matches!(v[12] as u8, 1..=6 | 10 | 11 | 17))
        );
        assert!(model.vertices.iter().any(|v| v[13] > 0.));
        assert!(
            model
                .indices
                .iter()
                .all(|n| (*n as usize) < model.vertices.len())
        );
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
