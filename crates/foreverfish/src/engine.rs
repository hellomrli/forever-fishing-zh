use crate::{
    audio::Bite,
    config::{Config, Keypress},
    vision::IconMatch,
};
use rand::{rngs::StdRng, Rng, SeedableRng};
use serde::Serialize;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
pub enum State {
    Idle,
    Lure,
    Jump,
    Casting,
    Waiting,
    Looting,
    Resting,
    Paused,
    Quitting,
    Stopped,
}

impl State {
    pub fn label(self) -> &'static str {
        match self {
            Self::Idle => "检查金色齿轮",
            Self::Lure => "补充鱼饵 / 食物",
            Self::Jump => "等待落地",
            Self::Casting => "寻找金色齿轮",
            Self::Waiting => "等待咬钩声音",
            Self::Looting => "完成拾取后继续抛竿",
            Self::Resting => "休息等待",
            Self::Paused => "已暂停",
            Self::Quitting => "等待退出游戏",
            Self::Stopped => "已停止",
        }
    }
    fn busy(self) -> bool {
        matches!(self, Self::Casting | Self::Waiting | Self::Looting)
    }
}

#[derive(Clone, Debug, Default, Serialize)]
pub struct Stats {
    pub casts: u64,
    pub catches: u64,
    pub misses: u64,
    pub bites: u64,
    pub elapsed_s: f64,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Action {
    Press { key: String, hold_ms: u32 },
    ReturnFocus,
    ResetDetection,
    Message(String),
    Finished(String),
}

#[derive(Clone, Debug)]
pub struct Observation {
    pub alive: bool,
    pub focused: bool,
    pub minimized: bool,
    pub resized: bool,
    pub icon: Option<IconMatch>,
    pub bite: Option<Bite>,
    pub scan_note: Option<String>,
}

/// Ignore brief icon flicker; a fresh observation must confirm the sustained absence.
const ICON_LOST_S: f64 = 1.0; // Let the 0.8 s sound fingerprint arrive before recasting.
pub const MEASURE_AFTER_S: f64 = 1.5;
const PICKUP_WAIT_S: f64 = 0.5;

impl Default for Observation {
    fn default() -> Self {
        Self {
            alive: true,
            focused: true,
            minimized: false,
            resized: false,
            icon: None,
            bite: None,
            scan_note: None,
        }
    }
}

/// Pure, nonblocking state machine: every delay is a deadline checked on the next tick.
/// Capture and key delivery are outside this type and can be replaced in regression tests.
pub struct Engine {
    pub cfg: Config,
    pub state: State,
    pub stats: Stats,
    pub icon: Option<IconMatch>,
    pub manual_paused: bool,
    pub skip_keypresses: bool,
    rng: StdRng,
    started: Option<f64>,
    deadline: f64,
    tick_at: f64,
    cast_at: f64,
    listen_at: f64,
    renewed_at: Vec<Option<f64>>,
    renewing: Option<usize>,
    disappeared: Option<f64>,
    misses: usize,
    next_break: Option<f64>,
    quit_tries: u32,
    stopping: bool,
    recast_pending: bool,
    focus_denied: bool,
}

impl Engine {
    pub fn new(cfg: Config) -> Self {
        Self::with_seed(cfg, rand::random())
    }
    pub fn with_seed(cfg: Config, seed: u64) -> Self {
        let renewed_at = vec![None; cfg.game.keypress.len()];
        Self {
            cfg,
            state: State::Idle,
            stats: Stats::default(),
            icon: None,
            manual_paused: false,
            skip_keypresses: false,
            rng: StdRng::seed_from_u64(seed),
            started: None,
            deadline: 0.0,
            tick_at: 0.0,
            cast_at: 0.0,
            listen_at: 0.0,
            renewed_at,
            renewing: None,
            disappeared: None,
            misses: 0,
            next_break: None,
            quit_tries: 0,
            stopping: false,
            recast_pending: false,
            focus_denied: false,
        }
    }
    pub fn toggle_pause(&mut self) {
        self.manual_paused = !self.manual_paused;
    }
    pub fn stop(&mut self) {
        self.stopping = true;
    }
    pub fn cast_at(&self) -> f64 {
        self.cast_at
    }
    pub fn wants_vision(&self, now: f64) -> bool {
        match self.state {
            State::Casting => {
                now - self.cast_at >= MEASURE_AFTER_S
                    && now < self.listen_at + self.cfg.run.cast_timeout_s
            }
            State::Idle => !self.recast_pending,
            State::Jump => now >= self.deadline && !self.recast_pending,
            State::Waiting => now < self.listen_at + self.cfg.run.cast_timeout_s,
            State::Looting => now < self.deadline,
            _ => false,
        }
    }
    /// Capture and key delivery may take time; gameplay deadlines start after delivery.
    pub fn key_pressed(&mut self, now: f64) {
        self.focus_denied = false;
        match self.state {
            State::Casting => {
                self.cast_at = now;
                self.listen_at = now;
            }
            State::Looting => self.deadline = now + PICKUP_WAIT_S,
            State::Lure | State::Jump | State::Quitting => {
                self.deadline += (now - self.tick_at).max(0.0);
            }
            _ => {}
        }
    }
    pub fn key_cancelled(&mut self) -> Vec<Action> {
        let mut actions = vec![Action::ReturnFocus, Action::ResetDetection];
        if self.state == State::Quitting {
            self.finish("退出按键发送前游戏失去焦点，已停止", &mut actions);
        } else {
            if self.state == State::Casting {
                self.stats.casts = self.stats.casts.saturating_sub(1);
            }
            if self.cfg.run.background && !self.manual_paused {
                self.focus_denied = true;
            }
            self.state = State::Paused;
            self.icon = None;
            self.renewing = None;
            self.recast_pending = false;
            actions.push(Action::Message(
                if self.focus_denied {
                    "后台钓鱼无法将游戏切到前台，请手动切回游戏窗口后继续"
                } else {
                    "按键发送前游戏失去焦点或已暂停；继续后先检查齿轮"
                }
                .into(),
            ));
        }
        actions
    }

