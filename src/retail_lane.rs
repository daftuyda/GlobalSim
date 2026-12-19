//! Experimental float32 passing search and cached side permissions.
//! These are native ports of the reconstructed Python behavior, not proof
//! that the complete client movement state machine has been recovered.
use crate::retail_random::RandomSource;
use crate::retail_sort::comparison_sort;

#[derive(Clone, Copy, Debug, Default)]
pub struct Row {
    pub position: f32,
    pub lane: f32,
}

#[derive(Clone, Copy, Debug)]
pub struct Horse {
    pub point: Row,
    pub speed: f32,
    /// Live target speed including active current-speed receivers.
    pub target: f32,
}

#[derive(Clone, Copy, Debug)]
pub struct TargetParameters {
    pub block: BlockParameters,
    pub force_in_threshold: f32,
    pub cooldown: f32,
    pub outward_normalize: f32,
    pub outward_coefficient: f32,
    pub outward_random: f32,
}

impl TargetParameters {
    pub fn from_value(value: &crate::json::Value) -> Result<Self, String> {
        let block = value
            .get("Block")
            .ok_or("Missing retail lane block parameters")?;
        let n = |value: &crate::json::Value, key: &str| -> Result<f32, String> {
            let result = value.get_f64(key)? as f32;
            if result.is_finite() {
                Ok(result)
            } else {
                Err(format!("Invalid lane parameter {key}"))
            }
        };
        let result = Self {
            block: BlockParameters {
                front_distance: n(block, "FrontBlockDistanceGap")?,
                front_lane: n(block, "FrontBlockLaneGap")?,
                side_distance: n(block, "SideBlockDistanceGap")?,
                side_lane: n(block, "SideBlockLaneGap")?,
            },
            force_in_threshold: n(value, "forceInMoveLaneThreshold")?,
            cooldown: n(value, "overTakeCoolDownTime")?,
            outward_normalize: n(value, "lastMoveOutLaneNormalizeVal")?,
            outward_coefficient: n(value, "lastMoveOutLaneCoef")?,
            outward_random: n(value, "lastMoveOutLaneAddRandom")?,
        };
        if result.block.front_distance <= 0.
            || result.outward_normalize <= 0.
            || result.outward_random < 0.
            || result.cooldown < 0.
        {
            return Err("Invalid retail lane parameter range".into());
        }
        Ok(result)
    }
}

pub struct TargetContext {
    pub neutral_pace: bool,
    pub lane_preference: u8,
    pub owner: Horse,
    pub phase: i32,
    pub max_lane: f32,
    pub vision: f32,
    pub first_move_point: f32,
    pub final_corner_start: Option<f32>,
    pub empty_in_move: bool,
    pub previous_target: f32,
    pub fixed_goal: f32,
    pub has_hp: bool,
    pub pace_down: bool,
}

/// Only the pre-movement fields used to collect visibility and blockers.
/// Target speed, pace and active lane skills are sampled later during movement.
#[derive(Clone, Copy)]
pub(crate) struct LaneObservation {
    pub point: Row,
    pub max_lane: f32,
    pub vision: f32,
    pub force_in_allowed: bool,
}

/// Field indices, including the owner. Side blockers here include finishers.
pub(crate) type BlockingSample = (Option<(usize, f32)>, bool);

/// Peer rows in roster order, excluding the owner. Isolated steps use the
/// lane state's own pre-movement copy when no field snapshot is provided.
#[derive(Clone, Copy)]
pub(crate) struct Peers<'a> {
    pub live: &'a [Horse],
    pub observed: Option<&'a [Horse]>,
}

/// Roster indices remain stable after peers finish. Collection precedes
/// movement. The target search also needs the live state of each peer.
#[derive(Default)]
pub struct TargetState {
    pub targets: Vec<usize>,
    /// Owned snapshot for isolated steps and the unsorted fallback.
    pub cached: Vec<Horse>,
    pub visible: Vec<usize>,
    pub side: Option<SideRoom>,
    pub cooldown: f32,
    pub force_check: bool,
    pub force_in: bool,
    pub extra_outward: Option<f32>,
    previous_can_in: Option<bool>,
    skip_passing: bool,
    front_cache: Option<(Row, f32, f32, Option<usize>)>,
    /// Owner index when `cached` is exactly the position-sorted roster's rows.
    sorted_owner: Option<usize>,
}

impl TargetState {
    pub fn collect(&mut self, c: &TargetContext, others: &[Horse], p: TargetParameters) {
        self.cached.clear();
        self.cached.extend_from_slice(others);
        self.sorted_owner = None;
        self.collect_cached(LaneObservation {
            point: c.owner.point, max_lane: c.max_lane, vision: c.vision,
            force_in_allowed: c.empty_in_move && c.phase < 1,
        }, p);
    }

