//! Per-window performance. No background jobs, network traffic or saved history.
//! The state of a task selects an intention, never a synthetic success event.
use crate::{ActorCue, Desk, Studio};
use rand::{Rng, SeedableRng, rngs::StdRng, seq::SliceRandom};
use slint::{ComponentHandle, SharedString};
use std::{cell::Cell, collections::VecDeque, f32::consts::TAU, rc::Rc};

// Match the five gestures in the exhibit. Never imply a task changed state.
pub fn greeting(last_action: i32, rng: &mut impl Rng) -> (i32, &'static str, usize) {
    let lines = [
        [
            "转个圈，换个思路！",
            "猜猜我能转几圈？",
            "叶子要被我转飞啦！",
        ],
        ["跟我一起摇摆吧！", "左一步，右一步～", "今天的节奏刚刚好！"],
        ["起飞，看看远处！", "跳一下，松松肩。", "我能碰到小飞船吗？"],
        ["嗨，今天也见面啦！", "等你来打招呼呢。", "击个掌，搭档！"],
        ["让我也瞧一瞧。", "你发现什么新点子啦？", "咦，是谁在叫我？"],
    ];
    let mut action = rng.gen_range(1..=5);
    if action == last_action {
        action = action % 5 + 1;
    }
    let index = rng.gen_range(0..3);
    let group = (action - 1) as usize;
    (action, lines[group][index], group * 3 + index)
}

#[derive(Clone, Copy, Default, PartialEq, Debug)]
pub struct Body {
    pub cue: u8,
    pub progress: f32,
    pub dx: f32,
    pub rise: f32,
    pub roll: f32,
    pub yaw: f32,
    pub nod: f32,
    pub tall: f32,
    pub arms: [f32; 2],
    pub feet: [f32; 2],
    pub lids: [f32; 2],
    pub eyes: f32,
    pub leaf: f32,
    pub smile: f32,
}
impl Body {
    fn mix(self, b: Self, w: f32) -> Self {
        let m = |a: f32, b: f32| a + (b - a) * w;
        let pair = |a: [f32; 2], b: [f32; 2]| [m(a[0], b[0]), m(a[1], b[1])];
        Self {
            cue: 0,
            progress: 0.,
            dx: m(self.dx, b.dx),
            rise: m(self.rise, b.rise),
            roll: m(self.roll, b.roll),
            yaw: m(self.yaw, b.yaw),
            nod: m(self.nod, b.nod),
            tall: m(self.tall, b.tall),
            arms: pair(self.arms, b.arms),
            feet: pair(self.feet, b.feet),
            lids: pair(self.lids, b.lids),
            eyes: m(self.eyes, b.eyes),
            leaf: m(self.leaf, b.leaf),
            smile: m(self.smile, b.smile),
        }
    }
}
fn ease(x: f32) -> f32 {
    let v = x.clamp(0., 1.);
    v * v * v * (v * (v * 6. - 15.) + 10.)
}
fn bell(x: f32, center: f32, width: f32) -> f32 {
    1. - ease((x - center).abs() / width)
}
fn arc(x: f32, start: f32, end: f32) -> f32 {
    let x = ((x - start) / (end - start)).clamp(0., 1.);
    4. * x * (1. - x)
}

