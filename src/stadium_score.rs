/// Among equal base styles, the lowest cached order wins. A tie keeps
/// the first runner in the roster. Rushing never changes the base style.
pub fn is_style_leader(styles: &[i32], owner: usize, rank: impl Fn(usize) -> usize) -> bool {
    let key = (rank(owner), owner);
    !styles.iter().enumerate().any(|(i, &style)| {
        style == styles[owner] && (rank(i), i) < key
    })
}

pub struct PositioningScore {
    previous_phase: i32,
    pub phases: Vec<i32>,
}

impl PositioningScore {
    pub fn new() -> Self { Self { previous_phase: 0, phases: Vec::new() } }

    pub fn phase_changed(&self, phase: i32) -> bool { self.previous_phase != phase }

    // UpdateScorePositionKeep (0x35ac7a0), before the field rank refresh.
    pub fn update(&mut self, phase: i32, is_style_leader: Option<bool>) {
        if phase == self.previous_phase || is_style_leader.is_none() { return; }
        if is_style_leader == Some(true) { self.phases.push(phase); }
        self.previous_phase = phase;
    }
}

// Read-only HorseScoreCalculator.UpdateScoreTemptation (Global RVA 0x35ac6b0).
// Observe after the runner's update, before replay frames are thinned.
pub struct RushingScore {
    remaining: f32,
    pub count: u32,
}

impl RushingScore {
    pub fn new() -> Self { Self { remaining: 1.0, count: 0 } }

    pub fn update(&mut self, rushing: bool, dt: f64) {
        if rushing {
            self.remaining -= dt as f32;
            if self.remaining <= 0.0 {
                self.remaining = 1.0;
                self.count += 1;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn leaders_use_exact_styles_and_cached_ranks() {
        use crate::horse_types::Strategy;
        let styles: Vec<_> = [Strategy::Nige, Strategy::Oonige, Strategy::Senkou,
            Strategy::Senkou, Strategy::Nige].iter().map(|s| s.base_running_style()).collect();
        let leaders = |ranks: [usize; 5]| std::array::from_fn(|i| is_style_leader(&styles, i, |j| ranks[j]));
        assert_eq!(leaders([4, 3, 2, 1, 5]), [false, true, false, true, false]);
        assert_eq!(leaders([1, 1, 2, 2, 5]), [true, false, true, false, false]);
    }
    #[test]
    fn phase_leader_matches_reference_across_ties_and_order_changes() {
        let styles = [1, 1, 3, 4, 1, 3, 2, 3, 4];
        for offset in 0..styles.len() {
            let ranks: Vec<_> = (0..styles.len()).map(|i| (i + offset) % 6).collect();
            for i in 0..styles.len() {
                let leader = (0..styles.len()).filter(|&j| styles[j] == styles[i]).min_by_key(|&j| ranks[j]);
                assert_eq!(is_style_leader(&styles, i, |j| ranks[j]), leader == Some(i));
            }
        }
    }

    #[test]
    fn positioning_is_checked_only_at_phase_change() {
        let mut score = PositioningScore::new();
        score.update(0, Some(true));
        score.update(1, Some(false));
        score.update(1, Some(true));
        score.update(2, None);
        assert!(score.phases.is_empty());
        score.update(2, Some(true));
        score.update(2, Some(true));
        assert_eq!(score.phases, vec![2]);
    }
    #[test]
    fn countdown_pauses_and_discards_overshoot() {
        let mut score = RushingScore::new();
        for _ in 0..15 { score.update(true, 0.0666); }
        assert_eq!(score.count, 0);
        score.update(false, 10.0);
        score.update(true, 0.0666);
        assert_eq!(score.count, 1);
        for _ in 0..15 { score.update(true, 0.0666); }
        assert_eq!(score.count, 1);
        score.update(true, 0.0666);
        assert_eq!(score.count, 2);
    }
}
