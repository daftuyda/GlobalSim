//! Prepared, thread-confined races with fresh mutable state for every seed.
use crate::*;

fn initialize_tables() -> Result<(), String> {
    static READY: std::sync::OnceLock<Result<(), String>> = std::sync::OnceLock::new();
    READY.get_or_init(|| {
        course_data::init_courses(load_course_table(COURSE_DATA_JSON)?);
        Ok(())
    }).clone()
}

fn conditions() -> &'static BTreeMap<String, activation_conditions::Condition> {
    static TABLE: std::sync::OnceLock<BTreeMap<String, activation_conditions::Condition>> = std::sync::OnceLock::new();
    TABLE.get_or_init(activation_conditions::build_conditions)
}

/// Reuse immutable request resources while preparing different race rosters.
/// Up to eight exact-content skill tables are retained; each prepared race still
/// owns its setup and creates fresh mutable simulation state for every seed.
pub struct RacePreparer {
    parser: json::RequestParser,
    skills: Vec<(Value, Rc<SkillTable>)>,
}

impl Default for RacePreparer {
    fn default() -> Self {
        Self { parser: json::RequestParser::with_capacity(8), skills: Vec::new() }
    }
}

impl RacePreparer {
    pub fn new() -> Self { Self::default() }

    pub fn prepare(&mut self, input: &str) -> Result<PreparedRace, String> {
        initialize_tables()?;
        let request = self.parser.parse(input)?;
        let raw = match request.get("skillData") {
            Some(data) => data,
            None => bundled_skills()?,
        };
        let table = match self.skills.iter().rposition(|(old, _)| old.bitwise_eq(raw)) {
            Some(index) => self.skills.remove(index).1,
            None => Rc::new(skills_for(&request)?),
        };
        // Adopt an equivalent parsed subtree too, so its next exact-text hit
        // uses shared identity after a whitespace or object-key-order change.
        if self.skills.len() == 8 { self.skills.remove(0); }
        self.skills.push((raw.clone(), table.clone()));
        PreparedRace::prepare(request, Some(table))
    }
}

/// Immutable race preparation plus reusable roster facts. Create one on each
/// calling thread. The handle cannot be sent between threads or shared by them.
pub struct PreparedRace {
    spec: RaceSpec,
    skills: Rc<SkillTable>,
    initialization: Option<retail_initialization::PreparedInitialization>,
    retail_sections: bool,
    retail_runtime: bool,
    world_geometry: Option<Rc<retail_geometry::CourseGeometry>>,
    startup_pass: bool,
    retain_all_frames: bool,
    gate_perm: Option<Vec<usize>>,
    signature: Option<Value>,
    roster: Option<PreparedRoster>,
}

impl PreparedRace {
    /// Prepare a conventional JSON request. Only the seed changes between runs.
    /// Preparation cost is separate from per-seed simulation cost.
    pub fn new(input: &str) -> Result<Self, String> {
        initialize_tables()?;
        Self::prepare(json::parse(input)?, None)
    }