#[derive(Debug, PartialEq, Eq, Copy, Clone)]
enum Move {
    Wave,
    Skip,
    Wink,
    Stretch,
    Bow,
    Curious,
    Skater,
    Trace,
    Catch,
    Sway,
    Tiptoe,
    Doze,
    Juggle,
    Hop,
    Ponder,
    Clap,
    Read,
    Sniff,
    Drum,
    Spin,
    Hush,
    Listen,
    Peek,
    Sail,
    Shake,
    Surprise,
    Salute,
    Polka,
    Reach,
    Breeze,
}
use Move::*;
const REPERTOIRE: &[Move] = &[
    Wave, Skip, Wink, Stretch, Bow, Curious, Skater, Trace, Catch, Sway, Tiptoe, Doze, Juggle, Hop,
    Ponder, Clap, Read, Sniff, Drum, Spin, Hush, Listen, Peek, Sail, Shake, Surprise, Salute,
    Polka, Reach, Breeze,
];
#[derive(Debug, Copy, Clone, PartialEq, Eq)]
pub enum Reason {
    Free,
    Hello,
    Navigate,
    Reading,
    Find,
    Chat,
    Think,
    Compose,
    Sending,
    Record,
    Calendar,
    Delivered,
    Attention,
    Fault,
    Lost,
    Online,
    Theme,
    Options,
    Transfer,
    Nudge,
    Work,
    Inspect,
}
impl Reason {
    fn options(self) -> (&'static [Move], &'static str) {
        use Reason::*;
        match self {
            Free => (REPERTOIRE, ""),
            Hello => (&[Wave, Salute, Skip], "hello"),
            Navigate => (&[Tiptoe, Skater, Sail, Bow], "route"),
            Reading => (&[Read, Trace, Listen], "read"),
            Find => (&[Peek, Curious, Sniff], "search"),
            Chat => (&[Wave, Listen, Curious], "chat"),
            Think => (&[Ponder, Trace, Listen], "think"),
            Compose => (&[Drum, Read, Trace], "write"),
            Sending => (&[Sail, Reach, Salute], "send"),
            Record => (&[Bow, Drum, Read], "write"),
            Calendar => (&[Trace, Read, Tiptoe], "date"),
            Delivered => (&[Clap, Polka, Hop, Spin], "celebrate"),
            Attention => (&[Hush, Curious, Listen], "wait"),
            Fault => (&[Shake, Hush, Surprise], "warn"),
            Lost => (&[Shake, Peek, Hush], "offline"),
            Online => (&[Reach, Wave, Skip], "online"),
            Theme => (&[Spin, Juggle, Breeze, Catch], "paint"),
            Options => (&[Trace, Salute, Sniff], "tune"),
            Transfer => (&[Catch, Skater, Tiptoe], "download"),
            Nudge => (&[Wink, Polka, Juggle, Spin, Hop], "heart"),
            Work => (&[Drum, Trace, Skater, Salute], "run"),
            Inspect => (&[Read, Curious, Ponder], "inspect"),
        }
    }
    pub fn task(status: &str) -> Self {
        match status {
            "delivered" => Self::Delivered,
            "failed" | "rejected" => Self::Fault,
            _ => Self::Attention,
        }
    }
}

