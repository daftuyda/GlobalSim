//! Experimental whole-field order. Ports the reconstructed Python manager;
//! matching it does not establish official-game parity.
use super::*;
use crate::retail_lane::{self, Row};

/// Front blocking includes finishers; the side-time counters do not. Both
/// queries observe the same post-skill positions before any runner moves.
fn blocking_sample(owner: usize, rows: &[(f32, f32, bool)], p: retail_lane::BlockParameters)
    -> (Option<(usize, f32)>, bool)
{
    let (position, lane, _) = rows[owner];
    let mut front = None;
    let mut nearest = f32::INFINITY;
    let mut side = false;
    for (i, &(other_position, other_lane, finished)) in rows.iter().enumerate() {
        if i == owner { continue; }
        let gap = other_position - position;
        let lane_gap = other_lane - lane;
        if gap > 0. && gap < p.front_distance && gap < nearest
            && lane_gap.abs() <= retail_lane::front_lane_limit(gap, p)
        {
            front = Some((i, gap));
            nearest = gap;
        }
        if !finished && gap.abs() < p.side_distance && lane_gap.abs() < p.side_lane
            && (lane_gap < 0. || lane_gap > 0.)
        { side = true; }
    }
    (front, side)
}

/// `blocking_sample` over rows sorted by position (`order`, with `slot[i]`
/// giving row i's place in it). Float subtraction is monotonic, so each scan
/// stops at the first row whose gap cannot qualify. Front ties keep the
/// lowest index, as in the indexed scan.
fn blocking_sample_sorted(owner: usize, rows: &[(f32, f32, bool)], order: &[usize], slot: &[usize],
    p: retail_lane::BlockParameters) -> (Option<(usize, f32)>, bool)
{
    let (position, lane, _) = rows[owner];
    let mut front: Option<(usize, f32)> = None;
    let mut side = false;
    let reach = p.front_distance.max(p.side_distance);
    let mut visit = |i: usize, gap: f32| {
        let (_, other_lane, finished) = rows[i];
        let lane_gap = other_lane - lane;
        if gap > 0. && gap < p.front_distance
            && front.map_or(true, |(j, nearest)| gap < nearest || (gap == nearest && i < j))
            && lane_gap.abs() <= retail_lane::front_lane_limit(gap, p)
        {
            front = Some((i, gap));
        }
        if !finished && gap.abs() < p.side_distance && lane_gap.abs() < p.side_lane
            && (lane_gap < 0. || lane_gap > 0.)
        { side = true; }
    };
    for &i in &order[slot[owner] + 1..] {
        let gap = rows[i].0 - position;
        if gap >= reach { break; }
        visit(i, gap);
    }
    for &i in order[..slot[owner]].iter().rev() {
        let gap = rows[i].0 - position;
        if gap.abs() >= p.side_distance { break; }
        visit(i, gap);
    }
    (front, side)
}

/// Sort runner indices by position, starting from the previous order.
/// Runners rarely swap between ticks, so insertion sort is near linear.
/// Callers that depend on tie order break ties explicitly by index.
fn resort_by_position(order: &mut Vec<usize>, slot: &mut Vec<usize>, rows: &[(f32, f32, bool)]) {
    if order.len() != rows.len() {
        order.clear();
        order.extend(0..rows.len());
    }
    for k in 1..order.len() {
        let i = order[k];
        let mut m = k;
        while m > 0 && rows[order[m - 1]].0 > rows[i].0 {
            order[m] = order[m - 1];
            m -= 1;
        }
        order[m] = i;
    }
    slot.resize(rows.len(), 0);
    for (k, &i) in order.iter().enumerate() { slot[i] = k; }
}

/// Reverse passing membership for the current ordered movement pass. A row
/// changes only after its owner moves, or after a peer-mutating callback.
#[derive(Default)]
struct PassingSnapshot {
    outgoing: Vec<u128>,
    incoming: Vec<u128>,
    behind: Vec<u128>,
}