    /// Prepare a parsed request. `skills`, when given, must be the decoded
    /// table of the request's `skillData` (or of the bundled table).
    pub(crate) fn prepare(input: Value, skills: Option<Rc<SkillTable>>) -> Result<Self, String> {
        let (input, gate_perm) = gate_order(input)?;
        let raw_skills = match input.get("skillData") {
            Some(data) => data,
            None => bundled_skills()?,
        };
        let skills = match skills {
            Some(skills) => skills,
            None => Rc::new(skills_for(&input)?),
        };
        let spec = parse_race_spec(&input)?;
        let course = bundled_courses()?.get(&spec.course_id.to_string())
            .ok_or("Missing retail course")?;
        let retail_runtime = input.get("experimentalRetailRuntime").and_then(Value::as_bool) == Some(true);
        if spec.trace_conserve_power && !retail_runtime {
            return Err("traceConservePower requires experimentalRetailRuntime".into());
        }
        let startup_pass = match input.get("experimentalRetailStartup") {
            None => false,
            Some(value) => value.as_bool().ok_or("experimentalRetailStartup must be a boolean")?,
        };
        if startup_pass && !retail_runtime {
            return Err("experimentalRetailStartup requires the experimental runtime".into());
        }
        let world_geometry = if input.get("experimentalRetailGeometry").and_then(Value::as_bool) == Some(true) {
            if !retail_runtime || spec.experimental_grid {
                return Err("World geometry requires the experimental runtime and standard starting grid".into());
            }
            Some(bundled_geometry(spec.course_id, course_data::get_course(spec.course_id).distance as f32)?)
        } else { None };
        let retail_sections = input.get("experimentalRetailSections").and_then(Value::as_bool) == Some(true);
        let initialization = if input.get("experimentalRetailInitialization").and_then(Value::as_bool) == Some(true)
            || retail_sections || retail_runtime {
            let horses = spec.horses.iter().map(|horse| {
                Ok(json::obj(vec![
                    ("skills", Value::Array(horse.skills.iter().map(|(sid, level, _)| json::obj(vec![
                        ("skill_id", json::num(sid.parse::<f64>().unwrap_or(0.))),
                        ("level", json::num(*level as f64)),
                    ])).collect())),
                    ("base_wisdom", json::num(race_solver_builder::ranked_base_stat(
                        horse.wisdom, horse.mood, horse.team_rank) as f64)),
                    ("running_style", json::num(Strategy::parse_str(&horse.strategy_str)?.base_running_style() as f64)),
                ]))
            }).collect::<Result<Vec<_>, String>>()?;
            Some(retail_initialization::PreparedInitialization::new(&horses, course, raw_skills,
                bundled_parameters()?.get("parameters").ok_or("Missing retail parameters")?)?)
        } else { None };
        Ok(Self { spec, skills, initialization, retail_sections, retail_runtime,
            world_geometry, startup_pass, retain_all_frames: input.get("retainAllFrames").and_then(Value::as_bool) == Some(true),
            gate_perm, signature: input.get("dataSignature").cloned(), roster: None })
    }

    /// Run one independent seed with every mutable solver, RNG, timer and
    /// activation observer rebuilt. The result owns its complete selected replay.
    pub fn run(&mut self, seed: i64) -> Result<Simulation, String> {
        self.run_value(seed, true).map(|value| Simulation { value })
    }

    /// `run` as the worker's reply value. Without `capture_frames` the reply
    /// carries no replay frames or frame metadata; every other key is unchanged.
    pub(crate) fn run_value(&mut self, seed: i64, capture_frames: bool) -> Result<Value, String> {
        self.spec.seed = seed;
        let initialization = self.initialization.as_ref().map(|plan| {
            let seed = i32::try_from(seed).map_err(|_| "Retail seed must be a signed 32-bit integer".to_string())?;
            plan.initialize(seed)
        }).transpose()?;
        let mut value = race_solver_builder::with_skills(self.skills.clone(), || run_race(
            &self.spec, conditions(), initialization.as_ref(), self.retail_sections, self.retail_runtime,
            self.world_geometry.clone(), self.startup_pass, self.retain_all_frames, capture_frames, None,
            &mut self.roster))?;
        if let Value::Object(map) = &mut value {
            map.insert("experimentalRetailInitialization".into(), Value::Bool(initialization.is_some()));
            if let Some(signature) = &self.signature { map.insert("dataSignature".into(), signature.clone()); }
        }
        if let Some(perm) = &self.gate_perm { restore_request_order(&mut value, perm); }
        Ok(value)
    }
}

/// Owned output. Frame views borrow this result and remain valid until it drops.
pub struct Simulation { value: Value }

impl Simulation {
    pub fn frames(&self) -> &crate::ReplayFrames {
        match self.value.get("frames") {
            Some(Value::ReplayFrames(frames)) => frames,
            _ => unreachable!("Prepared runs always retain numeric replay storage"),
        }
    }

    pub fn write_json(&self, destination: &mut String) {
        json::to_string_into(&self.value, destination);
    }

    /// Consume the result, replacing both caller-owned buffers with its binary
    /// replay packet and JSON metadata. Existing capacity can be reused.
    pub fn into_binary(mut self, metadata: &mut String, packet: &mut Vec<u8>) {
        binary_replay::encode(&mut self.value, metadata, packet);
    }
}

#[cfg(test)]
mod preparation_tests {
    use super::*;
    const INPUT: &str = include_str!("../examples/v77-race.jsonl");