    /// `sorted` optionally gives the roster ordered by position, with each
    /// runner's place in that order, for a scan limited to nearby runners.
    pub(crate) fn collect_roster(
        &mut self, c: LaneObservation, roster: &[Horse], owner: usize, p: TargetParameters,
        sorted: Option<(&[usize], &[usize])>,
    ) -> Option<BlockingSample> {
        let sorted = sorted.filter(|_| roster.len() <= 128
            && roster[owner].point.position.to_bits() == c.point.position.to_bits());
        // The sorted scan reads the field directly. Tests keep an independent
        // copy to check both the scan and the snapshot seen during movement.
        if cfg!(test) || sorted.is_none() {
            self.cached.clear();
            self.cached.extend_from_slice(&roster[..owner]);
            self.cached.extend_from_slice(&roster[owner + 1..]);
        }
        self.sorted_owner = None;
        let sample = match sorted {
            Some((order, slot)) => {
                self.sorted_owner = Some(owner);
                Some(self.collect_nearby(c, p, roster, owner, order, slot))
            }
            _ => { self.collect_cached(c, p); None }
        };
        #[cfg(test)] {
            let mut indexed = TargetState { cached: self.cached.clone(), ..Default::default() };
            indexed.collect_cached(c, p);
            assert_eq!(indexed.visible, self.visible);
            assert_eq!(format!("{:?}", indexed.side), format!("{:?}", self.side));
            assert_eq!(format!("{:?}", indexed.front_cache), format!("{:?}", self.front_cache));
            assert_eq!(indexed.force_in, self.force_in);
        }
        sample
    }

    /// `collect_cached` over the position-sorted roster. Float subtraction is
    /// monotonic, so each direction stops at the first runner beyond every
    /// query's reach. Ties and overwrites keep the indexed scan's choices:
    /// the lowest-index nearest front runner and the last inner blocker.
    fn collect_nearby(&mut self, c: LaneObservation, p: TargetParameters, roster: &[Horse],
        owner_index: usize, order: &[usize], slot: &[usize]) -> BlockingSample {
        let owner = c.point;
        let mut side = SideRoom {
            can_in: owner.lane > 0.0001,
            can_out: owner.lane < c.max_lane,
            in_space: owner.lane,
            out_space: c.max_lane - owner.lane,
            inner_blocker: None,
            inner_blocker_index: None,
        };
        let mut front: Option<usize> = None;
        let mut nearest = f32::INFINITY;
        let mut side_blocked = false;
        let mut visible = 0_u128;
        let mut visit = |j: usize, position_gap: f32| {
            let i = j - usize::from(j > owner_index);
            let row = roster[j].point;
            let lane_gap = row.lane - owner.lane;
            if position_gap > 0. && position_gap < p.block.front_distance
                && (position_gap < nearest || (position_gap == nearest && front.is_some_and(|f| i < f)))
                && lane_gap.abs() <= front_lane_limit(position_gap, p.block) {
                front = Some(i);
                nearest = position_gap;
            }
            if !(position_gap.abs() >= p.block.side_distance) {
                if lane_gap < 0. {
                    side.in_space = side.in_space.min(-lane_gap);
                    if -lane_gap < p.block.side_lane {
                        side.can_in = false;
                        side_blocked = true;
                        if side.inner_blocker_index.map_or(true, |k| i > k) {
                            side.inner_blocker = Some(row.lane);
                            side.inner_blocker_index = Some(i);
                        }
                    }
                } else if lane_gap > 0. {
                    side.out_space = side.out_space.min(lane_gap);
                    if lane_gap < p.block.side_lane { side.can_out = false; side_blocked = true; }
                }
            }
        };
        let reach = p.block.front_distance.max(p.block.side_distance);
        let at = slot[owner_index];
        for &j in &order[at + 1..] {
            let row = roster[j].point;
            let gap = row.position - owner.position;
            if gap >= reach { break; }
            visit(j, gap);
        }
        // Beyond blocking distance only the visibility cone matters. The
        // sorted, finite roster already guarantees a nonnegative gap.
        if c.vision > 0. {
            for &j in &order[at + 1..] {
                let row = roster[j].point;
                let gap = row.position - owner.position;
                if gap > c.vision { break; }
                let within = (row.lane - owner.lane).abs() <= vision_width(gap, c.vision);
                visible |= (within as u128) << (j - usize::from(j > owner_index));
            }
        }
        // Earlier rows never lead; only equal positions can still be visible.
        for &j in order[..at].iter().rev() {
            let gap = roster[j].point.position - owner.position;
            if gap < 0. && !(gap > -p.block.side_distance) { break; }
            if gap == 0. && is_visible(gap, roster[j].point.lane - owner.lane, c.vision) {
                visible |= 1 << (j - usize::from(j > owner_index));
            }
            visit(j, gap);
        }
        self.visible.clear();
        while visible != 0 {
            self.visible.push(visible.trailing_zeros() as usize);
            visible &= visible - 1;
        }
        self.side = Some(side);
        self.front_cache = Some((owner, p.block.front_distance, p.block.front_lane, front));
        self.force_in = c.force_in_allowed && owner.lane >= p.force_in_threshold
            && side.inner_blocker_index.is_some();
        (front.map(|i| (i + usize::from(i >= owner_index), nearest)), side_blocked)
    }

    fn collect_cached(&mut self, c: LaneObservation, p: TargetParameters) {
        let owner = c.point;
        let mut side = SideRoom {
            can_in: owner.lane > 0.0001,
            can_out: owner.lane < c.max_lane,
            in_space: owner.lane,
            out_space: c.max_lane - owner.lane,
            inner_blocker: None,
            inner_blocker_index: None,
        };
        let mut front = None;
        let mut nearest = f32::INFINITY;
        let mut inner_nearby = false;
        self.visible.clear();
        for (i, horse) in self.cached.iter().enumerate() {
            let row = horse.point;
            let position_gap = row.position - owner.position;
            let lane_gap = row.lane - owner.lane;
            if is_visible(position_gap, lane_gap, c.vision) { self.visible.push(i); }
            if position_gap > 0. && position_gap < p.block.front_distance
                && position_gap < nearest
                && lane_gap.abs() <= front_lane_limit(position_gap, p.block) {
                front = Some(i);
                nearest = position_gap;
            }
            if !(position_gap.abs() >= p.block.side_distance) {
                if lane_gap < 0. {
                    side.in_space = side.in_space.min(-lane_gap);
                    if -lane_gap < p.block.side_lane {
                        side.can_in = false;
                        side.inner_blocker = Some(row.lane);
                        side.inner_blocker_index = Some(i);
                    }
                } else if lane_gap > 0. {
                    side.out_space = side.out_space.min(lane_gap);
                    if lane_gap < p.block.side_lane { side.can_out = false; }
                }
            }
            let inward_gap = owner.lane - row.lane;
            inner_nearby |= position_gap.abs() < p.block.side_distance
                && inward_gap > 0. && inward_gap < p.block.side_lane;
        }
        self.side = Some(side);
        self.front_cache = Some((owner, p.block.front_distance, p.block.front_lane, front));
        self.force_in = c.force_in_allowed
            && owner.lane >= p.force_in_threshold && inner_nearby;
    }

    #[cfg(test)]
    fn update_targets(&mut self, c: &TargetContext, live: &[Horse], dt: f32, p: TargetParameters) {
        self.update_from_peers(c, Peers { live, observed: None }, dt, p);
    }

    pub(crate) fn update_from_peers(
        &mut self,
        c: &TargetContext,
        peers: Peers<'_>,
        dt: f32,
        p: TargetParameters,
    ) {
        let live = peers.live;
        let cached = peers.observed.unwrap_or(&self.cached);
        assert_eq!(live.len(), cached.len());
        // Reuse the pre-movement query only while its owner and parameters
        // still match. Immediate skill callbacks may have changed the owner.
        let front = match self.front_cache {
            Some((owner, distance, lane, front))
                if owner.position.to_bits() == c.owner.point.position.to_bits()
                    && owner.lane.to_bits() == c.owner.point.lane.to_bits()
                    && distance.to_bits() == p.block.front_distance.to_bits()
                    && lane.to_bits() == p.block.front_lane.to_bits() => front,
            _ => front_index_iter(c.owner.point, cached.iter().map(|r| r.point), p.block),
        };
        self.skip_passing = false;
        let can_in = self.side.is_some_and(|side| side.can_in);
        let inside_opened = self.previous_can_in == Some(false) && can_in;
        self.previous_can_in = Some(can_in);
        let eligible = |i: usize| {
            let row = cached[i];
            crate::overtaking::is_target_with_block_check(
                (row.point.position - c.owner.point.position) as f64,
                (c.owner.speed - row.speed) as f64,
                c.owner.target as f64,
                live[i].target as f64,
                live[i].speed as f64,
                front == Some(i),
                || has_front_blocker(row.point, cached.iter().map(|r| r.point)
                    .chain(std::iter::once(c.owner.point)), p.block),
            )
        };
        // Eligibility reads only the snapshots, never the target list.
        // Retain existing targets first. An ineligible target cannot be
        // re-added by the identical check below.
        if !self.targets.is_empty() {
            self.targets.retain(|&i| i < cached.len() && eligible(i));
        }
        for &i in &self.visible {
            if eligible(i) && !self.targets.contains(&i) { self.targets.push(i); }
        }
        if let Some(i) = front {
            if !self.targets.contains(&i) {
                self.targets.push(i);
            }
        }
        if !self.targets.is_empty() {
            self.cooldown = p.cooldown;
        } else if self.cooldown > 0. {
            self.cooldown -= dt;
            if self.cooldown <= 0. {
                self.force_check = true;
            }
        }
        // A newly opened inward gap can request one normal lane search while
        // retaining the passing cooldown for subsequent updates.
        if cfg!(feature = "experimental-gap-refresh") && inside_opened && self.targets.is_empty()
            && c.previous_target == c.owner.point.lane && c.phase == 0
            && self.side.is_some_and(|side| !side.can_out)
            && !c.pace_down && c.neutral_pace {
            self.skip_passing = true;
            self.force_check = true;
        }
    }

    pub fn target(
        &mut self,
        c: &TargetContext,
        live: &[Horse],
        p: TargetParameters,
        rng: &mut impl RandomSource,
    ) -> f32 {
        self.target_sorted(c, Peers { live, observed: None }, p, rng, None)
    }

    /// `target` given the position-sorted roster passed to `collect_roster`
    /// this tick (order, then each runner's place in it), if any.
    pub(crate) fn target_sorted(
        &mut self,
        c: &TargetContext,
        peers: Peers<'_>,
        p: TargetParameters,
        rng: &mut impl RandomSource,
        sorted: Option<(&[usize], &[usize])>,
    ) -> f32 {
        let side = self
            .side
            .expect("Collect retail lane cache before target search");
        let lane = c.owner.point.lane;
        let delta = c.previous_target - lane;
        if !self.force_check
            && self.targets.is_empty()
            && delta.abs() >= 1. / 36.
            && if delta > 0. {
                side.can_out
            } else {
                side.can_in
            }
        {
            return c.previous_target;
        }
        self.force_check = false;
        if self.extra_outward.is_none()
            && c.final_corner_start
                .map_or(false, |start| c.owner.point.position >= start)
        {
            let normalized = (lane / p.outward_normalize).clamp(0., 1.);
            self.extra_outward = Some(
                (normalized * p.outward_coefficient + rng.real(0., p.outward_random))
                    .clamp(0., c.max_lane),
            );
        }
        let passing = !(cfg!(feature = "experimental-gap-refresh") && self.skip_passing)
            && (!self.targets.is_empty() || self.cooldown > 0.)
            && (c.phase >= 2
                || !(c.first_move_point - 200. <= c.owner.point.position
                    && c.owner.point.position <= c.first_move_point));
        if passing {
            let mut target = PassingSearch {
                lane_preference: c.lane_preference,
                side_lane: p.block.side_lane,
                owner: c.owner.point,
                phase: c.phase,
                max_lane: c.max_lane,
                live: peers.live,
                cached: peers.observed.unwrap_or(&self.cached),
                visible: &self.visible,
                targets: &self.targets,
                side,
            }
            .target_sorted(sorted.zip(self.sorted_owner).map(|((order, slot), owner)| (order, slot, owner)));
            let extra = self.extra_outward.or_else(|| {
                if c.fixed_goal != 0. {
                    Some(c.fixed_goal)
                } else {
                    None
                }
            });
            if let Some(extra) = extra {
                if target >= lane && extra > target && side.reachable(lane, extra) {
                    target = extra;
                }
            }
            return target;
        }
        if c.fixed_goal != 0. {
            return if c.fixed_goal > lane && side.can_out {
                c.fixed_goal.min(lane + 0.05)
            } else if c.fixed_goal < lane && side.can_in {
                c.fixed_goal.max(lane - 0.05)
            } else {
                lane
            };
        }
        if !c.has_hp {
            return lane;
        }
        if c.pace_down {
            return 0.18;
        }
        if let Some(extra) = self.extra_outward {
            return if extra > lane && side.can_out {
                (lane + 0.05).min(extra)
            } else {
                lane
            };
        }
        if c.phase < 2 && side.can_in {
            return lane - 0.05;
        }
        if c.phase == 1 {
            if let Some(inner) = side.inner_blocker {
                if lane - inner < p.block.side_lane - (1. / 72.) {
                    // Normal.Search tests cached gap, then gets the cached
                    // blocker's live lane (3432a16..3432a54).
                    let live_inner = side.inner_blocker_index
                        .and_then(|i| peers.live.get(i)).map_or(inner, |h| h.point.lane);
                    return (lane + 0.05).min(live_inner + p.block.side_lane);
                }
            }
        }
        lane
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct BlockParameters {
    pub front_distance: f32,
    pub front_lane: f32,
    pub side_distance: f32,
    pub side_lane: f32,
}

#[derive(Clone, Copy, Debug)]
pub struct SideRoom {
    pub can_in: bool,
    pub can_out: bool,
    pub in_space: f32,
    pub out_space: f32,
    pub inner_blocker: Option<f32>,
    pub inner_blocker_index: Option<usize>,
}

impl SideRoom {
    pub fn reachable(&self, lane: f32, candidate: f32) -> bool {
        let delta = candidate - lane;
        delta == 0.
            || if delta > 0. {
                self.can_out && delta <= self.out_space
            } else {
                self.can_in && -delta <= self.in_space
            }
    }
}

#[inline]
pub fn is_visible(gap: f32, lane_gap: f32, vision: f32) -> bool {
    if vision <= 0. || !(0. ..=vision).contains(&gap) {
        return false;
    }
    // Store the distance ratio, then keep the width expression wide until
    // its final float32 store. Intermediate float rounding can admit a
    // runner just outside the cone and close an otherwise clear corridor.
    // The width grows with the ratio, which is at most one here. Rows wider
    // than the full-distance width cannot qualify; skip their division.
    let widest = ((1_f64 * 0.6388888955116272_f32 as f64 + 0.1111111119389534_f32 as f64) * 0.5) as f32;
    if lane_gap.abs() > widest { return false; }
    lane_gap.abs() <= vision_width(gap, vision)
}

#[inline]
fn vision_width(gap: f32, vision: f32) -> f32 {
    let ratio = gap / vision;
    ((ratio as f64 * 0.6388888955116272_f32 as f64
        + 0.1111111119389534_f32 as f64) * 0.5) as f32
}

pub fn front_index(owner: Row, rows: &[Row], p: BlockParameters) -> Option<usize> {
    front_index_iter(owner, rows.iter().copied(), p)
}

// Store the narrowing coefficient before interpolating the lane limit.
// This operation order distinguishes captured edges on both sides of the cone.
#[inline]
pub(crate) fn front_lane_limit(gap: f32, p: BlockParameters) -> f32 {
    let narrowing = (gap / p.front_distance) * 0.6_f32;
    ((1.0 - narrowing as f64) * p.front_lane as f64) as f32
}

pub(crate) fn front_index_iter(owner: Row, rows: impl Iterator<Item = Row>, p: BlockParameters) -> Option<usize> {
    let mut found = None;
    let mut nearest = f32::INFINITY;
    for (i, row) in rows.enumerate() {
        let gap = row.position - owner.position;
        if gap > 0.
            && gap < p.front_distance
            && gap < nearest
            && (row.lane - owner.lane).abs()
                <= front_lane_limit(gap, p)
        {
            found = Some(i);
            nearest = gap;
        }
    }
    found
}

// Overtaking only needs to know whether a peer is blocked. Stop at the
// first qualifying blocker; nearest-distance tie order is irrelevant here.
fn has_front_blocker(owner: Row, mut rows: impl Iterator<Item = Row>, p: BlockParameters) -> bool {
    rows.any(|row| {
        let gap = row.position - owner.position;
        gap > 0. && gap < p.front_distance
            && (row.lane - owner.lane).abs()
                <= front_lane_limit(gap, p)
    })
}

pub fn side_room(owner: Row, max_lane: f32, rows: &[Row], p: BlockParameters) -> SideRoom {
    side_room_iter(owner, max_lane, rows.iter().copied(), p)
}

fn side_room_iter(owner: Row, max_lane: f32, rows: impl Iterator<Item = Row>, p: BlockParameters) -> SideRoom {
    let mut result = SideRoom {
        can_in: owner.lane > 0.0001,
        can_out: owner.lane < max_lane,
        in_space: owner.lane,
        out_space: max_lane - owner.lane,
        inner_blocker: None,
        inner_blocker_index: None,
    };
    for (index, row) in rows.enumerate() {
        if (row.position - owner.position).abs() >= p.side_distance {
            continue;
        }
        let gap = row.lane - owner.lane;
        if gap < 0. {
            result.in_space = result.in_space.min(-gap);
            if -gap < p.side_lane {
                result.can_in = false;
                result.inner_blocker = Some(row.lane);
                result.inner_blocker_index = Some(index);
            }
        } else if gap > 0. {
            result.out_space = result.out_space.min(gap);
            if gap < p.side_lane {
                result.can_out = false;
            }
        }
    }
    result
}

// Passing search can read points directly from live/cached horses. Keeping
// the row view also supports standalone searches without copying horse rows.
pub trait PointRow {
    fn point(&self) -> Row;
}
impl PointRow for Row { fn point(&self) -> Row { *self } }
impl PointRow for Horse { fn point(&self) -> Row { self.point } }

pub struct PassingSearch<'a, T = Row> {
    pub lane_preference: u8,
    pub side_lane: f32,
    pub owner: Row,
    pub phase: i32,
    pub max_lane: f32,
    /// Stable around-horse order excluding the owner, including finishers.
    pub live: &'a [T],
    pub cached: &'a [T],
    /// Visible indices from the cached PreUpdate view, sampled from live rows
    /// when checking the corridor. Do not recompute visibility after movement.
    pub visible: &'a [usize],
    pub targets: &'a [usize],
    pub side: SideRoom,
}