    fn sync_keypress_clocks(&mut self) {
        if self.renewed_at.len() != self.cfg.game.keypress.len() {
            self.renewed_at.resize(self.cfg.game.keypress.len(), None);
        }
    }

    fn due_keypress(&mut self, now: f64) -> Option<(usize, Keypress)> {
        if self.skip_keypresses {
            return None;
        }
        self.sync_keypress_clocks();
        for (index, kp) in self.cfg.game.keypress.iter().enumerate() {
            let due = self.renewed_at[index].is_none_or(|at| now - at >= kp.every_minutes * 60.0);
            if due {
                return Some((index, kp.clone()));
            }
        }
        None
    }

    pub fn tick(&mut self, now: f64, observed: Observation) -> Vec<Action> {
        let mut actions = Vec::new();
        if self.state == State::Stopped {
            return actions;
        }
        self.tick_at = now;
        if self.started.is_none() {
            self.started = Some(now);
            self.schedule_break(now);
        }
        self.stats.elapsed_s = (now - self.started.unwrap()).max(0.0);
        if self.stopping {
            self.finish("用户停止", &mut actions);
            return actions;
        }
        if !observed.alive {
            self.finish(
                if self.state == State::Quitting {
                    "游戏已退出"
                } else {
                    "游戏窗口已关闭"
                },
                &mut actions,
            );
            return actions;
        }
        if observed.focused {
            self.focus_denied = false;
        }
        let background = self.cfg.run.background;
        let blocked_focus = if background {
            observed.minimized || self.focus_denied
        } else {
            !observed.focused || observed.minimized
        };
        let time_up = self.cfg.game.session_minutes > 0
            && self.stats.elapsed_s >= self.cfg.game.session_minutes as f64 * 60.0;
        if time_up
            && (!self.state.busy() || self.cfg.game.quit_key.trim().is_empty())
            && self.state != State::Quitting
        {
            if self.cfg.game.quit_key.trim().is_empty() {
                self.finish("会话时间已到", &mut actions);
                return actions;
            }
            if blocked_focus || self.manual_paused {
                self.finish("会话时间已到，游戏不在前台或已暂停", &mut actions);
                return actions;
            }
            self.state = State::Quitting;
            self.quit_tries = 1;
            self.deadline = now + 30.0;
            let key = self.cfg.game.quit_key.clone();
            self.press(key, &mut actions);
            actions.push(Action::Message(
                "会话时间已到，已按退出宏键，等待游戏关闭".into(),
            ));
            return actions;
        }
        if blocked_focus || self.manual_paused {
            if self.state == State::Quitting {
                self.finish("退出时游戏失去焦点，已停止发送按键", &mut actions);
                return actions;
            }
            if self.state != State::Paused {
                self.state = State::Paused;
                self.renewing = None;
                self.recast_pending = false;
                actions.push(Action::ReturnFocus);
                actions.push(Action::Message(
                    if self.manual_paused {
                        "手动暂停；继续后先检查齿轮"
                    } else if observed.minimized {
                        "游戏窗口已最小化，恢复后先检查齿轮"
                    } else if self.focus_denied {
                        "后台钓鱼无法将游戏切到前台，请手动切回游戏窗口后继续"
                    } else {
                        "游戏未在前台或已最小化，切回后先检查齿轮"
                    }
                    .into(),
                ));
                actions.push(Action::ResetDetection);
            }
            return actions;
        }
        if self.state == State::Paused {
            self.icon = None;
            self.misses = 0;
            self.disappeared = None;
            self.renewing = None;
            self.state = State::Idle;
            actions.push(Action::ResetDetection);
            actions.push(Action::Message("已恢复，先检查金色齿轮".into()));
            return actions;
        }
        if observed.resized {
            self.icon = None;
            self.misses = 0;
            self.disappeared = None;
        }
        match self.state {
            State::Idle | State::Jump if self.state == State::Idle || now >= self.deadline => {
                if !self.recast_pending {
                    let Some(icon) = observed.icon else {
                        return actions; // No screenshot yet: absence has not been established.
                    };
                    if icon.accepted(self.cfg.vision.icon_threshold) {
                        self.found(now, icon, &mut actions);
                        return actions;
                    }
                }
                if self.state == State::Jump {
                    self.cast(now, &mut actions);
                } else {
                    self.prepare_cast(now, &mut actions);
                }
            }
            State::Lure if now >= self.deadline => {
                if let Some(index) = self.renewing.take() {
                    self.sync_keypress_clocks();
                    if index < self.renewed_at.len() {
                        self.renewed_at[index] = Some(now);
                    }
                }
                self.state = State::Idle;
                actions.push(Action::Message("定时按键等待完成".into()));
            }
            State::Casting => {
                if now - self.cast_at >= MEASURE_AFTER_S {
                    if now >= self.listen_at + self.cfg.run.cast_timeout_s {
                        self.bite_timeout(now, time_up, &mut actions);
                    } else if let Some(icon) = observed.icon {
                        if icon.accepted(self.cfg.vision.icon_threshold) {
                            self.found(now, icon, &mut actions);
                        } else if now - self.cast_at >= self.cfg.run.icon_timeout_s {
                            let message = match observed.scan_note.filter(|s| !s.is_empty()) {
                                Some(detail) => format!(
                                    "抛竿后未出现金色齿轮（{detail}）；请检查命令、校准和识别范围"
                                ),
                                None => "抛竿后未出现金色齿轮，请检查命令、校准和识别范围".into(),
                            };
                            self.miss(now, &message, &mut actions);
                        }
                    }
                }
            }
            State::Waiting => {
                if let Some(bite) = observed.bite {
                    self.stats.bites += 1;
                    let key = self.cfg.game.interact_key.clone();
                    self.press(key.clone(), &mut actions);
                    self.state = State::Looting;
                    self.deadline = now + PICKUP_WAIT_S;
                    self.misses = 0;
                    self.disappeared = None;
                    actions.push(Action::Message(format!(
                        "听到咬钩声音 {}（{:.2}），立即按 {key} 起杆；{PICKUP_WAIT_S} 秒后继续抛竿",
                        bite.clip, bite.score,
                    )));
                    return actions; // Sound wins over a missing icon in the same tick.
                }
                if now >= self.listen_at + self.cfg.run.cast_timeout_s {
                    self.bite_timeout(now, time_up, &mut actions);
                    return actions; // A capture finishing late must not delay the recast.
                }
                if let Some(icon) = observed.icon {
                    if icon.accepted(self.cfg.vision.icon_threshold) {
                        self.icon = Some(icon);
                        self.misses = 0;
                        self.disappeared = None;
                    } else {
                        self.misses += 1;
                        self.disappeared.get_or_insert(now);
                    }
                    if self.misses >= 3
                        && self.disappeared.is_some_and(|at| now - at >= ICON_LOST_S)
                    {
                        self.miss(now, "金色齿轮持续消失，准备下一竿", &mut actions);
                    }
                }
            }
            State::Looting => {
                // Presence only informs the estimated catch count. The old gear and
                // duplicate sounds cannot restart the bite timer after a reel.
                if let Some(icon) = observed.icon {
                    if icon.accepted(self.cfg.vision.icon_threshold) {
                        self.misses = 0;
                        self.disappeared = None;
                    } else {
                        self.misses += 1;
                        self.disappeared.get_or_insert(now);
                    }
                }
                if now >= self.deadline {
                    if self.misses >= 2 && self.disappeared.is_some() {
                        self.stats.catches += 1;
                        actions.push(Action::Message("已观察到齿轮消失，估计收杆 +1".into()));
                    }
                    self.recast_pending = true;
                    self.rest(now, 0.0, &mut actions);
                    if now >= self.deadline && !time_up {
                        self.prepare_cast(now, &mut actions);
                    }
                }
            }
            State::Resting if now >= self.deadline => {
                self.state = State::Idle;
            }
            State::Quitting if now >= self.deadline => {
                if self.quit_tries >= 3 {
                    self.finish("已尝试退出宏 3 次，游戏仍未关闭，请检查宏", &mut actions);
                } else {
                    self.quit_tries += 1;
                    self.deadline = now + 30.0;
                    let key = self.cfg.game.quit_key.clone();
                    self.press(key, &mut actions);
                }
            }
            _ => {}
        }
        actions
    }