    fn packet(race: &mut PreparedRace, seed: i64) -> Vec<u8> {
        let (mut metadata, mut wire) = (String::new(), Vec::new());
        race.run(seed).unwrap().into_binary(&mut metadata, &mut wire);
        wire
    }

    #[test]
    fn preparation_context_reuses_only_equal_skill_content() {
        let mut context = RacePreparer::new();
        let first = context.prepare(INPUT).unwrap();
        let spaced = INPUT.replacen("\"rarity\":", "\"rarity\": ", 1);
        let equal = context.prepare(&spaced).unwrap();
        assert!(Rc::ptr_eq(&first.skills, &equal.skills));
        let mut input = json::parse(INPUT).unwrap();
        let Value::Object(root) = &mut input else { panic!() };
        let Value::Object(skills) = root.get_mut("skillData").unwrap() else { panic!() };
        let Value::Object(skill) = skills.values_mut().next().unwrap() else { panic!() };
        skill.insert("wisdomCheck".into(), json::num(1.));
        // The caller's unchanged dataSignature must never permit stale reuse.
        let changed = context.prepare(&json::to_string(&input)).unwrap();
        assert!(!Rc::ptr_eq(&first.skills, &changed.skills));
        assert!(Rc::ptr_eq(&first.skills, &equal.skills));
        let restored = context.prepare(INPUT).unwrap();
        assert!(!Rc::ptr_eq(&changed.skills, &restored.skills));
        assert!(Rc::ptr_eq(&first.skills, &restored.skills));
        assert!(first.skills.len() == restored.skills.len());
    }

    #[test]
    fn prepared_context_races_keep_state_independent_through_errors_and_switches() {
        let mut context = RacePreparer::new();
        let mut first = context.prepare(INPUT).unwrap();
        let mut reference = PreparedRace::new(INPUT).unwrap();
        let expected = packet(&mut reference, 100003);
        assert_eq!(packet(&mut first, 100003), expected);
        assert!(context.prepare("{").is_err());
        assert!(context.prepare("{\"skillData\":null}").is_err());
        let mut value = json::parse(INPUT).unwrap();
        let Value::Object(root) = &mut value else { panic!() };
        root.insert("seed".into(), json::num(7919.));
        root.insert("groundCondition".into(), Value::String("SOFT".into()));
        let other_input = json::to_string(&value);
        let mut second = context.prepare(&other_input).unwrap();
        let mut independent = PreparedRace::new(&other_input).unwrap();
        assert_eq!(packet(&mut second, 7919), packet(&mut independent, 7919));
        assert_eq!(packet(&mut first, 100003), expected);
        let mut restored = context.prepare(INPUT).unwrap();
        assert_eq!(packet(&mut restored, 100003), expected);
        assert_eq!(packet(&mut first, 100003), expected);
    }
    #[test]
    fn preparation_context_eight_table_lru_keeps_held_races_and_evicts_oldest() {
        let mut context = RacePreparer::new();
        let mut inputs = Vec::new();
        let mut races = Vec::new();
        for index in 0..9 {
            let mut input = json::parse(INPUT).unwrap();
            let Value::Object(root) = &mut input else { panic!() };
            let Value::Object(skills) = root.get_mut("skillData").unwrap() else { panic!() };
            let Value::Object(skill) = skills.values_mut().next().unwrap() else { panic!() };
            skill.insert("wisdomCheck".into(), json::num(10. + index as f64));
            inputs.push(json::to_string(&input));
            if index < 8 { races.push(context.prepare(&inputs[index]).unwrap()); }
        }
        assert_eq!(context.skills.len(), 8);
        let refreshed = context.prepare(&inputs[0]).unwrap();
        assert!(Rc::ptr_eq(&races[0].skills, &refreshed.skills));
        assert!(context.prepare("{").is_err());
        assert!(context.prepare("{\"skillData\":null}").is_err());
        let ninth = context.prepare(&inputs[8]).unwrap();
        assert_eq!(context.skills.len(), 8);
        assert!(!Rc::ptr_eq(&races[0].skills, &ninth.skills));
        let still_held = context.prepare(&inputs[0]).unwrap();
        assert!(Rc::ptr_eq(&races[0].skills, &still_held.skills));
        let evicted = context.prepare(&inputs[1]).unwrap();
        assert!(!Rc::ptr_eq(&races[1].skills, &evicted.skills));
        assert_eq!(context.skills.len(), 8);
    }

}