#[derive(Clone, Copy, Debug)]
pub struct MoveParameters {
    pub power_coefficient: f32,
    pub speed_add: f32,
    pub base_speed: f32,
    pub outer_coefficient: f32,
    pub acceleration: f32,
}

impl MoveParameters {
    pub fn from_value(value: &crate::json::Value) -> Result<Self, String> {
        let number = |key| -> Result<f32, String> {
            let result = value.get_f64(key)? as f32;
            if result.is_finite() {
                Ok(result)
            } else {
                Err(format!("Invalid lane parameter {key}"))
            }
        };
        Ok(Self {
            power_coefficient: number("laneMoveSpeedPowCoef")?,
            speed_add: number("laneMoveSpeedAdd")?,
            base_speed: number("laneMoveSpeedBase")?,
            outer_coefficient: number("laneMoveSpeedOutCoef")?,
            acceleration: number("laneMoveAccelMoveSpeedBaseCoef")?,
        })
    }
}

#[derive(Clone, Copy, Debug)]
pub struct MoveState {
    pub lane: f32,
    pub target: f32,
    pub speed: f32,
    pub continue_time: f32,
    pub continue_direction: i32,
}

pub struct MoveContext<M> {
    /// Switch to the post-finish rule after the one-second grace period.
    pub after_goal: bool,
    pub position: f32,
    pub power: f32,
    pub phase: i32,
    pub rank: usize,
    pub first_move_point: f32,
    pub max_lane: f32,
    pub side: SideRoom,
    pub modifiers: M,
}

