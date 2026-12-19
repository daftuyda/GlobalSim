//! Pre-race ranking for fields without captured server ranks.
//! The three paddock marks are calculated separately. Their final combination
//! is an estimate, so a positive supplied rank always takes precedence.
use crate::course_data::{get_course, CourseData};
use crate::horse_types::{Aptitude, Strategy};
use crate::race_parameters::{parse_grade, parse_ground_condition, parse_season, parse_weather};
use crate::race_solver_builder::{with_skill_table, SkillDef};
use crate::{HorseInputSpec, RaceSpec};
use std::collections::BTreeSet;

struct Conditions {
    course: &'static CourseData,
    season: i32,
    weather: i32,
    ground: Option<i32>,
    grade: i32,
}

impl Conditions {
    // For the paddock a matching distance OR style can grant a bonus.
    // The same applies to surface and going. Ignore live predicates here,
    // including popularity itself. Actual activation still evaluates every
    // required term in the skill's race condition.
    fn possible(&self, expression: &str, horse: &HorseInputSpec, style: Strategy) -> bool {
        expression.split('@').any(|branch| {
            let mut restricted = false;
            for (key, op, rhs) in crate::retail_initialization::terms(branch) {
                let lhs = match key.as_str() {
                    "distance_type" => self.course.distance_type,
                    "course_distance" => self.course.distance as i32,
                    "is_basis_distance" => i32::from(self.course.distance as i32 % 400 == 0),
                    "ground_type" => self.course.surface,
                    "grade" => self.grade,
                    "track_id" => self.course.race_track_id,
                    "rotation" => self.course.turn,
                    "running_style" => style.base_running_style(),
                    // Paddock marks use the individual gate. Race activation
                    // uses one of eight grouped posts.
                    "post_number" => horse.gate_index.saturating_add(1),
                    "season" => self.season,
                    "weather" => self.weather,
                    "ground_condition" => {
                        // A random going may be drawn after the paddock. Only
                        // the other terms can qualify this skill at that point.
                        let Some(ground) = self.ground else {
                            restricted = true;
                            continue;
                        };
                        ground
                    }
                    "base_speed" => horse.speed as i32,
                    "base_wiz" => horse.wisdom as i32,
                    "base_stamina" => horse.stamina as i32,
                    "base_guts" => horse.guts as i32,
                    // Recorded marks ignore is_dirtgrade and the base_power
                    // tier. Both still matter when the race starts.
                    _ => continue,
                };
                let matches = match op.as_str() {
                    "==" => lhs == rhs,
                    "!=" => lhs != rhs,
                    ">=" => lhs >= rhs,
                    "<=" => lhs <= rhs,
                    ">" => lhs > rhs,
                    "<" => lhs < rhs,
                    _ => continue,
                };
                if matches {
                    return true;
                }
                restricted = true;
            }
            !restricted
        })
    }

    fn applies(&self, def: &SkillDef, h: &HorseInputSpec, style: Strategy) -> bool {
        def.alternatives.iter().any(|a| {
            self.possible(&a.condition, h, style)
                && a.precondition
                    .as_deref()
                    .is_none_or(|p| self.possible(p, h, style))
        })
    }
}

fn deviations(values: impl Iterator<Item = f64>) -> Vec<f64> {
    let mut v: Vec<_> = values.collect();
    if v.windows(2).all(|pair| pair[0] == pair[1]) {
        v.fill(50.0);
        return v;
    }
    let mean = v.iter().sum::<f64>() / v.len() as f64;
    let sigma = (v.iter().map(|x| (x - mean).powi(2)).sum::<f64>() / v.len() as f64).sqrt();
    for x in &mut v {
        *x = if sigma > 0.0 {
            (50.0 + 10.0 * (*x - mean) / sigma).max(0.0)
        } else {
            50.0
        };
    }
    v
}

// Inferred from the ordering of captured fields. Combine all three marks
// multiplicatively. A top-five placing adds to that axis before the product,
// so it matters most when the underlying mark is weak.
fn contribution(value: f64, place: usize, standout: bool) -> f64 {
    let weight = if value >= 55.0 {
        value
    } else if standout {
        value.powf(0.8)
    } else {
        // x^(x-54) reaches its minimum at x * (1 + ln(x)) = 54.
        // Hold that minimum in the sparse tail so a lower mark cannot win.
        let x = value.max(14.655);
        x.powf(x - 54.0)
    };
    weight + match place {
        1 => 2.0,
        2 => 1.0,
        3 => 0.5,
        4 | 5 => 0.2,
        _ => 0.0,
    }
}