    fn bite_timeout(&mut self, now: f64, time_up: bool, actions: &mut Vec<Action>) {
        let message = format!(
            "{:.0} 秒内没有识别到咬钩声音，重新抛竿",
            self.cfg.run.cast_timeout_s
        );
        if time_up {
            self.miss(now, &message, actions);
        } else {
            self.stats.misses += 1;
            actions.push(Action::Message(message));
            self.cast(now, actions);
        }
    }

    fn press(&mut self, key: String, actions: &mut Vec<Action>) {
        let jitter = self.cfg.behavior.key_hold_jitter_ms as f64;
        let hold = (self.cfg.run.key_hold_ms as f64 + self.uniform(-jitter, jitter)).round() as u32;
        actions.push(Action::Press { key, hold_ms: hold });
    }
    fn prepare_cast(&mut self, now: f64, actions: &mut Vec<Action>) {
        if let Some((index, kp)) = self.due_keypress(now) {
            self.press(kp.key.clone(), actions);
            if self.cfg.run.background && kp.cast_s >= 1.0 {
                actions.push(Action::ReturnFocus);
            }
            self.renewing = Some(index);
            self.state = State::Lure;
            self.deadline = now + kp.cast_s;
            actions.push(Action::Message(format!(
                "已按 {} 补充鱼饵 / 食物，等待 {:.1} 秒（每 {:.0} 分钟续期）",
                kp.key, kp.cast_s, kp.every_minutes
            )));
        } else if self.chance(self.cfg.behavior.jump_chance) {
            let key = self.cfg.behavior.jump_key.clone();
            self.press(key, actions);
            self.state = State::Jump;
            self.deadline = now + self.uniform(1.0, 1.5);
        } else {
            self.cast(now, actions);
        }
    }
    fn cast(&mut self, now: f64, actions: &mut Vec<Action>) {
        self.recast_pending = false;
        self.icon = None;
        self.disappeared = None;
        self.misses = 0;
        actions.push(Action::ResetDetection);
        let key = self.cfg.game.cast_key.clone();
        self.press(key, actions);
        if self.cfg.run.background {
            actions.push(Action::ReturnFocus);
        }
        self.cast_at = now;
        self.listen_at = now;
        self.stats.casts += 1;
        self.state = State::Casting;
        actions.push(Action::Message("已抛竿，等待浮漂落水后寻找金色齿轮".into()));
    }
    fn found(&mut self, now: f64, icon: IconMatch, actions: &mut Vec<Action>) {
        if self.cfg.run.background {
            actions.push(Action::ReturnFocus);
        }
        if self.state != State::Casting {
            self.listen_at = now;
        }
        self.icon = Some(icon);
        self.misses = 0;
        self.disappeared = None;
        self.state = State::Waiting;
        actions.push(Action::ResetDetection);
        actions.push(Action::Message(format!(
            "金色齿轮存在（{} 像素，得分 {:.2}），等待咬钩声音",
            icon.size, icon.score
        )));
    }
    fn miss(&mut self, now: f64, message: &str, actions: &mut Vec<Action>) {
        self.stats.misses += 1;
        let wait = self.uniform(self.cfg.run.pause_min_s, self.cfg.run.pause_max_s);
        self.rest(now, wait, actions);
        actions.push(Action::Message(message.into()));
    }
    fn rest(&mut self, now: f64, mut wait: f64, actions: &mut Vec<Action>) {
        if self.next_break.is_some_and(|at| now >= at) {
            wait += self.uniform(
                self.cfg.behavior.break_min_minutes,
                self.cfg.behavior.break_max_minutes,
            ) * 60.0;
            self.schedule_break(now + wait);
        }
        if self.cfg.game.session_minutes > 0 {
            wait = wait
                .min((self.cfg.game.session_minutes as f64 * 60.0 - self.stats.elapsed_s).max(0.0));
        }
        if self.cfg.run.background && wait > 0.0 {
            actions.push(Action::ReturnFocus);
        }
        self.deadline = now + wait;
        self.state = State::Resting;
        self.icon = None;
        actions.push(Action::ResetDetection);
    }
    fn schedule_break(&mut self, now: f64) {
        self.next_break = if self.cfg.behavior.break_every_max_minutes <= 0.0 {
            None
        } else {
            Some(
                now + self.uniform(
                    self.cfg.behavior.break_every_min_minutes,
                    self.cfg.behavior.break_every_max_minutes,
                ) * 60.0,
            )
        };
    }
    fn uniform(&mut self, lo: f64, hi: f64) -> f64 {
        if hi <= lo {
            lo
        } else {
            self.rng.gen_range(lo..=hi)
        }
    }
    fn chance(&mut self, probability: f64) -> bool {
        probability > 0.0 && self.rng.gen::<f64>() < probability
    }
    fn finish(&mut self, reason: &str, actions: &mut Vec<Action>) {
        actions.push(Action::ReturnFocus);
        self.state = State::Stopped;
        actions.push(Action::Finished(reason.into()));
    }
}