fn approximately(a: f32, b: f32) -> bool {
    (a - b).abs() < (1e-6_f32 * a.abs().max(b.abs())).max(1.1210387714598537e-44_f32)
}

impl MoveState {
    /// The separate field-overlap pass must run after every runner moves.
    /// Returns whether movement occurred; blocked moves may retain momentum.
    pub fn step(&mut self, context: MoveContext<impl IntoIterator<Item = f32>>, dt: f32, p: MoveParameters) -> bool {
        use crate::retail_physics::{apply_additive_modifiers, bounded_stat};
        self.target = self.target.clamp(0., context.max_lane);
        if approximately(self.target, self.lane) {
            self.continue_time = 0.;
            return false;
        }
        let previous_direction = self.continue_direction;
        self.continue_direction = (self.target >= self.lane) as i32;
        let speed = if context.after_goal {
            // Finished runners use signed dt as their lateral speed. The
            // displacement below therefore uses dt twice, with no normal
            // acceleration, skill modifiers or inward lane multiplier.
            if self.target < self.lane { -dt } else { dt }
        } else {
            // v20: lateral movement follows the backend's x87-style evaluation:
            // the base rate local is computed at double and rounded once; the
            // factor is an unrounded double temporary of `rate * factor`, whose
            // product is rounded once. Inward speed and the lane update are
            // likewise double expressions rounded on the store (full corpus:
            // exact distance samples +135k, never-drifting runners +2079).
            let rate = ((bounded_stat(context.power) as f64 * p.power_coefficient as f64
                + p.speed_add as f64)
                * p.base_speed as f64) as f32;
            let factor = if context.phase >= 2 {
                // v10: official late-race lateral speed uses the 0-based order (leader x1.00).
                1. + (context.rank as f64 - 1.) * 0.01f32 as f64
            } else if context.position <= context.first_move_point {
                // v69: the lane ratio is a float quotient (doc 13.186).
                1. + (self.lane / context.max_lane) as f64 * p.outer_coefficient as f64
            } else {
                1.
            };
            let rate = (rate as f64 * factor) as f32;
            // v69: the lane-change acceleration is an unrounded double temporary
            // added to the stored lateral speed (doc 13.186).
            let acceleration = (p.acceleration as f64 * p.base_speed as f64) * dt as f64;
            self.speed = if self.speed < rate {
                ((self.speed as f64 + acceleration) as f32).min(rate)
            } else {
                ((self.speed as f64 - acceleration) as f32).max(rate)
            }
            .max(0.);
            let mut speed =
                apply_additive_modifiers(self.speed, context.modifiers).clamp(0., 0.6);
            if approximately(speed, 0.) {
                return false;
            }
            if self.target < self.lane {
                speed = (-(speed as f64) * (1. + self.lane as f64)) as f32;
            }
            speed
        };
        let mut next = (self.lane as f64 + dt as f64 * speed as f64) as f32;
        next = if self.target < self.lane {
            next.max(self.target)
        } else {
            next.min(self.target)
        };
        next = next.clamp(0., context.max_lane);
        if (next < self.lane && !context.side.can_in) || (next > self.lane && !context.side.can_out)
        {
            return false;
        }
        let moved = next != self.lane;
        self.lane = next;
        if previous_direction == self.continue_direction {
            self.continue_time += dt;
        }
        if approximately(next, self.target) {
            self.speed = 0.;
        }
        moved
    }
}

impl<T: PointRow> PassingSearch<'_, T> {
    pub fn target(&self) -> f32 {
        self.target_sorted(None)
    }

    /// `sorted` gives the cached rows' roster sorted by position, each roster
    /// index's place in that order, and the owner's roster index. Crowd
    /// steps then visit only rows up to 3 m ahead, keeping the same choice.
    fn target_sorted(&self, sorted: Option<(&[usize], &[usize], usize)>) -> f32 {
        #[cfg(test)] if sorted.is_some() {
            let indexed = self.target_sorted_unchecked(None);
            assert_eq!(self.target_sorted_unchecked(sorted).to_bits(), indexed.to_bits());
            return indexed;
        }
        self.target_sorted_unchecked(sorted)
    }

    fn target_sorted_unchecked(&self, sorted: Option<(&[usize], &[usize], usize)>) -> f32 {
        let lane = self.owner.lane;
        const EDGE: f32 = 0.055555559694767_f32;
        const STRAIGHT: f32 = 0.0555555559694767_f32;
        const CORRIDOR: f32 = 0.04444444924592972_f32;
        const CROWD: f32 = 0.1111111119389534_f32;
        assert_eq!(
            self.live.len(),
            self.cached.len(),
            "Live/cached horse indices must align"
        );
        let clear = |candidate: f32, end: f32, bounds: Option<(f64, f64)>| {
            if !(0. ..=self.max_lane).contains(&candidate) || !self.side.reachable(lane, candidate)
            {
                return false;
            }
            let (low, high) = bounds.unwrap_or(((candidate - CORRIDOR) as f64, (candidate + CORRIDOR) as f64));
            !self.visible.iter().any(|&i| {
                let row = self.live[i].point();
                self.owner.position <= row.position
                    && row.position <= end
                    && low <= row.lane as f64
                    && row.lane as f64 <= high
            })
        };
        let fits_side_space = |candidate: f32| {
            let inward = if self.side.in_space < lane {
                (self.side.in_space - self.side_lane).max(0.)
            } else { self.side.in_space };
            let outward = if self.side.out_space < self.max_lane - lane {
                (self.side.out_space - self.side_lane).max(0.)
            } else { self.side.out_space };
            let delta = candidate - lane;
            if delta < 0. { -delta <= inward } else { delta <= outward }
        };
        let mut best = lane;
        let mut best_score = f32::INFINITY;
        let mut best_origin = f32::NEG_INFINITY;
        let mut best_side = 0.;
        let mut consider = |candidate: f32, origin: Option<f32>, route_side: f32| {
            let weight = if candidate < lane {
                if self.phase == 0 { 100. }
                else if self.phase >= 2 { 1.149999976158142_f32 }
                else { 1. }
            } else { 1. };
            let gap = lane - candidate;
            let skill = if (self.lane_preference == 1 && gap > 0.)
                || (self.lane_preference == 2 && gap < 0.) { 1.5 } else { 1. };
            let cost = ((gap * weight) * skill).abs();
            // A tied route must improve both the target reach and body clearance.
            // Clearance can select a different obstacle side only when both routes
            // move toward that side. Two outward edges may straddle the owner;
            // their equal costs alone must not reverse the retained movement.
            // Preserve ties between the same target's sides and the straight fallback.
            if cost < best_score || (cost == best_score
                && origin.is_some_and(|position| position > best_origin)
                && (candidate - lane) * route_side > 0.
                && (best - lane) * best_side > 0.
                && fits_side_space(candidate) && !fits_side_space(best)) {
                best = candidate;
                best_score = cost;
                best_origin = origin.unwrap_or(f32::NEG_INFINITY);
                best_side = route_side;
            }
        };
        for &index in self.targets {
            for direction in [-1., 1.] {
                let mut edge = index;
                loop {
                    let live = self.live[edge].point();
                    let cached = self.cached[edge].point();
                    let mut next: Option<usize> = None;
                    let mut check = |j: usize, position_gap: f32| {
                        let row = self.cached[j].point();
                        let lane_gap = direction * (row.lane - cached.lane);
                        if (0. ..=3.).contains(&position_gap)
                            && lane_gap > 0.
                            && lane_gap < CROWD
                            && direction * (self.live[j].point().lane - live.lane) > 0.
                        {
                            // Python max retains the first entry on equal
                            // live lane; do not let a sort choose the last.
                            let lane = direction * self.live[j].point().lane;
                            if next.map_or(true, |k| {
                                let best = direction * self.live[k].point().lane;
                                lane > best || (lane == best && j < k)
                            }) {
                                next = Some(j);
                            }
                        }
                    };
                    match sorted {
                        // Float subtraction is monotonic: later rows only
                        // grow the gap; earlier rows can only tie at zero.
                        Some((order, slot, owner)) => {
                            let at = slot[edge + usize::from(edge >= owner)];
                            for &f in &order[at + 1..] {
                                if f == owner { continue; }
                                let j = f - usize::from(f > owner);
                                let gap = self.cached[j].point().position - cached.position;
                                if gap > 3. { break; }
                                check(j, gap);
                            }
                            for &f in order[..at].iter().rev() {
                                if f == owner { continue; }
                                let j = f - usize::from(f > owner);
                                let gap = self.cached[j].point().position - cached.position;
                                if gap < 0. { break; }
                                check(j, gap);
                            }
                        }
                        None => for (j, row) in self.cached.iter().enumerate() {
                            check(j, row.point().position - cached.position);
                        },
                    }
                    match next {
                        Some(i) => edge = i,
                        None => break,
                    }
                }
                let row = self.live[edge].point();
                let candidate = row.lane + direction * EDGE;
                if clear(candidate, row.position + 0.5, None) {
                    consider(candidate, Some(self.cached[index].point().position), direction);
                }
            }
        }
        let straight = if self.phase < 2 && self.side.can_in && lane > STRAIGHT {
            lane - STRAIGHT
        } else {
            lane
        };
        let nearest = self
            .targets
            .iter()
            .map(|&i| self.live[i].point().position)
            .fold(f32::MAX, f32::min);
        // Evaluate the shifted corridor in wide arithmetic, then store each
        // completed bound as float32 before the inclusive lane comparison.
        // Rounding the unshifted edges first can admit a blocked inward path.
        // Three captured races distinguish this through the subsequent lane
        // movement, including a blocker exactly on the rounded lower bound.
        let bounds = if straight != lane {
            Some(((lane as f64 - CORRIDOR as f64 - STRAIGHT as f64) as f32 as f64,
                (lane as f64 + CORRIDOR as f64 - STRAIGHT as f64) as f32 as f64))
        } else {
            None
        };
        if clear(straight, nearest + 3., bounds) {
            consider(straight, None, 0.);
        }
        best
    }
}