impl PassingSnapshot {
    fn rebuild(&mut self, field: &RaceField) {
        self.outgoing.resize(field.n, 0);
        self.outgoing.fill(0);
        self.incoming.resize(field.n, 0);
        self.incoming.fill(0);
        self.behind.resize(field.n, 0);
        let mut behind = 0_u128;
        for &i in field.order.borrow().iter().rev() {
            self.behind[i] = behind;
            behind |= 1_u128 << i;
        }
        for (i, cell) in field.solvers.iter().enumerate() {
            self.update(i, &cell.borrow().retail.as_ref().unwrap().lane.targets);
        }
    }

    fn update(&mut self, owner: usize, targets: &[usize]) {
        let mut mask = 0_u128;
        for &local in targets {
            if local >= self.outgoing.len().saturating_sub(1) { continue; }
            let target = local + usize::from(local >= owner);
            mask |= 1_u128 << target;
        }
        let mut changed = self.outgoing[owner] ^ mask;
        self.outgoing[owner] = mask;
        while changed != 0 {
            let target = changed.trailing_zeros() as usize;
            self.incoming[target] ^= 1_u128 << owner;
            changed &= changed - 1;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::PassingSnapshot;

    #[test]
    fn front_and_side_samples_preserve_ties_boundaries_and_finishers() {
        use super::*;
        let block = retail_lane::BlockParameters {
            front_distance: 2., front_lane: 0.05, side_distance: 1., side_lane: 0.0625,
        };
        let rows = [
            (100., 0.5, false), (101., 0.5, false), (101., 0.5, false),
            (100.25, 0.53125, true), (100., 0.4375, false),
        ];
        let mut order = vec![4, 3, 2, 1, 0];
        let mut slot = vec![];
        for finished in [false, true] {
            let mut rows = rows;
            rows[3].2 = finished;
            resort_by_position(&mut order, &mut slot, &rows);
            for i in 0..rows.len() {
                assert_eq!(blocking_sample_sorted(i, &rows, &order, &slot, block),
                    blocking_sample(i, &rows, block));
            }
            assert_eq!(blocking_sample(0, &rows, block), (Some((3, 0.25)), !finished));
            rows[3].0 = 102.;
            assert_eq!(blocking_sample(0, &rows, block), (Some((1, 1.)), false));
        }
    }

    #[test]
    fn passing_membership_keeps_owner_exclusion_and_replacements() {
        for n in [1, 2, 9, 18, 64, 65, 128] {
            let mut snapshot = PassingSnapshot {
                outgoing: vec![0; n], incoming: vec![0; n], behind: vec![0; n],
            };
            let mut lists = vec![Vec::new(); n];
            for step in 0..n * 5 {
                let owner = step % n;
                lists[owner] = match step % 5 {
                    0 => (0..n.saturating_sub(1)).collect(),
                    1 => vec![0, 0, n, usize::MAX],
                    2 => vec![],
                    _ => vec![n.saturating_sub(2)],
                };
                snapshot.update(owner, &lists[owner]);
                for target in 0..n {
                    let expected = lists.iter().enumerate().fold(0_u128, |mask, (i, list)| {
                        if i != target && list.contains(&(target - usize::from(target > i))) {
                            mask | (1_u128 << i)
                        } else { mask }
                    });
                    assert_eq!(snapshot.incoming[target], expected, "n={n} step={step} target={target}");
                }
            }
        }
    }
}

#[derive(Default)]
pub(super) struct TickBuffers {
    before: Vec<(f32, f32, bool)>,
    roster: Vec<retail_lane::Horse>,
    initial: Vec<retail_lane::Horse>,
    observed: Vec<retail_lane::Horse>,
    advanced: Vec<(usize, f64)>,
    overlaps: Vec<Row>,
    flags: Vec<bool>,
    blocking: Vec<retail_lane::BlockingSample>,
    overlap_order: Vec<usize>,
    by_position: Vec<usize>,
    slot: Vec<usize>,
    before_order: Vec<usize>,
    before_slot: Vec<usize>,
    passing: PassingSnapshot,
}

impl RaceField {
    pub(super) fn step_all_retail(&self, dt: f32, indices: &[usize]) {
        let mut buffers = self.retail_tick.borrow_mut();
        let TickBuffers { before: rows, roster, initial, observed, advanced, overlaps, flags, overlap_order, by_position, slot,
            before_order, before_slot, blocking, passing } = &mut *buffers;
        rows.clear();
        roster.clear();
        for cell in &self.solvers {
            let s = cell.borrow();
            rows.push((
                s.pos as f32,
                s.lane as f32,
                !s.course.corners.is_empty() && s.course.straights.last()
                    .is_some_and(|r| r.start <= s.pos && s.pos < r.end),
            ));
            // Every lane cache sees the same pre-movement field. Capture each
            // runner once, retaining the original owner-excluded roster order.
            roster.push(retail_lane::Horse {
                point: Row { position: s.pos as f32, lane: s.lane as f32 },
                speed: s.retail.as_ref().map_or(s.current_speed as f32, |r| r.observed_speed),
                target: s.target_speed as f32,
            });
        }
        // Lane caches scan only nearby runners when positions can be ordered.
        let before_sorted = rows.iter().all(|row| row.0.is_finite());
        if before_sorted { resort_by_position(before_order, before_slot, rows); }
        let any_straight = rows.iter().any(|row| row.2);
        let block = self.retail_block.unwrap();
        let mut reuse_blocking = before_sorted && rows.len() <= 128;
        blocking.resize(rows.len(), (None, false));
        for &i in indices {
            let mut s = self.solvers[i].borrow_mut();
            s.collect_retail_duel_proximity(&rows, any_straight, dt);
            let position = s.pos as f32;
            let r = s.retail.as_mut().unwrap();
            if let Some(geometry) = &r.config.geometry {
                r.lane_max = geometry.lane_max_at(position);
            }
            let observation = retail_lane::LaneObservation {
                point: roster[i].point, max_lane: r.lane_max,
                force_in_allowed: r.config.empty_in_move && s.phase < 1,
                vision: s.visible_distance() as f32,
            };
            let r = s.retail.as_mut().unwrap();
            reuse_blocking &= r.config.lane.block == block;
            match r.lane.collect_roster(observation, roster, i, r.config.lane,
                before_sorted.then_some((&before_order[..], &before_slot[..]))) {
                Some(sample) => blocking[i] = sample,
                None => reuse_blocking = false,
            }
        }
        for &i in indices {
            self.solvers[i]
                .borrow_mut()
                .prepare_retail_tick(dt, Some(self), false);
        }
        for priority in (0..=i32::from(self.has_priority_one)).rev() {
            for &i in indices {
                self.solvers[i]
                    .borrow_mut()
                    .process_skill_priority(Some(priority), Some(self));
            }
        }
        self.flush_skill_effects();
        // Skills have now finished their whole-field pass. Keep live rows
        // current in movement order: later runners must see earlier moves.
        rows.clear();
        // Preserve the pre-skill observations. The live roster below also
        // includes immediate stat changes and moves as each runner steps.
        initial.clone_from(roster);
        observed.clear();
        observed.extend_from_slice(&initial[1..]);
        for (row, cell) in roster.iter_mut().zip(&self.solvers) {
            let s = cell.borrow();
            let live = s.retail_live_horse();
            let finished = s.pos >= s.course.distance;
            // The lane query included finishers on both sides. Blocking
            // timers exclude finishers on the side and observe post-skill
            // coordinates, so any change invalidates the entire sample.
            reuse_blocking &= !finished && row.point.position == live.point.position
                && row.point.lane == live.point.lane;
            *row = live;
            rows.push((live.point.position, live.point.lane, finished));
        }
        // Positions are finite during a race; otherwise keep the indexed scan.
        let sorted = !reuse_blocking && rows.iter().all(|row| row.0.is_finite());
        if sorted { resort_by_position(by_position, slot, rows); }
        for &i in indices {
            let (front, side) = if reuse_blocking {
                blocking[i]
            } else if sorted {
                blocking_sample_sorted(i, rows, by_position, slot, block)
            } else {
                blocking_sample(i, rows, block)
            };
            #[cfg(test)] assert_eq!((front, side), blocking_sample(i, rows, block));
            let mut s = self.solvers[i].borrow_mut();
            #[cfg(test)] {
                assert_eq!(front, self.front_blocker(i, s.pos, s.lane).map(|(j, gap)| (j, gap as f32)));
                let (inner, outer) = self.side_room(i, s.pos, s.lane);
                assert_eq!(side, inner || outer);
            }
            s.retail.as_mut().unwrap().front_blocker = front;
            s.update_retail_blocking(dt as f64, side);
        }
        let indexed_passing = self.n <= 128;
        if indexed_passing { passing.rebuild(self); }
        advanced.clear();
        advanced.reserve(indices.len());
        // Omit the owner from both snapshots. Advancing from i to i + 1
        // replaces only slot i, using i's original and current states. A
        // callback or nonconsecutive visit invalidates that shortcut.
        let peers = &mut roster[1..];
        let mut next_owner = Some(0);
        for &i in indices {
            if next_owner != Some(i) {
                observed.clear();
                observed.extend_from_slice(&initial[..i]);
                observed.extend_from_slice(&initial[i + 1..]);
                let others = self.solvers[..i].iter().chain(&self.solvers[i + 1..]);
                for (row, cell) in peers.iter_mut().zip(others) {
                    *row = cell.borrow().retail_live_horse();
                }
            }
            let (elapsed, dirty) = {
                let mut s = self.solvers[i].borrow_mut();
                let view = retail_lane::Peers { live: peers, observed: Some(observed) };
                let elapsed = s.step_forward_retail_with_roster(dt, Some(self), Some(view),
                    before_sorted.then_some((&before_order[..], &before_slot[..])));
                if let Some(slot) = peers.get_mut(i) {
                    *slot = s.retail_live_horse();
                    observed[i] = initial[i];
                }
                if indexed_passing { passing.update(i, &s.retail.as_ref().unwrap().lane.targets); }
                (elapsed, s.retail.as_ref().unwrap().live_roster_dirty)
            };
            next_owner = (!dirty).then_some(i + 1);
            if dirty && indexed_passing { passing.rebuild(self); }
            advanced.push((i, elapsed));
            let overtake_times = if indexed_passing {
                let s = self.solvers[i].borrow();
                let targeted = passing.incoming[i] & passing.behind[i] != 0;
                let has_targets = !s.retail.as_ref().unwrap().lane.targets.is_empty();
                let advance = |value: f64, enabled: bool| if enabled { (value as f32 + dt) as f64 } else { 0. };
                let result = (advance(s.overtake_target_time, targeted),
                    advance(s.overtake_target_no_order_up_time, has_targets),
                    advance(s.overtake_target_no_order_down_time, has_targets));
                #[cfg(test)] assert_eq!(result, self.retail_overtake_times_for(i, dt));
                result
            } else { self.retail_overtake_times_for(i, dt) };
            let mut s = self.solvers[i].borrow_mut();
            (
                s.overtake_target_time,
                s.overtake_target_no_order_up_time,
                s.overtake_target_no_order_down_time,
            ) = overtake_times;
        }
        let rows = overlaps;
        rows.clear();
        rows.extend(self
            .solvers
            .iter()
            .map(|s| {
                let s = s.borrow();
                Row {
                    position: s.pos as f32,
                    lane: s.lane as f32,
                }
            })
            );
        flags.clear();
        flags.extend(self
            .solvers
            .iter()
            .map(|s| s.borrow().retail.as_ref().unwrap().lane.force_check)
            );
        retail_lane::resolve_overlaps_with_order(rows, flags, overlap_order);
        for (i, row) in rows.iter().enumerate() {
            let mut s = self.solvers[i].borrow_mut();
            s.lane = row.lane as f64;
            s.retail.as_mut().unwrap().lane.force_check = flags[i];
        }
        // Isolated hypothesis: commit new duel participants before evaluating
        // exits, so a same-tick join can sustain its existing partners.
        for &(i, elapsed) in advanced.iter() {
            if elapsed > 0. {
                self.solvers[i].borrow_mut().prepare_retail_duel_start(elapsed, self);
            }
        }
        for &(i, elapsed) in advanced.iter() {
            if elapsed > 0. { self.solvers[i].borrow_mut().latch_active_spot_cutoff(); }
        }
        for &(i, elapsed) in advanced.iter() {
            if elapsed > 0. {
                self.solvers[i]
                    .borrow_mut()
                    .step_field_conditions(elapsed, Some(self));
            }
        }
        self.update();
        self.flush_skill_effects();
        self.cache_skill_activations();
    }
}