#[derive(Clone, Copy)]
struct Clip {
    kind: Move,
    reason: Reason,
    length: f32,
    side: f32,
    strength: f32,
    tempo: f32,
    seed: f32,
    elapsed: f32,
}
impl Clip {
    fn phase(self) -> f32 {
        (self.elapsed / self.length).clamp(0., 1.)
    }
    fn accent(self) -> &'static str {
        let tag = self.reason.options().1;
        if !tag.is_empty() {
            return tag;
        }
        match self.kind {
            Wave | Salute => "hello",
            Skip | Hop | Polka => "bounce",
            Wink => "heart",
            Doze => "rest",
            Read => "read",
            Sniff | Breeze => "leaf",
            Ponder => "think",
            Juggle => "juggle",
            Sail | Skater => "route",
            Catch | Reach => "catch",
            Tiptoe => "steps",
            Shake | Hush | Listen => "listen",
            Clap | Spin | Surprise => "twinkle",
            Curious | Peek => "search",
            _ => "drift",
        }
    }
    fn sample(self) -> Body {
        let p = self.phase();
        let s = self.side;
        let near = usize::from(s > 0.);
        let far = 1 - near;
        let f = p * TAU;
        let beat = (f * self.tempo).sin();
        let circle = f.sin();
        let bounce = |start, end| arc(p, start, end);
        let mut b = Body::default();
        match self.kind {
            Wave => {
                b.arms[near] = 1.62 + 0.59 * beat;
                b.roll = -s * (0.14 + 0.07 * beat);
                b.yaw = s * 0.22;
                b.smile = 0.31;
            }
            Skip => {
                b.dx = 0.21 * s * circle;
                b.rise = 0.31 * bounce(0.15, 0.49) + 0.17 * bounce(0.55, 0.87);
                b.tall = -0.12 * (bell(p, 0.13, 0.11) + bell(p, 0.50, 0.11));
                b.feet = [beat * 0.62, -beat * 0.62];
                b.arms = [0.5 + beat * 0.45, 0.5 - beat * 0.45];
                b.roll = 0.18 * circle;
            }
            Wink => {
                b.lids[near] = bell(p, 0.43, 0.15) + bell(p, 0.69, 0.12);
                b.roll = 0.25 * s;
                b.arms[near] = 0.95 + 0.34 * circle;
                b.smile = 0.42;
                b.eyes = 0.42 * s;
            }
            Stretch => {
                b.tall = 0.13;
                b.nod = -0.23;
                b.arms = [1.95 + 0.16 * circle, 1.95 - 0.16 * circle];
                b.lids = [0.96 * bell(p, 0.47, 0.36); 2];
                b.roll = 0.2 * circle;
            }
            Bow => {
                b.nod = 0.45 * bell(p, 0.53, 0.36);
                b.tall = -b.nod * 0.22;
                b.lids = [b.nod * 2.; 2];
                b.arms = [-0.32; 2];
                b.leaf = 0.34 * beat;
            }
            Curious => {
                b.yaw = s * (0.44 - 0.76 * ease((p - 0.38) * 4.5));
                b.eyes = 2. * b.yaw;
                b.roll = s * 0.24 * circle;
                b.nod = -0.16;
                b.arms[near] = 0.72;
            }
            Skater => {
                b.dx = 0.35 * s * circle;
                b.roll = -0.32 * s * f.cos();
                b.yaw = 0.49 * s * f.cos();
                b.arms = [0.83, 0.72];
                b.feet[near] = 0.63 * beat;
                b.rise = 0.063;
            }
            Trace => {
                b.arms[near] = 0.9 + 0.72 * beat;
                b.eyes = s * 0.75;
                b.yaw = s * 0.36;
                b.nod = 0.26 * (self.tempo * f).cos();
                b.roll = s * 0.12;
            }
            Catch => {
                b.nod = -0.36 * (1. - ease((p - 0.54) * 6.));
                b.yaw = s * 0.39;
                b.eyes = s;
                b.rise = 0.39 * bounce(0.27, 0.71);
                b.tall = -0.11 * (bell(p, 0.25, 0.11) + bell(p, 0.74, 0.13));
                b.arms[near] = 2.01 * bell(p, 0.48, 0.4) + 0.35;
                b.arms[far] = 0.53;
                b.roll = -s * 0.19;
            }
            Sway => {
                b.roll = 0.27 * beat;
                b.dx = 0.09 * beat;
                b.arms = [0.61 + 0.48 * beat, 0.61 - 0.48 * beat];
                b.leaf = -0.28 * beat;
                b.smile = 0.27;
            }
            Tiptoe => {
                b.yaw = s * 0.5;
                b.dx = s * 0.19;
                b.feet = [0.57 * beat, -0.57 * beat];
                b.rise = 0.12 * beat.abs();
                b.tall = 0.06;
                b.roll = 0.12 * beat;
            }
            Doze => {
                b.lids = [0.98; 2];
                b.nod = 0.19 + 0.14 * circle;
                b.tall = -0.104 + 0.035 * beat;
                b.roll = s * 0.15;
                b.arms = [-0.37; 2];
                b.smile = -0.35;
            }
            Juggle => {
                b.arms = [0.83 + beat * 0.71, 0.83 - beat * 0.71];
                b.yaw = -beat * 0.41;
                b.roll = 0.13 * beat;
                b.nod = -0.21;
                b.eyes = -beat;
            }
            Hop => {
                b.rise = 0.43 * bounce(0.23, 0.69) + 0.06 * bounce(0.74, 0.9);
                b.tall = -0.13 * (bell(p, 0.21, 0.12) + bell(p, 0.716, 0.112)) + b.rise * 0.17;
                b.arms = [3.64 * b.rise; 2];
                b.feet = [0.52, -0.42];
                b.smile = 0.38;
                b.roll = s * 0.13;
            }
            Ponder => {
                b.yaw = 0.24 * s;
                b.eyes = s * 0.73;
                b.nod = -0.194 + 0.09 * beat;
                b.arms[near] = 0.76 + 0.19 * beat;
                b.roll = 0.26 * s;
                b.leaf = 0.22 * beat;
            }
            Clap => {
                b.arms = [0.97 + 0.89 * beat; 2];
                b.rise = 0.135 * beat * beat;
                b.nod = 0.16 * beat;
                b.lids = [0.84 * beat.max(0.).powi(4); 2];
                b.smile = 0.35;
            }
            Read => {
                b.nod = 0.28;
                b.eyes = 0.86 * beat;
                b.yaw = 0.21 * beat;
                b.arms = [0.29, 0.39];
                b.tall = -0.06;
            }
            Sniff => {
                b.nod = 0.21 * beat;
                b.yaw = 0.36 * s;
                b.dx = 0.196 * s;
                b.roll = 0.18 * s;
                b.tall = 0.06 * beat;
                b.leaf = 0.19 * beat;
            }
            Drum => {
                b.arms = [0.35 + 0.53 * beat, 0.35 - 0.53 * beat];
                b.nod = 0.15 - 0.11 * beat;
                b.roll = 0.093 * beat;
                b.eyes = 0.42 * beat;
            }
            Spin => {
                b.yaw = s * TAU * ease((p - 0.16) / 0.67);
                b.rise = 0.26 * bounce(0.15, 0.86);
                b.arms = [0.94; 2];
                b.tall = -0.08 * bell(p, 0.86, 0.09);
                b.roll = 0.16 * circle;
            }
            Hush => {
                b.nod = 0.15 * circle;
                b.roll = -0.14 * s;
                b.arms[near] = 0.53;
                b.smile = -0.36;
                b.lids = [0.53 * bell(p, 0.67, 0.20); 2];
            }
            Listen => {
                b.roll = -s * 0.28;
                b.yaw = s * 0.43;
                b.dx = s * 0.124;
                b.arms[far] = 1.17;
                b.leaf = s * (0.32 + 0.23 * beat);
            }
            Peek => {
                b.dx = 0.332 * s;
                b.yaw = s * 0.45;
                b.roll = s * (0.27 - 0.091 * beat);
                b.tall = -0.13 * circle;
                b.eyes = s * 0.89;
                b.arms[near] = 0.42;
            }
            Sail => {
                b.rise = 0.28 + 0.09 * circle;
                b.roll = -s * 0.26;
                b.yaw = s * 0.48;
                b.arms = [1.24 + 0.35 * beat; 2];
                b.feet = [0.42, 0.32];
                b.dx = 0.22 * s * circle;
            }
            Shake => {
                b.yaw = 0.44 * beat;
                b.nod = 0.14;
                b.tall = -0.05;
                b.leaf = -0.34 * beat;
                b.smile = -0.64;
                b.lids = [0.43; 2];
            }
            Surprise => {
                b.rise = 0.27 * bounce(0.16, 0.55);
                b.tall = 0.08;
                b.arms = [1.11; 2];
                b.nod = -0.11;
                b.smile = -0.65;
                b.leaf = 0.35 * circle;
            }
            Salute => {
                b.arms[near] = 1.72 - 0.48 * bell(p, 0.42, 0.18);
                b.yaw = 0.23 * s;
                b.nod = -0.14 + 0.17 * beat;
                b.tall = 0.065;
            }
            Polka => {
                b.arms = [0.77 + 0.74 * beat, 0.77 - 0.74 * beat];
                b.feet = [0.65 * beat, -0.65 * beat];
                b.yaw = 0.51 * circle;
                b.roll = 0.22 * beat;
                b.rise = 0.23 * beat * beat;
                b.dx = 0.18 * circle;
            }
            Reach => {
                b.arms[near] = 1.84;
                b.roll = -0.29 * s;
                b.tall = 0.11;
                b.eyes = s;
                b.nod = -0.2;
                b.feet[far] = 0.49;
                b.rise = 0.04 + 0.04 * beat;
            }
            Breeze => {
                b.arms = [0.77 + 0.26 * circle; 2];
                b.lids = [0.92 * bell(p, 0.54, 0.33); 2];
                b.leaf = 0.46 * beat;
                b.roll = s * 0.15;
                b.nod = -0.23;
            }
        }
        // Anticipation, follow-through, and soft return to a compatible rest pose.
        let envelope = ease(p / 0.19) * (1. - ease((p - 0.76) / 0.24));
        let mut out = Body::default().mix(b, envelope);
        out.dx *= self.strength;
        out.rise *= self.strength;
        out.roll *= self.strength;
        if self.kind == Spin {
            out.yaw = b.yaw;
        }
        out
    }
}

