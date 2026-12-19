# Skills and conditions

## Data and preparation

[`race_solver_builder.rs`](../src/race_solver_builder.rs) interprets
`data/skill_data.json`, or the request's replacement `skillData`. A skill can
contain alternative detail branches, prerequisites, condition expressions,
effect arrays, activation lottery flags, cooldowns and duration/value usages.
The bundled table combines 1,014 definitions from the installed Global
master on 16 December 2026 with 970 retained definitions for older callers
and other releases. The 1,014 include 238 evolution IDs (rarity 6) and the
six Grand Masters skills. The `popularity` pairs are the Global master stat
and bonus columns. An empty array means a current entry with no bonus.
The historical [v77 example](../examples/v77-race.jsonl) supplies a frozen
730-entry table. Use [global-race.jsonl](../examples/global-race.jsonl) for
a current example.

Refresh a local checkout with
`python tools/update_global_skills.py "path/to/master.mdb"`. The importer
reads the database in read-only mode and prints source and output hashes.
Review the diff before relying on another client revision. It leaves the
historical benchmark table alone.

The parser in [`condition_parser.rs`](../src/condition_parser.rs) builds
expressions; [`activation_conditions.rs`](../src/activation_conditions.rs)
binds named checks. Static filters use course, roster and raw/base-stat facts.
Dynamic checks use current position, cached phase/rank, HP, lane, overtaking,
blocking, competition and skill history. [`region.rs`](../src/region.rs)
represents eligible distance intervals. OR alternatives retain their own
regions and prerequisites rather than sharing one global eligibility flag.

[`activation_sample_policy.rs`](../src/activation_sample_policy.rs) selects
activation locations for sampled conditions. A chosen location still needs
its runtime predicates. Recognizing a condition name does not establish that
all of its game semantics are implemented; inspect that name's handler.

The detailed runtime evaluates `hp_per` as an integer percentage. It stores
the remaining/max HP ratio as float32, multiplies that ratio by 100 in wider
arithmetic, then truncates. For example, `0.71_f32` represents a value just
below 0.71, so its integer percentage is 70. Rounding the product to float32
first would incorrectly make it 71 and delay a `hp_per<=70` activation.

## State across seeds

Prepared races may share immutable condition expressions and decoded definitions.
Each seed receives fresh sampled windows, prerequisite latches, activation
observers and mutable condition state. A stateful precondition is rebuilt even
when its main activation condition is otherwise reusable. Reusing that latch
across seeds can change later races in a persistent worker or Monte Carlo batch.

## Lottery and order

The conventional wisdom probability is `max(.2,1-90/baseWisdom)` for skills
whose definition requests it. At wisdom 900 that is .9. `wisdomChecks:false`
disables those checks for controlled experiments. Retail initialization uses
its own ordered lottery/trigger construction. Random-skill reservations can
override a failed ordinary lottery; the same seed on different paths is not
expected to imply the same sequence.

Retail initialization applies successful gate-delay multipliers to the starting
delay. A later runtime activation of such a skill, including one selected by a
random-skill effect, records the activation without multiplying that delay
again. Conditions requiring a good or bad start therefore retain the original
start classification throughout the race.

The final-corner random trigger searches backwards for a corner numbered 4 or
higher whose start is within the last 1000 m. If none qualifies, it has no
activation window and consumes no random draw. This preserves the shared
random sequence for later initialization and race decisions.

Runtime processing expires effects, evaluates armed/pending skills, checks
cooldowns and prerequisites, then applies activations according to priority
and field order. A skill ID, a detail branch, an additional activation and an
individual recipient are different identities. The output records each where
supported. Per-runner activation history feeds subsequent prerequisites,
recovery counts, green-tag counts and overtake-related additional activations.

A one-time final-straight condition is eligible only on the entry tick after
the final corner. A later rank change inside its distance window cannot make
it eligible again. A cornerless course does not produce this entry event.

Continuous rank-band conditions latch the history accumulated from 5 seconds
onwards. The rank pass records the preceding rank before publishing the new
order; skill checks read that stored history. Leaving the band breaks the
condition permanently once the departure reaches that history update.

## Favourites

Long Shot (200301 and 200302) checks popularity rank four or lower in
the betting order, including fourth. Skill 200321 checks rank one.
Skills 200291 and 200292 require the same base strategy as the favourite,
including the Nige and Oonige pairing. The two branches of 104901211
and 202441 apply a 30% lottery to the top three and 60% to the rest.
These checks use pre-race popularity throughout the race.