fn estimate(marks: [f64; 3], places: [usize; 3]) -> f64 {
    let standout = marks.iter().any(|&value| value >= 70.0);
    marks.into_iter().zip(places)
        .map(|(value, place)| contribution(value, place, standout))
        .product()
}

pub(super) fn fill_missing(
    spec: &RaceSpec,
    styles: &[Strategy],
    own_skills: &[std::rc::Rc<BTreeSet<String>>],
    ranks: &mut [i32],
) -> Result<Vec<[usize; 3]>, String> {
    let field = &spec.horses;
    let conditions = Conditions {
        course: get_course(spec.course_id),
        grade: parse_grade(&spec.grade)? as i32,
        season: parse_season(&spec.season)? as i32,
        weather: parse_weather(&spec.weather)? as i32,
        ground: spec.paddock_ground_known.then_some(parse_ground_condition(&spec.ground)? as i32),
    };
    let guts = deviations(field.iter().map(|h| h.guts));
    let wit = deviations(field.iter().map(|h| h.wisdom));
    let mut raw = Vec::with_capacity(field.len());
    with_skill_table(|table| -> Result<(), String> {
        for (i, h) in field.iter().enumerate() {
            let mut stats = [h.speed, h.stamina, h.power];
            for id in own_skills[i].iter() {
                let Some(def) = table.get(id) else { continue };
                if def.popularity == [0; 3] || !conditions.applies(def, h, styles[i]) {
                    continue;
                }
                let weight = if def.wisdom_check {
                    (1.0 - 90.0 / h.wisdom.max(1.0)).max(0.2)
                } else {
                    1.0
                };
                for (x, bonus) in stats.iter_mut().zip(def.popularity) {
                    *x += bonus as f64 * weight;
                }
            }
            let d = Aptitude::parse_str(&h.distance_aptitude_str, "distance")? as usize;
            let s = Aptitude::parse_str(&h.surface_aptitude_str, "surface")? as usize;
            let speed = [1.05, 1.0, 0.9, 0.8, 0.6, 0.4, 0.2, 0.1][d];
            let power = [1.0, 1.0, 1.0, 1.0, 1.0, 0.6, 0.5, 0.4][d]
                * [1.05, 1.0, 0.9, 0.8, 0.7, 0.5, 0.3, 0.1][s];
            let mood = 1.0 + 0.02 * h.mood.clamp(-2, 2) as f64;
            raw.push([
                stats[0] * speed * mood * guts[i].sqrt(),
                stats[1] * mood * guts[i].powf(0.8) * wit[i].powf(0.6),
                stats[2] * power * mood * wit[i].sqrt(),
            ]);
        }
        Ok(())
    })?;
    let mut places = vec![[0; 3]; field.len()];
    let mut order: Vec<_> = (0..field.len()).collect();
    for col in 0..3 {
        let marks = deviations(raw.iter().map(|row| row[col]));
        order.sort_by(|&a, &b| {
            marks[b]
                .total_cmp(&marks[a])
                .then_with(|| field[a].gate_index.cmp(&field[b].gate_index))
        });
        for (position, &i) in order.iter().enumerate() {
            places[i][col] = position + 1;
            raw[i][col] = marks[i];
        }
    }
    let scores: Vec<_> = raw
        .into_iter()
        .zip(&places)
        .map(|(marks, &ranks)| estimate(marks, ranks))
        .collect();
    order.sort_by(|&a, &b| {
        scores[b]
            .total_cmp(&scores[a])
            .then_with(|| field[a].gate_index.cmp(&field[b].gate_index))
    });
    let reserved: BTreeSet<_> = ranks.iter().copied().filter(|&r| r > 0).collect();
    let mut available = (1..).filter(|r| !reserved.contains(r));
    for i in order {
        if ranks[i] <= 0 {
            ranks[i] = available.next().unwrap();
        }
    }
    Ok(places)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paddock_credits_either_matching_race_restriction() {
        crate::course_data::init_courses(crate::load_course_table(crate::COURSE_DATA_JSON).unwrap());
        let input = crate::json::parse(include_str!("../examples/race.jsonl")).unwrap();
        let spec = crate::parse_race_spec(&input).unwrap();
        let horse = &spec.horses[0];
        // Turf mile, soft going. These are paddock bonuses only.
        let mut race = Conditions {
            course: get_course(10602),
            season: 1,
            weather: 1,
            grade: 100,
            ground: Some(3),
        };
        let long = "distance_type==4&running_style==3&is_lastspurt==1&order_rate>=40";
        assert!(race.possible(long, horse, Strategy::Sasi));
        assert!(!race.possible(long, horse, Strategy::Senkou));
        assert!(race.possible("distance_type==2&running_style==3", horse, Strategy::Senkou));
        let dirt = "ground_type==2&ground_condition==3@ground_type==2&ground_condition==4";
        assert!(race.possible(dirt, horse, Strategy::Sasi));
        race.ground = None;
        assert!(!race.possible(dirt, horse, Strategy::Sasi));
        assert!(!race.possible("ground_condition!=1", horse, Strategy::Sasi));
        assert!(race.possible("ground_type==1&ground_condition==1", horse, Strategy::Sasi));
        race.ground = Some(1);
        assert!(!race.possible(dirt, horse, Strategy::Sasi));
        assert!(!race.possible("distance_type==4&phase_random==1", horse, Strategy::Sasi));
        assert!(race.possible("popularity>=4", horse, Strategy::Sasi));
    }

    #[test]
    fn equal_stats_have_neutral_deviations_even_after_rounding() {
        assert_eq!(deviations([1000.1; 18].into_iter()), vec![50.0; 18]);
    }

    #[test]
    fn close_career_marks_straddle_the_long_shot_cutoff() {
        // Captured third and fourth. A single strong mark is insufficient
        // when the other runner has two top-three marks close to 55.
        let third = estimate([50.6529, 53.9173, 54.1151], [7, 3, 3]);
        let fourth = estimate([54.3286, 55.1485, 49.4117], [3, 2, 7]);
        assert!(third > fourth);

        // All three runners here have top-five marks on every axis.
        let second = estimate([51.7424, 51.0072, 48.8768], [2, 5, 5]);
        let third = estimate([49.1183, 52.6605, 50.7552], [5, 3, 4]);
        let fourth = estimate([49.5520, 52.1228, 51.1599], [4, 4, 3]);
        assert!(second > third && third > fourth);
    }

    #[test]
    fn a_balanced_field_can_beat_a_standout_with_two_strong_marks() {
        let first = estimate([54.8811, 55.9772, 62.4892], [4, 5, 3]);
        let second = estimate([76.2235, 54.8330, 60.2339], [1, 6, 5]);
        assert!(first > second);
    }

    #[test]
    fn close_favourites_with_one_weak_mark() {
        // One pair from practice, one from Career. Both runners in the
        // practice pair have a fifth-place mark. Only the first Career
        // runner has a deviation of at least 70.
        let practice = estimate([62.0503, 49.0802, 61.9431], [1, 5, 1]);
        let second = estimate([58.6084, 67.3622, 52.0894], [4, 1, 5]);
        assert!(practice > second);
        let career = estimate([89.3266, 48.1399, 84.5107], [1, 10, 1]);
        let second = estimate([54.9708, 62.1261, 55.7353], [2, 3, 4]);
        assert!(career > second);
    }

    #[test]
    fn improving_a_mark_cannot_reduce_its_contribution() {
        for tick in 0..=10000 {
            let value = tick as f64 / 100.0;
            for standout in [false, true] {
                for place in 1..=6 {
                    let current = contribution(value, place, standout);
                    assert!(contribution(value + 0.01, place, standout) >= current);
                    assert!(current >= contribution(value, place + 1, standout));
                }
            }
        }
    }

    #[test]
    fn one_exceptional_mark_can_outweigh_a_weak_third_mark() {
        // Observed first and second favourites in a 14-runner practice race.
        let first = estimate([62.4607, 77.0823, 36.2202], [1, 1, 14]);
        let second = estimate([57.1749, 54.6486, 64.3891], [4, 4, 1]);
        assert!(first > second);
        assert!(estimate([62.4607, 69.99, 36.2202], [1, 1, 14]) < second);
    }
}
