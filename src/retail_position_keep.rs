//! Client-order pace control. Field pacemaker selection is deliberately supplied
//! by the caller; section handovers live in RaceField.
use crate::json::Value;
use crate::retail_physics::bounded_stat;
use crate::retail_random::RandomSource;

#[inline]
fn wisdom_logarithm(wisdom: f32) -> f32 {
    let argument = bounded_stat(wisdom) * 0.1;
    #[cfg(not(feature = "experimental-pacing-log"))]
    { (argument as f64).log10() as f32 }
    #[cfg(feature = "experimental-pacing-log")]
    {
        // Match the split, single-precision calculation observed in third-party
        // pacing thresholds. This is not a change to official-game arithmetic.
        // Adapted from SunPro's log10f reduction; see licenses/pacing-log.txt.
        // The inner logarithm retains our double-to-single rounding. This is
        // validated compatibility for these captures, not a full libc port.
        if argument.is_nan() { return argument; }
        let bits = argument.to_bits();
        let exponent = (bits >> 23) as i32 - 127;
        let adjust = i32::from(exponent < 0);
        let y = (exponent + adjust) as f32;
        let mantissa = f32::from_bits((bits & 0x007f_ffff) | (((127 - adjust) as u32) << 23));
        let logarithm = (mantissa as f64).ln() as f32;
        let low = y * f32::from_bits(0x3554_27db)
            + f32::from_bits(0x3ede_5bd9) * logarithm;
        low + y * f32::from_bits(0x3e9a_2080)
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Mode {
    SpeedUp,
    Overtake,
    PaceUp,
    PaceDown,
    Extra,
}

#[derive(Clone)]
pub struct Parameters {
    pub pacemaker_forward_range: f32,
    pub pacemaker_not_forward_count: usize,
    start_section: f32,
    end_section: f32,
    cooldown: f32,
    interval: f32,
    continue_sections: [f32; 2],
    base_distance: f32,
    distance_coefficient: f32,
    gaps: [[f32; 2]; 3],
    middle_gap_coefficient: f32,
    speed_end: [f32; 3],
    overtake_end: [f32; 2],
    wisdom: [[f32; 2]; 3],
    coefficients: [[f32; 2]; 5],
}

impl Parameters {
    pub fn start_section(&self) -> f32 { self.start_section }
    pub fn end_section(&self) -> f32 { self.end_section }
    pub fn from_value(value: &Value) -> Result<Self, String> {
        let n = |suffix: &str| -> Result<f32, String> {
            let key = format!("PositionKeep{suffix}");
            let number = value.get_f64(&key)? as f32;
            if number.is_finite() {
                Ok(number)
            } else {
                Err(format!("Invalid pace parameter {key}"))
            }
        };
        let mut gaps = [[0.; 2]; 3];
        for (i, name) in ["Senko", "Sashi", "Oikomi"].iter().enumerate() {
            gaps[i] = [
                n(&format!("PaseUpDownDistanceDiffMin{name}"))?,
                n(&format!("PaseUpDownDistanceDiffMax{name}"))?,
            ];
        }
        let extra = value.get_array("PositionKeepContinueSectionExArray")?;
        if extra.len() != 1 {
            return Err("Expected one Runaway pace duration".into());
        }
        let extra = extra[0].as_f64().ok_or("Invalid Runaway pace duration")? as f32;
        if !extra.is_finite() || extra <= 0. {
            return Err("Invalid Runaway pace duration".into());
        }
        let result = Self {
            pacemaker_forward_range: value.get_f64("PaseMakerChangeForwardRunningStyleRange")? as f32,
            pacemaker_not_forward_count: value.get_f64("PaseMakerChangeTopHorseNotMostForwardStyleCount")? as usize,
            start_section: n("StartSection")?,
            end_section: n("EndSection")?,
            cooldown: n("CoolDownSec")?,
            interval: n("CheckIntervalSec")?,
            continue_sections: [n("ContinueSection")?, extra],
            base_distance: n("PaseBaseDistance")?,
            distance_coefficient: n("PaseBaseDistanceCoef")?,
            gaps,
            middle_gap_coefficient: n("PaseUpDownDistanceDiffMaxCoef")?,
            speed_end: [
                n("SpeedUpEndDistanceDiff")?,
                n("SpeedUpEndDistanceDiffOne")?,
                n("SpeedUpEndDistanceDiffOonige")?,
            ],
            overtake_end: [
                n("OvertakeEndDistanceDiff")?,
                n("OvertakeEndDistanceDiffOonige")?,
            ],
            wisdom: [
                [n("SpeedUpStartPerVal1")?, n("SpeedUpStartPerVal1Oonige")?],
                [n("OvertakeStartPerVal1")?, n("OvertakeStartPerVal1Oonige")?],
                [n("PaseUpStartPerVal1")?; 2],
            ],
            coefficients: [
                [
                    n("SpeedUpBaseTargetSpeedMultiply")?,
                    n("SpeedUpBaseTargetSpeedMultiplyOonige")?,
                ],
                [
                    n("OvertakeBaseTargetSpeedMultiply")?,
                    n("OvertakeBaseTargetSpeedMultiplyOonige")?,
                ],
                [n("PaseUpBaseTargetSpeedMultiply")?; 2],
                [
                    n("PaseDownBaseTargetSpeedMultiply")?,
                    n("PaseDownBaseTargetSpeedMultiplyPhaseMiddle")?,
                ],
                [n("PaseUpExBaseTargetSpeedMultiply")?; 2],
            ],
        };
        if result.interval < 0. || result.cooldown < 0. || result.continue_sections[0] <= 0. {
            return Err("Invalid pace control clock/duration".into());
        }
        Ok(result)
    }

    pub fn thresholds(&self, style: usize, distance: f32) -> (f32, f32) {
        if !(2..=4).contains(&style) {
            return (0., 0.);
        }
        // Store the scale after the wider multiply-and-add. Rounding its
        // product first makes the 2500 m Senkou maximum one ulp below 11 m
        // and consumes an extra lottery draw at an exactly 11 m gap.
        let factor = ((1. + (distance - self.base_distance) as f64
            * self.distance_coefficient as f64) as f32).max(1.);
        let [low, high] = self.gaps[style - 2];
        (if style == 2 { low } else { low * factor }, high * factor)
    }
}

/// Values sampled immediately before this runner's pace update, with ranks
/// from the preceding manager rank pass and live positions for distance gaps.
#[derive(Clone, Copy, Debug)]
pub struct Context {
    pub distance: f32,
    pub position: f32,
    pub wisdom: f32,
    pub strategy: usize,
    pub rushing_mode: Option<i32>,
    pub phase: i32,
    pub rank: usize,
    pub pacemaker_rank: usize,
    pub pacemaker_style: usize,
    pub pacemaker_gap: f32,
    pub pacemaker_is_self: bool,
    pub later_style_ahead: bool,
    pub ordinary_nige_count: usize,
    pub behind_gap: Option<f32>,
    pub has_speed_skill: bool,
}

#[derive(Clone, Copy, Debug)]
pub struct State {
    pub rushing: bool,
    pub style: usize,
    pub mode: Option<Mode>,
    pub cooldown: f32,
    pub interval: f32,
    pub coefficient: f32,
    pub effect_start: f32,
    pub effect_end: f32,
    pub exit_gap: f32,
}

impl Default for State {
    fn default() -> Self {
        Self {
            rushing: false,
            style: 0,
            mode: None,
            cooldown: 0.,
            interval: 0.,
            coefficient: 1.,
            effect_start: 0.,
            effect_end: 0.,
            exit_gap: 0.,
        }
    }
}

fn base_style(style: usize) -> usize {
    if style == 5 {
        1
    } else {
        style
    }
}

impl State {
    fn clear(&mut self) {
        self.mode = None;
        self.coefficient = 1.;
        self.cooldown = 1.;
    }
    fn choose(&self, c: Context, low: f32, high: f32) -> Option<Mode> {
        if self.style == 1 {
            return Some(if c.rushing_mode.is_some() {
                Mode::SpeedUp
            } else if c.later_style_ahead {
                Mode::Extra
            } else if c.rank == 1 {
                Mode::SpeedUp
            } else {
                Mode::Overtake
            });
        }
        if c.pacemaker_rank < c.rank && base_style(c.pacemaker_style) > base_style(c.strategy) {
            return Some(Mode::Extra);
        }
        if c.pacemaker_gap < low {
            return if c.pacemaker_is_self {
                None
            } else {
                Some(Mode::PaceDown)
            };
        }
        if c.pacemaker_gap > high {
            Some(Mode::PaceUp)
        } else {
            None
        }
    }

    /// Advance the independent pace clocks first. Only a mode exit check
    /// or a fresh decision needs the live field and the shared RNG.
    pub(crate) fn begin_tick(&mut self, position: f32, distance: f32, strategy: usize,
        rushing_mode: Option<i32>, dt: f32, p: &Parameters) -> bool {
        if rushing_mode.is_some() != self.rushing {
            self.rushing = rushing_mode.is_some();
            self.clear();
            self.cooldown = 0.;
            self.interval = 0.;
        }
        self.style = match rushing_mode {
            Some(1) => 3,
            Some(2) => 2,
            Some(_) => 1,
            None => base_style(strategy),
        };
        if self.mode.is_some() { return true; }
        let section = (distance / 24.).floor();
        if !(section * (p.start_section - 1.) <= position && position < section * p.end_section) {
            return false;
        }
        // The interval starts ticking on the same tick that cooldown crosses
        // zero. Keep negative crossing residue for both clocks.
        for timer in [&mut self.cooldown, &mut self.interval] {
            if *timer > 0. {
                *timer -= dt;
                if *timer > 0. { return false; }
            }
        }
        self.interval = p.interval;
        true
    }

    #[cfg(test)]
    fn update(&mut self, c: Context, dt: f32, p: &Parameters, rng: &mut impl RandomSource) {
        if self.begin_tick(c.position, c.distance, c.strategy, c.rushing_mode, dt, p) {
            self.decide(c, p, rng);
        }
    }

    pub(crate) fn decide(&mut self, c: Context, p: &Parameters, rng: &mut impl RandomSource) {
        let (low, mut high) = p.thresholds(self.style, c.distance);
        let runaway = usize::from(c.strategy == 5);
        let speed_end = if runaway == 1 {
            p.speed_end[2]
        } else if c.pacemaker_is_self && base_style(c.strategy) != 1 {
            p.speed_end[0]
        } else {
            p.speed_end[usize::from(c.ordinary_nige_count == 1)]
        };
        // v6 (prospectively confirmed): while rushing, having nobody behind does not
        // satisfy the speed-up distance-behind condition (start or end).
        let speed_gap_met = c.behind_gap.map_or(c.rushing_mode.is_none(), |gap| gap >= speed_end);
        if let Some(mode) = self.mode {
            let end = c.position >= self.effect_end
                || match mode {
                    Mode::Extra => !c.later_style_ahead,
                    Mode::SpeedUp => c.behind_gap.is_some() && speed_gap_met,
                    Mode::Overtake => {
                        c.rank == 1
                            && c.behind_gap
                                .map_or(true, |gap| gap >= p.overtake_end[runaway])
                    }
                    Mode::PaceUp => c.pacemaker_gap <= self.exit_gap,
                    Mode::PaceDown => {
                        c.pacemaker_is_self || c.has_speed_skill || c.pacemaker_gap >= self.exit_gap
                    }
                };
            if end {
                self.clear();
                self.cooldown = p.cooldown;
            }
            return;
        }
        let section = (c.distance / 24.).floor();
        let mode = match self.choose(c, low, high) {
            Some(m) => m,
            None => return,
        };
        if (mode == Mode::PaceDown && c.has_speed_skill) || (mode == Mode::SpeedUp && speed_gap_met)
        {
            return;
        }
        let index = match mode {
            Mode::SpeedUp => 0,
            Mode::Overtake => 1,
            Mode::PaceUp => 2,
            Mode::PaceDown => 3,
            Mode::Extra => 4,
        };
        if index < 3 && c.rushing_mode.is_none() {
            let roll = rng.real(0., 100.);
            let logarithm = wisdom_logarithm(c.wisdom);
            if roll >= logarithm * p.wisdom[index][runaway] {
                return;
            }
        }
        self.mode = Some(mode);
        self.effect_start = c.position;
        self.effect_end = c.position + section * p.continue_sections[runaway];
        if mode == Mode::PaceUp || mode == Mode::PaceDown {
            if mode == Mode::PaceDown && c.phase == 1 {
                high = low + (high - low) * p.middle_gap_coefficient.clamp(0., 1.);
            }
            // Keep distance sampling separate from percentage lotteries.
            self.exit_gap = rng.real_distance(low, high);
        }
        let alternate = if mode == Mode::PaceDown {
            usize::from(c.phase == 1)
        } else {
            runaway
        };
        self.coefficient = p.coefficients[index][alternate];
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::retail_random::RetailRandom;

    #[cfg(feature = "experimental-pacing-log")]
    #[test]
    fn captured_wisdom_thresholds_match_third_party_replays() {
        // Seven skill-free captures, with both lottery coefficients observed.
        // The final three effective values follow the existing >1200 stat rule.
        let captures: [(f32, f32, f32); 7] = [
            (600., 26.672269821166992, 35.563026428222656),
            (1148., 30.89912986755371, 41.1988410949707),
            (1149., 30.90479850769043, 41.206398010253906),
            (1150., 30.91046714782715, 41.21395492553711),
            (1270., 31.55705451965332, 42.076072692871094),
            (1270.5, 31.559621810913086, 42.079498291015625),
            (1271., 31.562183380126953, 42.082908630371094),
        ];
        for (wisdom, fifteen, twenty) in captures {
            assert_eq!((wisdom_logarithm(wisdom) * 15.).to_bits(), fifteen.to_bits());
            assert_eq!((wisdom_logarithm(wisdom) * 20.).to_bits(), twenty.to_bits());
        }
    }

    #[cfg(not(feature = "experimental-pacing-log"))]
    #[test]
    fn default_wisdom_thresholds_preserve_rounding() {
        assert_eq!((wisdom_logarithm(1149.) * 15.).to_bits(), 30.904802322387695_f32.to_bits());
        assert_eq!((wisdom_logarithm(1270.5) * 15.).to_bits(), 31.55961799621582_f32.to_bits());
    }

    #[test]
    fn wisdom_logarithm_covers_the_bounded_stat_domain() {
        let mut previous = f32::NEG_INFINITY;
        for half_points in 2..=4000 {
            let value = wisdom_logarithm(half_points as f32 * 0.5);
            assert!(value.is_finite() && value >= previous);
            previous = value;
        }
        assert_eq!(wisdom_logarithm(f32::NEG_INFINITY), wisdom_logarithm(1.));
        assert_eq!(wisdom_logarithm(f32::INFINITY), wisdom_logarithm(2000.));
        assert!(wisdom_logarithm(f32::NAN).is_nan());
    }

    #[test]
    fn pace_clocks_cross_in_sequence_and_rushing_preempts_a_wait() {
        let fixture = crate::json::parse(include_str!("../tests/fixtures/retail_pacing_port.json")).unwrap();
        let p = Parameters::from_value(fixture.get("parameters").unwrap()).unwrap();
        let mut state = State { cooldown: 0.5, interval: 0.375, ..Default::default() };
        assert!(!state.begin_tick(725., 2500., 2, None, 0.25, &p));
        assert_eq!((state.cooldown, state.interval), (0.25, 0.375));
        assert!(!state.begin_tick(725., 2500., 2, None, 0.25, &p));
        assert_eq!((state.cooldown, state.interval), (0., 0.125));
        assert!(state.begin_tick(725., 2500., 2, None, 0.25, &p));
        assert_eq!(state.interval, p.interval);
        state.cooldown = 3.;
        assert!(state.begin_tick(725., 2500., 2, Some(1), 0.25, &p));
        assert_eq!((state.cooldown, state.style), (0., 3));
        state.mode = Some(Mode::SpeedUp);
        assert!(state.begin_tick(2400., 2500., 2, Some(1), 0.25, &p));
        assert!(!state.begin_tick(2400., 2500., 2, None, 0.25, &p));
        assert_eq!(state.mode, None);
    }

    #[test]
    fn exact_pace_up_gap_does_not_consume_a_lottery_draw() {
        let fixture = crate::json::parse(include_str!("../tests/fixtures/retail_pacing_port.json"))
            .unwrap();
        let p = Parameters::from_value(fixture.get("parameters").unwrap()).unwrap();
        assert_eq!(p.thresholds(2, 2500.), (3., 11.));
        let context = Context {
            distance: 2500., position: 725., wisdom: 680., strategy: 2,
            rushing_mode: None, phase: 1, rank: 9,
            pacemaker_rank: 1, pacemaker_style: 2, pacemaker_gap: 11.,
            pacemaker_is_self: false, later_style_ahead: false,
            ordinary_nige_count: 0, behind_gap: Some(0.5), has_speed_skill: false,
        };
        let mut rng = RetailRandom::new(0);
        let mut state = State::default();
        state.update(context, 0.0666, &p, &mut rng);
        assert_eq!(state.mode, None);
        assert_eq!(rng.draw_count, 0);

        // Crossing the boundary by one representable float does attempt
        // the wisdom lottery, even though this particular roll fails.
        let mut state = State::default();
        state.update(Context {
            pacemaker_gap: f32::from_bits(11_f32.to_bits() + 1), ..context
        }, 0.0666, &p, &mut rng);
        assert_eq!(state.mode, None);
        assert_eq!(rng.draw_count, 1);
    }

    #[test]
    fn sequential_field_contexts_match_python_timers_draws_and_modes() {
        let fixture = crate::json::parse(include_str!("../tests/fixtures/retail_pacing_port.json"))
        .unwrap();
        let p = Parameters::from_value(fixture.get("parameters").unwrap()).unwrap();
        let dt = fixture.get_f64("dt").unwrap() as f32;
        for trace in fixture.get_array("traces").unwrap() {
            let mut rng = RetailRandom::new(trace.get_i64("seed").unwrap() as i32);
            let mut state = State::default();
            for (tick, row) in trace.get_array("rows").unwrap().iter().enumerate() {
                let v = row.get("context").unwrap();
                let n = |key| v.get_f64(key).unwrap() as f32;
                let b = |key| v.get_bool(key).unwrap();
                if tick % 17 == 0 {
                    rng.real(-1., 1.);
                }
                let c = Context {
                    distance: n("distance"),
                    position: n("position"),
                    wisdom: n("wisdom"),
                    strategy: n("strategy") as usize,
                    rushing_mode: b("rushing").then_some(n("rushing_mode") as i32),
                    phase: n("phase") as i32,
                    rank: n("rank") as usize,
                    pacemaker_rank: n("pacemaker_rank") as usize,
                    pacemaker_style: n("pacemaker_style") as usize,
                    pacemaker_gap: n("pacemaker_gap"),
                    pacemaker_is_self: b("pacemaker_is_self"),
                    later_style_ahead: b("later_style_ahead"),
                    ordinary_nige_count: n("ordinary_nige_count") as usize,
                    behind_gap: v.get("behind_gap").unwrap().as_f64().map(|x| x as f32),
                    has_speed_skill: b("has_speed_skill"),
                };
                state.update(c, dt, &p, &mut rng);
                let floats = [
                    state.cooldown,
                    state.interval,
                    state.coefficient,
                    state.effect_start,
                    state.effect_end,
                    state.exit_gap,
                ];
                for (i, (a, e)) in floats
                    .iter()
                    .zip(row.get_array("bits").unwrap())
                    .enumerate()
                {
                    assert_eq!(
                        a.to_bits(),
                        e.as_i64().unwrap() as u32,
                        "seed {} tick {tick} field {i}",
                        trace.get_i64("seed").unwrap()
                    );
                }
                let mode = match state.mode {
                    None => "",
                    Some(Mode::SpeedUp) => "speed_up",
                    Some(Mode::Overtake) => "overtake",
                    Some(Mode::PaceUp) => "pace_up",
                    Some(Mode::PaceDown) => "pace_down",
                    Some(Mode::Extra) => "pace_up_ex",
                };
                assert_eq!(mode, row.get_str("mode").unwrap(), "tick {tick}");
                assert_eq!(state.rushing, row.get_bool("rushing").unwrap());
                assert_eq!(state.style, row.get_i64("style").unwrap() as usize);
                assert_eq!(
                    rng.draw_count,
                    row.get_i64("draws").unwrap() as usize,
                    "tick {tick}"
                );
            }
        }
    }
    #[test]
    fn active_pace_thresholds_keep_inclusive_exit_comparisons() {
        let fixture = crate::json::parse(include_str!("../tests/fixtures/retail_pacing_port.json")).unwrap();
        let p = Parameters::from_value(fixture.get("parameters").unwrap()).unwrap();
        let context = Context {
            distance: 2500., position: 725., wisdom: 680., strategy: 2,
            rushing_mode: None, phase: 1, rank: 9,
            pacemaker_rank: 1, pacemaker_style: 2, pacemaker_gap: 11.,
            pacemaker_is_self: false, later_style_ahead: false,
            ordinary_nige_count: 0, behind_gap: Some(0.5), has_speed_skill: false,
        };
        for mode in [Mode::PaceUp, Mode::PaceDown] {
            for offset in [-1_i32, 0, 1] {
                let gap = f32::from_bits((11_f32.to_bits() as i32 + offset) as u32);
                let mut state = State { mode: Some(mode), coefficient: 1.04,
                    effect_start: 700., effect_end: 800., exit_gap: 11., ..Default::default() };
                let mut rng = RetailRandom::new(0);
                state.update(Context { pacemaker_gap: gap, ..context }, 0.0666, &p, &mut rng);
                let remains = if mode == Mode::PaceUp { offset > 0 } else { offset < 0 };
                assert_eq!(state.mode == Some(mode), remains);
                assert_eq!(rng.draw_count, 0);
            }
            let mut state = State { mode: Some(mode), coefficient: 1.04,
                effect_start: 700., effect_end: context.position, exit_gap: 11., ..Default::default() };
            let mut rng = RetailRandom::new(0);
            state.update(context, 0.0666, &p, &mut rng);
            assert_eq!(state.mode, None);
            assert_eq!(rng.draw_count, 0);
        }
    }

    #[test]
    fn pace_distance_sampling_does_not_replace_percentage_lotteries() {
        struct Draws { percentages: usize, distances: usize }
        impl RandomSource for Draws {
            fn integer(&mut self, _: i32, _: i32) -> i32 { panic!("unexpected integer draw") }
            fn real(&mut self, lower: f32, upper: f32) -> f32 {
                assert_eq!((lower, upper), (0., 100.)); self.percentages += 1; 0.
            }
            fn real_distance(&mut self, lower: f32, upper: f32) -> f32 {
                assert!(lower >= 3. && upper <= 11.); self.distances += 1; lower
            }
        }
        let fixture = crate::json::parse(include_str!("../tests/fixtures/retail_pacing_port.json")).unwrap();
        let p = Parameters::from_value(fixture.get("parameters").unwrap()).unwrap();
        for (gap, mode, percentage_draws) in [(12., Mode::PaceUp, 1), (1., Mode::PaceDown, 0)] {
            let context = Context {
                distance: 2500., position: 725., wisdom: 680., strategy: 2,
                rushing_mode: None, phase: 1, rank: 9,
                pacemaker_rank: 1, pacemaker_style: 2, pacemaker_gap: gap,
                pacemaker_is_self: false, later_style_ahead: false,
                ordinary_nige_count: 0, behind_gap: Some(0.5), has_speed_skill: false,
            };
            let mut rng = Draws { percentages: 0, distances: 0 };
            let mut state = State::default(); state.update(context, 0.0666, &p, &mut rng);
            assert_eq!(state.mode, Some(mode)); assert_eq!(state.exit_gap, 3.);
            assert_eq!((rng.percentages, rng.distances), (percentage_draws, 1));
        }
    }

}