/// Separate manager pass after lateral movement, using the loaded comparison
/// sort's equal-key permutation. It does not clamp the displacement to a rail.
pub fn resolve_overlaps(rows: &mut [Row], force_checks: &mut [bool]) {
    resolve_overlaps_with_order(rows, force_checks, &mut Vec::new());
}

pub fn resolve_overlaps_with_order(rows: &mut [Row], force_checks: &mut [bool], order: &mut Vec<usize>) {
    assert_eq!(rows.len(), force_checks.len());
    order.clear();
    order.extend(0..rows.len());
    comparison_sort(order, |&a, &b| {
        (rows[a].lane as i32).cmp(&(rows[b].lane as i32))
    });
    if let Some(&first) = order.first() {
        force_checks[first] = false;
    }
    for pair in order.windows(2) {
        let previous = rows[pair[0]];
        let current = &mut rows[pair[1]];
        if (current.position - previous.position).abs() < 0.4
            && (current.lane - previous.lane).abs() < (0.4_f64 / 18.) as f32
        {
            current.lane = previous.lane + (0.4_f64 / 18.) as f32;
            force_checks[pair[1]] = true;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::json::Value;

    #[test]
    fn passing_corridor_includes_rounded_lower_edge_and_excludes_next_float() {
        // Course 11102, 16 runners: gate 11 at 50.48318862915039 seconds.
        // Gate 15 lies exactly on the inward corridor's final float32 edge.
        // The outward choice restores the complete captured replay.
        let owner = Row { position: 983.1047973632812, lane: 0.1712033450603485 };
        let live = [
            Row { position: 996.8428955078125, lane: 0. },
            Row { position: 985.94384765625, lane: 0.18314433097839355 },
            Row { position: 1000.6927490234375, lane: 0.11035139113664627 },
            Row { position: 1009.8056640625, lane: 0. },
            Row { position: 1008.3018798828125, lane: 0.04622805863618851 },
            Row { position: 986.1582641601562, lane: 0.072707898914814 },
            Row { position: 1001.1455078125, lane: 0.18637758493423462 },
            Row { position: 994.541259765625, lane: 0.009614402428269386 },
            Row { position: 988.8441162109375, lane: 0. },
            Row { position: 994.8853759765625, lane: 0.055555559694767 },
            Row { position: 990.4222412109375, lane: 0.09033980220556259 },
            Row { position: 999.5616455078125, lane: 0. },
            Row { position: 987.0814819335938, lane: 0.18172475695610046 },
            Row { position: 986.8275756835938, lane: 0.0712033361196518 },
            Row { position: 1002.341552734375, lane: 0. },
        ];
        let mut cached = live;
        for (row, position) in cached[..10].iter_mut().zip([
            995.5263671875, 984.6029052734375, 999.35693359375, 1008.4671020507812,
            1006.9469604492188, 984.8319702148438, 999.7761840820312, 993.1939086914062,
            987.4900512695312, 993.5510864257812,
        ]) { row.position = position; }
        let side = SideRoom { can_in: true, can_out: true,
            in_space: owner.lane, out_space: 1.0287965536117554,
            inner_blocker: None, inner_blocker_index: None };
        let target = |rows: &[Row]| PassingSearch {
            lane_preference: 0, side_lane: 0.1111110970377922, owner, phase: 1, max_lane: 1.2,
            live: rows, cached: &cached, visible: &[0, 1, 2, 4, 6, 7, 9, 10, 11, 12, 13, 14],
            targets: &[1], side,
        }.target();
        assert_eq!(target(&live), 0.23869988322257996_f32);
        let mut outside = live;
        outside[13].lane = f32::from_bits(live[13].lane.to_bits() - 1);
        assert_eq!(target(&outside), 0.11564779281616211_f32);
    }

    #[test]
    fn passing_ties_require_more_target_reach_and_body_clearance() {
        let block = BlockParameters { front_distance: 2., front_lane: 0.0416666716337204,
            side_distance: 1.05, side_lane: 0.1111110970377922 };
        let owner = Row { position: 796.3378295898438, lane: 0.07111842185258865 };
        let cached = [
            Row { position: 797.9921264648438, lane: 0. },
            Row { position: 797.9982299804688, lane: owner.lane },
            Row { position: owner.position, lane: 0.18366937339305878 },
        ];
        let mut live = cached;
        live[0].position = 799.361328125;
        let search = PassingSearch { lane_preference: 0, side_lane: block.side_lane,
            owner, phase: 1, max_lane: 1.25, live: &live, cached: &cached,
            visible: &[0, 1], targets: &[0, 1], side: side_room(owner, 1.25, &cached, block) };
        assert_eq!(search.target(), 0.015562862157821655_f32);
        // Loaded body spacing matters: with room on both sides, keep the first route.
        let narrow = PassingSearch { side_lane: 0.04, ..search };
        assert_eq!(narrow.target(), 0.12667398154735565_f32);

        let owner = Row { position: 1014.4103393554688, lane: 0.05586765334010124 };
        let rows = [
            Row { position: 1020.3208618164062, lane: 0.07183811813592911 },
            Row { position: 1016.2098999023438, lane: owner.lane },
            Row { position: 1015.2350463867188, lane: 0.17857620120048523 },
        ];
        let search = PassingSearch { lane_preference: 0, side_lane: block.side_lane,
            owner, phase: 1, max_lane: 1.25, live: &rows, cached: &rows,
            visible: &[0, 1], targets: &[0, 1], side: side_room(owner, 1.25, &rows, block) };
        // The inward target route costs one ULP more. The later straight fallback
        // ties the outward route, so it must not replace that passing route.
        assert_eq!(search.target(), 0.11142320930957794_f32);
    }

    #[test]
    fn passing_ties_preserve_two_outward_edges_straddling_the_owner() {
        let block = BlockParameters { front_distance: 2., front_lane: 0.0416666716337204,
            side_distance: 1.05, side_lane: 0.1111110970377922 };
        let owner = Row { position: 387.21881103515625, lane: 0.07712357491254807 };
        let cached = [
            Row { position: 388.56243896484375, lane: 0.021568015217781067 },
            Row { position: 391.1722717285156, lane: 0.01996961422264576 },
            Row { position: 386.2972717285156, lane: 0.1887470781803131 },
        ];
        let mut live = cached;
        live[0] = Row { position: 389.92626953125, lane: 0.023166416212916374 };
        live[1].position = 392.5345153808594;
        let first = live[0].lane + 0.055555559694767_f32;
        let second = live[1].lane + 0.055555559694767_f32;
        assert_eq!((first - owner.lane).abs(), (second - owner.lane).abs());
        assert!(second < owner.lane && owner.lane < first);
        let search = PassingSearch { lane_preference: 0, side_lane: block.side_lane,
            owner, phase: 1, max_lane: 1.25, live: &live, cached: &cached,
            visible: &[0, 1], targets: &[0, 1], side: side_room(owner, 1.25, &cached, block) };
        // Both routes pass outside their obstacle. Keep the nearer route even
        // though the farther edge would move inward and has more body clearance.
        assert_eq!(search.target(), first);
    }

    #[test]
    fn passing_ties_keep_the_first_side_of_the_same_root() {
        let block = BlockParameters { front_distance: 2., front_lane: 0.0416666716337204,
            side_distance: 1.05, side_lane: 0.1111110970377922 };
        let owner = Row { position: 100., lane: 0.34751784801483154 };
        let edge = 0.055555559694767_f32;
        let rows = [
            Row { position: 102., lane: owner.lane },
            Row { position: 102., lane: owner.lane - edge },
            Row { position: 102., lane: owner.lane + edge },
            Row { position: 99.9, lane: owner.lane - 0.11425468 },
        ];
        let side = side_room(owner, 1.25, &rows, block);
        let search = PassingSearch { lane_preference: 0, side_lane: block.side_lane,
            owner, phase: 1, max_lane: 1.25, live: &rows, cached: &rows,
            visible: &[0, 1, 2], targets: &[0], side };
        let inward = rows[1].lane - edge;
        let outward = rows[2].lane + edge;
        assert_eq!((owner.lane - inward).abs(), (outward - owner.lane).abs());
        assert!(owner.lane - inward > side.in_space - block.side_lane);
        assert!(outward - owner.lane < side.out_space);
        // The outward side has more lateral room, but does not reach a farther root.
        assert_eq!(search.target(), inward);
    }

    #[test]
    fn experimental_gap_refresh_is_one_search_and_preserves_cooldown() {
        let p = TargetParameters {
            block: BlockParameters { front_distance: 2., front_lane: 0.05,
                side_distance: 1., side_lane: 1. / 18. },
            force_in_threshold: 0.15, cooldown: 1., outward_normalize: 1.,
            outward_coefficient: 0.1, outward_random: 0.1,
        };
        for variant in 0..6 {
            let mut c = TargetContext {
                neutral_pace: true, lane_preference: 0,
                owner: Horse { point: Row { position: 100., lane: 0.5 }, speed: 20., target: 22. },
                phase: 0, max_lane: 1., vision: 20., first_move_point: 500.,
                final_corner_start: None, empty_in_move: true,
                previous_target: 0.5, fixed_goal: 0., has_hp: true, pace_down: false,
            };
            match variant {
                1 => c.phase = 1,
                2 => c.neutral_pace = false,
                3 => c.pace_down = true,
                4 => c.previous_target = 0.6,
                _ => (),
            }
            let mut state = TargetState::default();
            state.cooldown = 1.;
            state.side = Some(SideRoom { can_in: false, can_out: variant == 5,
                in_space: 0., out_space: 0., inner_blocker: None, inner_blocker_index: None });
            state.update_targets(&c, &[], 0.125, p);
            assert!(!state.skip_passing);
            state.side.as_mut().unwrap().can_in = true;
            state.update_targets(&c, &[], 0.125, p);
            let refresh = cfg!(feature = "experimental-gap-refresh") && variant == 0;
            assert_eq!(state.skip_passing, refresh);
            assert_eq!(state.force_check, refresh);
            assert_eq!(state.cooldown, 0.75);
            state.force_check = false;
            state.update_targets(&c, &[], 0.125, p);
            assert!(!state.skip_passing);
            assert!(!state.force_check);
            assert_eq!(state.cooldown, 0.625);
        }
    }

    #[test]
    fn fused_lane_cache_matches_independent_queries_and_owner_changes() {
        let p = TargetParameters {
            block: BlockParameters { front_distance: 2., front_lane: 0.05,
                side_distance: 1., side_lane: 1. / 18. },
            force_in_threshold: 0.15, cooldown: 1., outward_normalize: 1.,
            outward_coefficient: 0.1, outward_random: 0.1,
        };
        let mut seed = 91234567u32;
        let mut draw = || {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            (seed >> 8) as f32 / (1u32 << 24) as f32
        };
        let side_bits = |s: SideRoom| (s.can_in, s.can_out, s.in_space.to_bits(),
            s.out_space.to_bits(), s.inner_blocker.map(f32::to_bits), s.inner_blocker_index);
        for case in 0..512 {
            let owner = Horse { point: Row { position: 100., lane: 0.5 }, speed: 20., target: 22. };
            let mut c = TargetContext {
                neutral_pace: true,
                lane_preference: 0, owner, phase: 0, max_lane: 1., vision: 20.,
                first_move_point: 200., final_corner_start: None, empty_in_move: true,
                previous_target: 0.5, fixed_goal: 0., has_hp: true, pace_down: false,
            };
            let mut rows: Vec<_> = (0..[0, 1, 2, 9, 18, 70][case % 6]).map(|_| Horse {
                point: Row { position: 96. + draw() * 10., lane: 0.3 + draw() * 0.4 },
                speed: 18. + draw() * 6., target: 18. + draw() * 6.,
            }).collect();
            if let Some(row) = rows.first_mut() {
                row.point.position = [100., 101., 102., f32::NAN, f32::INFINITY][case % 5];
            }
            let points: Vec<_> = rows.iter().map(|h| h.point).collect();
            let mut cached = TargetState::default();
            cached.collect(&c, &rows, p);
            assert_eq!(side_bits(cached.side.unwrap()), side_bits(side_room(owner.point, c.max_lane, &points, p.block)));
            assert_eq!(cached.front_cache.unwrap().3, front_index(owner.point, &points, p.block));
            let visible: Vec<_> = points.iter().enumerate().filter_map(|(i, row)|
                is_visible(row.position - owner.point.position, row.lane - owner.point.lane, c.vision).then_some(i)).collect();
            assert_eq!(cached.visible, visible);
            let force = points.iter().any(|row| {
                let gap = owner.point.lane - row.lane;
                (row.position - owner.point.position).abs() < p.block.side_distance
                    && gap > 0. && gap < p.block.side_lane
            });
            assert_eq!(cached.force_in, force);
            let mut uncached = TargetState::default();
            uncached.collect(&c, &rows, p);
            uncached.front_cache = None;
            // A callback can move the owner between collection and targeting;
            // parameter changes must invalidate the query as well.
            let mut changed = p;
            match case % 4 {
                1 => c.owner.point.position += 1.,
                2 => c.owner.point.lane += 0.05,
                3 => changed.block.front_lane *= 2.,
                _ => {},
            }
            cached.update_targets(&c, &rows, 1. / 15., changed);
            uncached.update_targets(&c, &rows, 1. / 15., changed);
            assert_eq!(cached.targets, uncached.targets, "case {case}");
            assert_eq!(cached.cooldown.to_bits(), uncached.cooldown.to_bits());
        }
    }

    #[test]
    fn visible_cone_preserves_captured_rounding_boundary() {
        let gap = 1193.378173828125_f32 - 1191.0203857421875_f32;
        let outside = 0.2024788111448288_f32 - 0.10926413536071777_f32;
        assert!(!is_visible(gap, outside, 20.));
        assert!(!is_visible(gap, -outside, 20.));
        let edge = f32::from_bits(outside.to_bits() - 1);
        assert!(is_visible(gap, edge, 20.));
        assert!(is_visible(gap, -edge, 20.));
        assert!(!is_visible(0., 0., 0.));
    }

    #[test]
    fn post_finish_lane_motion_uses_signed_dt_without_normal_modifiers() {
        let p = MoveParameters { power_coefficient: 0.001, speed_add: 0.3,
            base_speed: 0.02, outer_coefficient: 0.05, acceleration: 1.5 };
        let dt = 0.0666_f32;
        for (target, sign) in [(0., -1.), (1., 1.)] {
            let mut state = MoveState { lane: 0.5, target, speed: 0.03,
                continue_time: 0., continue_direction: (sign > 0.) as i32 };
            let context = |allowed| MoveContext { after_goal: true,
                position: 1820., power: 1200., phase: 2, rank: 8,
                first_move_point: 0., max_lane: 1.2, modifiers: [0.3],
                side: SideRoom { can_in: allowed, can_out: allowed,
                    in_space: 0.5, out_space: 0.7, inner_blocker: None,
                    inner_blocker_index: None } };
            assert!(!state.step(context(false), dt, p));
            assert_eq!(state.lane, 0.5);
            assert!(state.step(context(true), dt, p));
            assert_eq!(state.lane, (0.5_f64 + sign as f64 * dt as f64 * dt as f64) as f32);
            assert_eq!(state.speed, 0.03);
            state.target = state.lane + sign * 0.001;
            assert!(state.step(context(true), dt, p));
            assert_eq!(state.lane, state.target);
        }
    }

    #[test]
    fn front_block_preserves_captured_inclusive_and_exclusive_edges() {
        let p = BlockParameters {
            front_distance: 2., front_lane: 0.0416666716337204,
            side_distance: 1.05, side_lane: 0.1111110970377922,
        };
        // Captured movement boundary: the previous expression put this lane
        // one float above the envelope, postponing blocking by a full tick.
        let owner = Row { position: 788.2689819335938, lane: 0.02591502107679844 };
        let blocker = Row { position: 789.5291137695313, lane: 0. };
        assert_eq!(front_index(owner, &[blocker], p), Some(0));
        assert!(has_front_blocker(owner, [blocker].into_iter(), p));
        let outside = Row { lane: f32::from_bits(owner.lane.to_bits() + 1), ..owner };
        assert_eq!(front_index(outside, &[blocker], p), None);
        assert!(!has_front_blocker(outside, [blocker].into_iter(), p));
        // Keeping the narrowing factor wide would include this outside runner.
        let owner = Row { position: 1042.1102294921875, lane: 0.019883815199136734 };
        let blocker = Row { position: 1042.9443359375, lane: 0.05112415552139282 };
        assert_eq!(front_index(owner, &[blocker], p), None);
        assert!(!has_front_blocker(owner, [blocker].into_iter(), p));
        // At a third captured boundary, keeping the final comparison wide
        // would incorrectly exclude a blocker that must remain eligible.
        let owner = Row { position: 887.0662841796875, lane: 0.2476646900177002 };
        let blocker = Row { position: 887.30859375, lane: 0.20902688801288605 };
        assert_eq!(front_index(owner, &[blocker], p), Some(0));
        assert!(has_front_blocker(owner, [blocker].into_iter(), p));
        // Multiplying the lane coefficient before the normalized distance
        // would incorrectly exclude this near-endpoint blocker.
        let owner = Row { position: 609.3488159179688, lane: 0.14428995549678802 };
        let blocker = Row { position: 611.3174438476562, lane: 0.12723113596439362 };
        assert_eq!(front_index(owner, &[blocker], p), Some(0));
        assert!(has_front_blocker(owner, [blocker].into_iter(), p));
        for gap in [0., 2.] {
            assert_eq!(front_index(owner, &[Row {
                position: owner.position + gap, lane: owner.lane,
            }], p), None);
        }
    }

    #[test]
    fn lane_continuity_preserves_blocked_time_and_skips_direction_changes() {
        let p = MoveParameters { power_coefficient: 0.001, speed_add: 0.3,
            base_speed: 0.02, outer_coefficient: 0.05, acceleration: 1.5 };
        let mut state = MoveState { lane: 0.6, target: 0., speed: 0.,
            continue_time: 0., continue_direction: 0 };
        let step = |s: &mut MoveState, allowed| {
            s.step(MoveContext { after_goal: false, position: 100., power: 1000., phase: 0,
                rank: 1, first_move_point: 0., max_lane: 1.3, modifiers: std::iter::empty(),
                side: SideRoom { can_in: allowed, can_out: allowed,
                    in_space: 1., out_space: 1., inner_blocker: None, inner_blocker_index: None } }, 0.0666, p)
        };
        for _ in 0..15 { step(&mut state, true); }
        assert!(state.continue_time < 1.);
        step(&mut state, true);
        assert!(state.continue_time >= 1.);
        let time = state.continue_time;
        assert!(!step(&mut state, false));
        assert_eq!(state.continue_time, time);
        state.target = 1.3;
        step(&mut state, true);
        assert_eq!(state.continue_direction, 1);
        assert_eq!(state.continue_time, time);
        step(&mut state, true);
        assert_eq!(state.continue_time, time + 0.0666);
        state.target = state.lane;
        step(&mut state, true);
        assert_eq!(state.continue_time, 0.);
    }
    fn row(v: &Value) -> Row {
        let a = v.as_array().unwrap();
        Row {
            position: a[0].as_f64().unwrap() as f32,
            lane: a[1].as_f64().unwrap() as f32,
        }
    }
    fn indices(v: &Value, name: &str) -> Vec<usize> {
        v.get_array(name)
            .unwrap()
            .iter()
            .map(|n| n.as_i64().unwrap() as usize)
            .collect()
    }
    fn fixture() -> Value {
        crate::json::parse(include_str!("../tests/fixtures/retail_lane_port.json"))
        .unwrap()
    }
    #[test]
    fn cached_and_live_passing_search_matches_python_bits() {
        let f = fixture();
        let p = f.get("block").unwrap();
        let block = BlockParameters {
            front_distance: p.get_f64("FrontBlockDistanceGap").unwrap() as f32,
            front_lane: p.get_f64("FrontBlockLaneGap").unwrap() as f32,
            side_distance: p.get_f64("SideBlockDistanceGap").unwrap() as f32,
            side_lane: p.get_f64("SideBlockLaneGap").unwrap() as f32,
        };
        for (case, v) in f.get_array("searches").unwrap().iter().enumerate() {
            let owner = row(v.get("owner").unwrap());
            let cached = v
                .get_array("cached")
                .unwrap()
                .iter()
                .map(row)
                .collect::<Vec<_>>();
            let live = v
                .get_array("live")
                .unwrap()
                .iter()
                .map(row)
                .collect::<Vec<_>>();
            let max_lane = v.get_f64("max_lane").unwrap() as f32;
            let side = side_room(owner, max_lane, &cached, block);
            let targets = indices(v, "targets");
            let visible = indices(v, "visible");
            let vision = v.get_f64("vision").unwrap() as f32;
            let actual_visible: Vec<_> = cached
                .iter()
                .enumerate()
                .filter(|(_, r)| {
                    is_visible(r.position - owner.position, r.lane - owner.lane, vision)
                })
                .map(|(i, _)| i)
                .collect();
            assert_eq!(actual_visible, visible, "visibility case {case}");
            assert_eq!(
                front_index(owner, &cached, block)
                    .map(|i| i as i64)
                    .unwrap_or(-1),
                v.get_i64("front").unwrap(),
                "front case {case}"
            );
            let target = PassingSearch {
                side_lane: block.side_lane,
                lane_preference: v.get("lane_preference").and_then(Value::as_i64).unwrap_or(0) as u8,
                owner,
                phase: v.get_i64("phase").unwrap() as i32,
                max_lane,
                live: &live,
                cached: &cached,
                visible: &visible,
                targets: &targets,
                side,
            }
            .target();
            assert_eq!(
                target.to_bits(),
                v.get_i64("target_bits").unwrap() as u32,
                "passing case {case}"
            );
            let horses = |rows: &[Row]| rows.iter().enumerate().map(|(i, &point)|
                Horse { point, speed: i as f32, target: f32::NAN }).collect::<Vec<_>>();
            let live_horses = horses(&live);
            let cached_horses = horses(&cached);
            let direct = PassingSearch {
                side_lane: block.side_lane,
                lane_preference: v.get("lane_preference").and_then(Value::as_i64).unwrap_or(0) as u8,
                owner, phase: v.get_i64("phase").unwrap() as i32, max_lane,
                live: &live_horses, cached: &cached_horses, visible: &visible, targets: &targets, side,
            }.target();
            assert_eq!(direct.to_bits(), v.get_i64("target_bits").unwrap() as u32,
                "direct horse passing case {case}");
        }
    }
    #[test]
    fn overlap_order_and_flags_match_python_on_small_and_large_fields() {
        for v in fixture().get_array("overlaps").unwrap() {
            let mut rows = v
                .get_array("rows")
                .unwrap()
                .iter()
                .map(row)
                .collect::<Vec<_>>();
            let mut flags = v
                .get_array("flags")
                .unwrap()
                .iter()
                .map(|x| x.as_bool().unwrap())
                .collect::<Vec<_>>();
            resolve_overlaps(&mut rows, &mut flags);
            let expected = v.get_array("expected").unwrap();
            for (i, r) in rows.iter().enumerate() {
                let e = expected[i].as_array().unwrap();
                assert_eq!(r.lane.to_bits(), e[0].as_i64().unwrap() as u32);
                assert_eq!(flags[i], e[1].as_bool().unwrap());
            }
        }
    }

    #[test]
    fn lateral_acceleration_and_permissions_match_snapshot_bits() {
        let fixture = fixture();
        let p = MoveParameters::from_value(fixture.get("move_parameters").unwrap()).unwrap();
        for (case, row) in fixture.get_array("moves").unwrap().iter().enumerate() {
            let n = |key| row.get_f64(key).unwrap() as f32;
            let mut state = MoveState {
                lane: n("lane"),
                target: n("target"),
                speed: n("speed"),
                continue_time: 0.,
                continue_direction: 0,
            };
            let modifiers = row
                .get_array("modifiers")
                .unwrap()
                .iter()
                .map(|x| x.as_f64().unwrap() as f32)
                .collect::<Vec<_>>();
            let side = SideRoom {
                can_in: row.get_bool("can_in").unwrap(),
                can_out: row.get_bool("can_out").unwrap(),
                in_space: 0.,
                out_space: 0.,
                inner_blocker: None,
                inner_blocker_index: None,
            };
            let context = MoveContext {
                after_goal: false,
                position: n("position"),
                power: n("power"),
                phase: n("phase") as i32,
                rank: n("rank") as usize,
                first_move_point: n("first_move"),
                max_lane: n("max_lane"),
                side,
                modifiers: modifiers.iter().copied(),
            };
            let moved = state.step(context, n("dt"), p);
            for (channel, (actual, expected)) in [state.lane, state.target, state.speed]
                .iter()
                .zip(row.get_array("expected_bits").unwrap())
                .enumerate()
            {
                assert_eq!(
                    actual.to_bits(),
                    expected.as_i64().unwrap() as u32,
                    "move case {case} channel {channel}"
                );
            }
            assert_eq!(
                moved,
                row.get_bool("moved").unwrap(),
                "movement flag case {case}"
            );
        }
    }

    #[test]
    fn target_state_retention_cooldown_and_shared_draws_match_python() {
        let fixture = crate::json::parse(include_str!("../tests/fixtures/retail_lane_state_port.json"))
        .unwrap();
        let p = TargetParameters::from_value(fixture.get("parameters").unwrap()).unwrap();
        let horse = |v: &Value| {
            let a = v.as_array().unwrap();
            Horse {
                point: Row {
                    position: a[0].as_f64().unwrap() as f32,
                    lane: a[1].as_f64().unwrap() as f32,
                },
                speed: a[2].as_f64().unwrap() as f32,
                target: a[3].as_f64().unwrap() as f32,
            }
        };
        for trace in fixture.get_array("traces").unwrap() {
            let mut rng =
                crate::retail_random::RetailRandom::new(trace.get_i64("seed").unwrap() as i32);
            let mut state = TargetState::default();
            for (tick, row) in trace.get_array("rows").unwrap().iter().enumerate() {
                if tick % 13 == 0 {
                    rng.real(-1., 1.);
                }
                let v = row.get("context").unwrap();
                let n = |key| v.get_f64(key).unwrap() as f32;
                let c = TargetContext {
                    neutral_pace: true,
                    lane_preference: v.get("lane_preference").and_then(Value::as_i64).unwrap_or(0) as u8,
                    owner: horse(v.get("owner").unwrap()),
                    phase: n("phase") as i32,
                    max_lane: n("max_lane"),
                    vision: n("vision"),
                    first_move_point: n("first_move"),
                    final_corner_start: v.get("final_corner").unwrap().as_f64().map(|x| x as f32),
                    empty_in_move: v.get_bool("empty_in_move").unwrap(),
                    previous_target: n("previous_target"),
                    fixed_goal: n("fixed_goal"),
                    has_hp: v.get_bool("has_hp").unwrap(),
                    pace_down: v.get_bool("pace_down").unwrap(),
                };
                let cached = row
                    .get_array("cached")
                    .unwrap()
                    .iter()
                    .map(horse)
                    .collect::<Vec<_>>();
                let live = row
                    .get_array("live")
                    .unwrap()
                    .iter()
                    .map(horse)
                    .collect::<Vec<_>>();
                state.collect(&c, &cached, p);
                state.update_targets(&c, &live, fixture.get_f64("dt").unwrap() as f32, p);
                let result = state.target(&c, &live, p, &mut rng);
                assert_eq!(
                    state.targets,
                    indices(row, "targets"),
                    "targets tick {tick}"
                );
                assert_eq!(
                    state.visible,
                    indices(row, "visible"),
                    "visibility tick {tick}"
                );
                assert_eq!(
                    result.to_bits(),
                    row.get_i64("target_bits").unwrap() as u32,
                    "target tick {tick}"
                );
                assert_eq!(
                    state.cooldown.to_bits(),
                    row.get_i64("cooldown_bits").unwrap() as u32,
                    "cooldown tick {tick}"
                );
                assert_eq!(
                    state.extra_outward.map(|x| x.to_bits() as i64),
                    row.get("extra_bits").unwrap().as_i64(),
                    "outward tick {tick}"
                );
                assert_eq!(
                    state.force_check,
                    row.get_bool("force_check").unwrap(),
                    "force tick {tick}"
                );
                assert_eq!(
                    state.force_in,
                    row.get_bool("force_in").unwrap(),
                    "force inward tick {tick}"
                );
                assert_eq!(
                    rng.draw_count,
                    row.get_i64("draws").unwrap() as usize,
                    "draws tick {tick}"
                );
            }
        }
    }
}