Use the observed `popularity` when replaying a race. For missing ranks,
[the estimator](../src/popularity.rs) follows the three paddock scores
described in [t-snow's analysis](https://note.com/t_snow/n/n1ebe8a1446e1).
It adjusts speed, stamina and power for eligible skill bonuses, mood and
aptitudes. It then compares each runner with the field using guts and
wisdom. The estimate counts a learned skill before its race lottery.

For the paddock, a matching distance or running style can qualify a
skill that requires both in the race. We observed the same pattern
for track type and going. GlobalSim checks for a match among the known
pre-race terms in a branch. It checks the precondition separately.
In the race, the activation check still requires every term in a branch.
The [replay checks](ACCURACY.md#estimating-popularity) describe the
remaining mark differences.

By default the paddock and the race use the same going. For a Practice
setup where the going is still undecided in the paddock, set
`paddockGroundKnown` to `false` and give `groundCondition` its final
value. The estimate treats the going term as unmatched. Other qualifying
terms such as dirt still apply. This option neither draws a condition nor
changes weather, race-day skill tests or the supplied popularity ranks.

The paddock estimate checks `post_number` against the individual gate
(`gateIndex + 1`). The race itself groups gates into at most eight posts.
For example, gate 6 in an 18-runner field contributes to the estimate for
Outer Post Proficiency. It belongs to post 3 at race time, so that skill
cannot activate there. G1 Averseness is excluded from the estimate
on other grades. In the practice captures, including a learned dirt-grade
bonus in the paddock scores improved agreement even on other tracks.
Race activation still checks `isDirtGrade`.

On dirt, Solid Steps (202332) and Strong Steps (202331) contribute to
the speed mark even when the runner has less than 1,000 Power. The
paddock uses the flat bonus of 20 or 60. The evolved version (109801211)
uses the same condition pattern and a bonus of 60. At race time these
skills check Power after mood adjustment. They stay inactive below
1,000, give their lower effect at 1,000 and give their higher effect
at 1,200. They do not contribute on turf.

The final ranking rule is inferred from recorded fields. For each of the
three marks, let `x` be the runner's deviation score, centred on 50.

| Condition | Contribution |
|---|---|
| `x >= 55` | `x` |
| `x < 55` and this runner has a mark of at least 70 | `x^0.8` |
| Otherwise | `u^(u - 54)` where `u = max(x, 14.655)` |

For each mark, add 2 for first place, 1 for second, 0.5 for third or
0.2 for fourth or fifth. Multiply the three adjusted values and rank
the products from highest to lowest. Equal scores use gate order. The
lower bound near 14.655 keeps the curve from turning upward at very low
scores. We have little evidence for that tail.

`includePopularity` shows which ranks were estimated and reports the
three component rankings in `estimatedMarkRanks`.
See [validation results and limitations](ACCURACY.md#global-skill-checks).

## Grand Masters and evolutions

Supply every distinct learned skill ID, including the unique, even when it
cannot activate on this track. For the six Grand Masters effects (usage 2)
the multiplier is `1 + 0.01 * min(other learned IDs, 20)`. The triggering
skill itself, duplicated IDs and engine-generated mechanics contribute
nothing to the count. This implements the [reported skill-count
bonus](https://umamusumelabo.com/beginner/grandmasters-ikusei-guide).
See the [validation notes](ACCURACY.md#global-skill-checks) for the counts
observed independently.

| Skill IDs | Type | Base values | At 20 other skills |
|---|---|---|---|
| 210261 / 210262 | Target speed (m/s) | 0.35 / 0.15 | 0.42 / 0.18 |
| 210271 / 210272 | Acceleration (m/s^2) | 0.40 / 0.20 | 0.48 / 0.24 |
| 210281 / 210282 | Target speed (m/s) | 0.35 / 0.15 | 0.42 / 0.18 |

Use the evolved ID in place of the parent skill. The engine runs its own
detail conditions and effects. It does not check training requirements or
evolve a skill automatically. In the Global example, the ninth runner
has two evolutions, including 102602211 with a gate-delay multiplier of
0.4 and a separate effect. `includeSkillEffects` reports each ability.

For 100571 and 900571 (usage 19), a lead gap of at least 20 m adds 1000
master units before level scaling. The threshold and increment come from
`Skill.DistanceDiffTopCoefAscArray` in the bundled parameters. The
medium and long branches use this bonus. Sprint and mile use a fixed
amount. For a level 4 unique, the two values are 0.2675 and 0.3745 m/s.
In the 2,000 m field `gap-3`, uma.moe showed 0.37 and 0.27 for runners
4 and 7 at seed 291400070. For inherited skill 900571, the site showed
0.15 and 0.05 for runners 5 and 8 at seed 291400031. Applying a fixed
high or low value to both runners changed the placements in each case.

## Effect values

Master amounts are converted with their usage and level multiplier; ordinary
fixed effect values use the master's 1/10000 scale. Level curves differ for
target speed, acceleration, stats and other effects. The exact arrays are
`LEVEL_MULTIPLIER_*` in the builder. The reconstructed value converter preserves
separate float32 rounding of the master conversion and level multiplication.

Dynamic usages are not all simple multipliers. Team-stat, fans and career-win
thresholds are prepared in the builder. Raw-stat conditions must not use the
career +400 adjusted stat. Runtime random usages 8/9 use values 0/.02/.04 with
weights 60/30/10; an amount -10000 with these usages is a random 0/2/4% cost,
not automatically a fixed full-HP loss. Usage 14 depends on distinct activated
green-tagged skills. See `apply_activation` for dispatch and operation order.

Late-corner overtake scaling uses the phase and corner flags cached before
movement. A pass recorded after movement therefore belongs to the state at
the start of that tick, including a tick that crosses a phase or corner edge.
The `change_order_up_finalcorner_after` counter also reads the cached
final-corner flag. A pass on the tick entering the final corner is not yet
counted as an overtake after final-corner entry.

Effects include base stats, target speed, current speed, acceleration, HP,
vision, lane preference/movement, rushing-related changes and random skill
activation. A target-speed effect changes the desired speed; a current-speed
effect alters the current-speed receiver. They are not interchangeable.
Stat effects refresh relevant state according to the chosen runtime; some
ordinary-path base arrays were precomputed at construction.

## Recipients and timing

Self, field and selected recipients are dispatched through the field layer,
with team/ally exclusions and target immunity checks where implemented. Target
selection can itself consume RNG before ability-value randomization.
`skillTargetEvents` records selections per ability; additional events can have
a runtime-subset ability index scope rather than the original full array.
The official replay's visual recipient mask represents the first ability's
selected targets. It does not describe the union of all gameplay recipients.

Healer-targeting skills select from the most recent distinct healers in the
history cached after the previous field tick. Healing during the current skill
pass becomes visible to target selection on the next tick. This matters when
a runner heals and activates a healer-targeting debuff in the same pass.

Ordinary distance-scaled durations/cooldowns use the course distance in
kilometres. Special duration usages are evaluated from their runtime inputs,
including remaining HP and leader distance, rather than always using the
nominal base duration. Negative duration is permanent. Expiration removes its
receiver, and cooldown bookkeeping can begin on expiry according to the
branch. Repeated corner windows and second-stage cooldowns are not identical
to a once-per-race flag.

Leader-gap duration scaling uses `min(1.6f, 0.8f + max(0, gap) / 62.5f)`.
The detailed runtime rounds the normalized gap and the resulting coefficient
to float32 before multiplying the distance-scaled base duration. Keeping the
division wider can change the recorded duration at a wire-unit boundary.

Additional activations are applied during the running skill's turn in the
ascending-ID pass, before that detail stops. On its final turn, this includes
bonuses queued on the previous pass and new activations earlier in the current
pass, even if the original effect receiver expired during preparation. The
bonus lasts for the detail's remaining time plus one tick; it does not extend
the original receiver. Activation caps still apply. Activations after that
final ordered turn cannot add another bonus.

Recorded durations and effect lifetimes are separate. The observed server
recording converts a float32 duration to 0.1 ms units using a wider product
followed by truncation; time-zero skill events use the sentinel `-1`.

Ordered float32 modifiers are recalculated from surviving receivers after
expiry. Removing an effect by subtracting its old value from an accumulated
total can round differently. Preserve source order for faithful reproduction.

## Tracing a skill through the engine

1. Find its ID in the bundled or supplied skill table, including every detail.
2. Resolve condition names in `activation_conditions.rs` and sampling policies.
3. Follow `build_skill_data`, value/level conversion and `prepare`.
4. Follow `process_pending_*`, `apply_activation`, recipients and expiry.
5. Run a fixed-input simulation with full frames and inspect detail/target
   events together with positions and HP.

A successful unit test checks the implementation behavior exercised by that
test. Official comparisons cover recorded starts, details, durations and visual
recipients, but cannot observe every gameplay effect value or secondary
recipient. See [accuracy and coverage](ACCURACY.md) for validation scope.

## Order-up extension

Receivers age in PreUpdate. Ability-time usage 4 can extend a running detail
and its surviving abilities by `OrderUpAddAbilityTime*D/1000`, up to
`OrderUpAddAbilityTimeMaxCount` (3) increments. The engine applies the extension after
receiver aging but before running-detail expiry. It must not revive an already
expired main receiver merely because the detail survives. Earlier and newly
added order-up receivers can remain.