// A shuffle bag guarantees one performance of each autonomous gesture per
// cycle. Recent event reactions also participate in the no-repeat window.
pub struct Player {
    rng: StdRng,
    bag: Vec<Move>,
    recent: VecDeque<Move>,
    clip: Option<Clip>,
    outgoing: Option<Clip>,
    rest: f32,
    pending: Option<Reason>,
    settle: f32,
    blink_in: f32,
    blink_age: f32,
    look_in: f32,
    target: f32,
    look: f32,
    head: f32,
    age: f32,
    intro: bool,
    state: SharedString,
    heading: SharedString,
    scene: i32,
    taps: i32,
    online: bool,
    accent: SharedString,
    pub body: Rc<Cell<Body>>,
}
impl Default for Player {
    fn default() -> Self {
        Self::new(StdRng::from_entropy())
    }
}
impl Player {
    fn new(rng: StdRng) -> Self {
        Self {
            rng,
            bag: Vec::new(),
            recent: VecDeque::new(),
            clip: None,
            outgoing: None,
            rest: 0.,
            pending: None,
            settle: 0.,
            blink_in: 1.3,
            blink_age: 9.,
            look_in: 0.5,
            target: 0.,
            look: 0.,
            head: 0.,
            age: 0.,
            intro: true,
            state: Default::default(),
            heading: Default::default(),
            scene: -1,
            taps: 0,
            online: true,
            accent: Default::default(),
            body: Default::default(),
        }
    }
    pub fn reset(&mut self) {
        if !self.intro {
            let body = self.body.clone();
            *self = Self::default();
            self.body = body;
            self.body.set(Body::default());
        }
    }
    fn choose(&mut self, why: Reason) -> Clip {
        let kind = if why == Reason::Free {
            if self.bag.is_empty() {
                self.bag.extend_from_slice(REPERTOIRE);
                self.bag.shuffle(&mut self.rng);
            }
            let index = self.bag.iter().rposition(|m| !self.recent.contains(m));
            if let Some(i) = index {
                self.bag.swap_remove(i)
            } else {
                // When events consumed all the remaining gestures recently,
                // play a short separator before returning to the pending bag.
                let mut fresh = REPERTOIRE
                    .iter()
                    .copied()
                    .filter(|m| !self.recent.contains(m))
                    .collect::<Vec<_>>();
                fresh.shuffle(&mut self.rng);
                fresh[0]
            }
        } else {
            let mut options = why.options().0.to_vec();
            options.shuffle(&mut self.rng);
            *options
                .iter()
                .max_by_key(|kind| {
                    self.recent
                        .iter()
                        .position(|m| m == *kind)
                        .unwrap_or(usize::MAX)
                })
                .unwrap()
        };
        self.recent.retain(|&m| m != kind);
        self.recent.push_front(kind);
        self.recent.truncate(6);
        let length = match kind {
            Stretch | Doze | Breeze => self.rng.gen_range(3.35..4.7),
            Tiptoe | Spin | Polka | Sail | Juggle | Drum => self.rng.gen_range(2.48..3.23),
            _ => self.rng.gen_range(1.86..2.95),
        };
        let tempo = if matches!(kind, Drum | Polka | Juggle | Clap) {
            self.rng.gen_range(3.1..4.3)
        } else {
            self.rng.gen_range(1.61..3.08)
        };
        Clip {
            kind,
            reason: why,
            length,
            tempo,
            elapsed: 0.,
            side: if self.rng.gen_bool(0.5) { -1. } else { 1. },
            strength: self.rng.gen_range(0.82..1.07),
            seed: self.rng.gen_range(0.01..0.99),
        }
    }
    pub fn request(&mut self, why: Reason) {
        // A refresh, debounced search or focus restoration may paint the
        // same state twice. Don't interrupt its existing performance.
        if self
            .clip
            .is_some_and(|c| c.reason == why && c.elapsed < 1.2)
            && !matches!(why, Reason::Delivered | Reason::Fault | Reason::Nudge)
        {
            return;
        }

        let priority = |r: Reason| match r {
            Reason::Delivered | Reason::Fault | Reason::Lost | Reason::Online => 4,
            Reason::Nudge | Reason::Attention => 3,
            Reason::Navigate | Reason::Reading | Reason::Work => 1,
            _ => 2,
        };
        if self
            .pending
            .is_none_or(|old| priority(why) >= priority(old))
        {
            self.pending = Some(why);
            // Heading, data and the final layout often arrive on consecutive
            // ticks. Coalesce those signals and keep genuine notices immediate.
            self.settle = match why {
                Reason::Navigate | Reason::Sending => 0.22,
                Reason::Work | Reason::Reading | Reason::Compose | Reason::Inspect => 0.12,
                _ => 0.,
            };
        }
    }
    fn detect(&mut self, ui: &Desk, s: &Studio<'_>) {
        let state = ui.get_situation();
        let online = !ui.get_offline();
        if self.intro {
            self.intro = false;
            self.request(if online { Reason::Hello } else { Reason::Lost });
        } else {
            if self.heading != ui.get_heading() {
                self.request(Reason::Navigate);
            }
            if state != self.state {
                let r = match state.as_str() {
                    "find" => Some(Reason::Find),
                    "thinking" => Some(Reason::Think),
                    "chat" => Some(Reason::Chat),
                    "typing" => Some(Reason::Compose),
                    "send" => Some(Reason::Sending),
                    "read" => Some(Reason::Reading),
                    "calendar" => Some(Reason::Calendar),
                    "paint" => Some(Reason::Theme),
                    "daily" => Some(Reason::Record),
                    "settings" => Some(Reason::Options),
                    "transferring" => Some(Reason::Transfer),
                    "work" => Some(Reason::Work),
                    "inspect" => Some(Reason::Inspect),
                    "waiting" => Some(Reason::Attention),
                    _ => None,
                };
                if let Some(why) = r {
                    self.request(why);
                }
            }
            if self.scene != s.get_scene() {
                self.request(Reason::Theme);
            }
            if self.taps != s.get_taps() {
                self.request(Reason::Nudge);
            }
            if self.online != online {
                self.request(if online { Reason::Online } else { Reason::Lost });
            }
        }
        self.heading = ui.get_heading();
        self.state = state;
        self.scene = s.get_scene();
        self.taps = s.get_taps();
        self.online = online;
    }
    fn advance(&mut self, dt: f32, pointer: Option<(f32, f32)>) -> (Body, Option<Clip>) {
        self.age += dt;
        self.settle -= dt;
        self.rest -= dt;
        if let Some(c) = &mut self.clip {
            c.elapsed += dt;
        }
        if let Some(c) = &mut self.outgoing {
            c.elapsed += dt;
        }
        let can_interrupt = self.clip.is_none_or(|c| {
            c.elapsed
                >= match c.reason {
                    Reason::Delivered | Reason::Fault | Reason::Lost | Reason::Online => {
                        c.length * 0.8
                    }
                    Reason::Navigate | Reason::Sending | Reason::Hello => 0.48,
                    _ => 0.42,
                }
        });
        // A spin must finish a full turn before yielding. Never interpolate a
        // wrapped angle across the long arc.
        let can_interrupt = can_interrupt
            && self
                .clip
                .is_none_or(|c| c.kind != Spin || c.phase() >= 0.93);
        if can_interrupt && self.settle <= 0. && (self.pending.is_some() || self.rest <= 0.) {
            let why = self.pending.take().unwrap_or(Reason::Free);
            let next = self.choose(why);
            self.outgoing = self.clip.replace(next);
            self.rest = next.length + self.rng.gen_range(0.31..1.52);
            self.accent = next.accent().into();
            #[cfg(feature = "local-fixture")]
            crate::stage::diagnostic(&format!(
                "motion t={:.3} {:?} {:?} len={:.3} side={} gain={:.3} tempo={:.3}",
                self.age, why, next.kind, next.length, next.side, next.strength, next.tempo
            ));
        }
        let now = self.clip;
        let mut body = now.map(Clip::sample).unwrap_or_default();
        if let (Some(old), Some(next)) = (self.outgoing, now) {
            let mut previous = old.sample();
            if old.kind == Spin && old.phase() > 0.9 {
                previous.yaw = 0.;
            }
            body = previous.mix(body, ease(next.elapsed / 0.30));
            if next.elapsed >= 0.30 {
                self.outgoing = None;
            }
        }
        self.look_in -= dt;
        if self.look_in <= 0. {
            self.look_in = self.rng.gen_range(1.2..3.8);
            self.target = self.rng.gen_range(-0.64..0.71);
        }
        self.blink_in -= dt;
        self.blink_age += dt;
        if self.blink_in <= 0. {
            self.blink_age = 0.;
            self.blink_in = if self.rng.gen_bool(0.096) {
                0.34
            } else {
                self.rng.gen_range(2.3..5.8)
            };
        }
        let (x, y) = pointer.unwrap_or((self.target, 0.));
        let follow = 1. - (-dt * 9.8).exp();
        self.look += (x - self.look) * follow;
        self.head += (y - self.head) * follow;
        let t = self.age;
        let breath = (t * 2.31 + 0.45 * (t * 0.74).sin()).sin();
        body.tall += 0.028 * breath;
        body.roll += 0.053 * (1.45 * t).sin();
        body.nod += 0.037 * (t * 1.97).sin() + self.head * 0.214;
        body.yaw += 0.081 * (t * 1.23).sin() + self.look * 0.33;
        body.eyes = (body.eyes + 0.72 * self.look).clamp(-1., 1.);
        body.leaf += 0.13 * (t * 3.7 + 0.56 * (t * 1.67).sin()).sin() - 0.52 * body.roll;
        for i in 0..2 {
            body.lids[i] = body.lids[i]
                .max(bell(self.blink_age, 0.103, 0.103))
                .min(0.976);
            body.arms[i] += 0.11 + 0.18 * (t * 2.32 + i as f32 * 1.82).sin();
        }
        (body, now)
    }
    pub fn present(&mut self, ui: &Desk, dt: f32) {
        let s = ui.global::<Studio>();
        self.detect(ui, &s);
        let pointer = s.get_following().then(|| (s.get_look_x(), s.get_look_y()));
        let (b, c) = self.advance(dt.min(0.064), pointer);
        let mut actor = b;
        if let Some(clip) = c {
            actor.cue = match clip.reason {
                Reason::Hello | Reason::Nudge => 1,
                Reason::Think | Reason::Find | Reason::Attention | Reason::Inspect => 2,
                Reason::Delivered => 3,
                _ => 0,
            };
            actor.progress = clip.phase();
        }
        self.body.set(actor);
        if let Some(c) = c {
            let expression = if b.lids[0].max(b.lids[1]) > 0.78 {
                2
            } else if b.smile > 0.13 {
                8
            } else if b.nod > 0.153 {
                4
            } else if b.rise > 0.19 {
                6
            } else if b.arms[1] > 0.7 {
                5
            } else {
                0
            };
            s.set_actor(ActorCue {
                tag: self.accent.clone(),
                phase: c.phase(),
                flip: c.side,
                seed: c.seed,
                dx: b.dx,
                lift: b.rise,
                lean: b.roll,
                height: b.tall,
                face: expression,
                eye: b.eyes,
            });
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn taps_never_repeat_the_last_action_or_line() {
        let mut rng = StdRng::seed_from_u64(7);
        let mut last = (0, "", 0);
        let mut seen = std::collections::HashSet::new();
        for _ in 0..150 {
            let next = greeting(last.0, &mut rng);
            assert_ne!(last.0, next.0);
            assert_ne!(last.1, next.1);
            seen.insert(next.0);
            last = next;
        }
        assert_eq!(seen.len(), 5);
    }

    #[test]
    fn full_bag_then_reshuffle_not_a_short_loop() {
        let run = |seed| {
            let mut p = Player::new(StdRng::seed_from_u64(seed));
            let mut result = vec![];
            for _ in 0..90 {
                let c = p.choose(Reason::Free);
                assert!(!result.iter().rev().take(6).any(|kind| *kind == c.kind));
                result.push(c.kind);
            }
            for bag in result.chunks(30) {
                assert!(REPERTOIRE.iter().all(|m| bag.contains(m)));
            }
            result
        };
        assert_ne!(run(14), run(15));
    }
    #[test]
    fn real_task_states_have_distinct_reactions() {
        assert_eq!(Reason::task("delivered"), Reason::Delivered);
        assert_eq!(Reason::task("failed"), Reason::Fault);
        assert_eq!(Reason::task("waiting_input"), Reason::Attention);
        let mut p = Player::new(StdRng::seed_from_u64(7));
        p.request(Reason::Delivered);
        p.request(Reason::Navigate);
        p.request(Reason::Think);
        let (_, c) = p.advance(0.016, None);
        assert_eq!(c.unwrap().accent(), "celebrate");
        let mut prev = None;
        for _ in 0..90 {
            let c = p.choose(Reason::Find);
            assert_ne!(prev, Some(c.kind));
            prev = Some(c.kind);
        }
    }
    #[test]
    fn routing_and_data_arrival_produce_one_reaction() {
        let mut p = Player::new(StdRng::seed_from_u64(12));
        p.request(Reason::Navigate);
        for _ in 0..4 {
            assert!(p.advance(0.016, None).1.is_none());
        }
        p.request(Reason::Reading);
        for _ in 0..16 {
            p.advance(0.016, None);
        }
        assert_eq!(p.recent.len(), 1);
        assert_eq!(p.clip.unwrap().reason, Reason::Reading);
    }
    #[test]
    fn interruption_and_return_are_continuous() {
        let mut p = Player::new(StdRng::seed_from_u64(99));
        let mut prev = Body::default();
        for i in 0..18000 {
            if i % 61 == 0 {
                p.request(
                    [
                        Reason::Nudge,
                        Reason::Transfer,
                        Reason::Find,
                        Reason::Theme,
                        Reason::Attention,
                    ][i / 61 % 5],
                );
            }
            let (b, _) = p.advance(1. / 60., None);
            assert!(
                (b.dx - prev.dx).abs() < 0.1
                    && (b.roll - prev.roll).abs() < 0.12
                    && (b.rise - prev.rise).abs() < 0.13
            );
            let yaw = (b.yaw - prev.yaw).rem_euclid(TAU);
            assert!(yaw.min(TAU - yaw) < 0.24);
            assert!(b.tall.abs() < 0.20 && b.rise >= 0.);
            prev = b;
        }
    }
}
