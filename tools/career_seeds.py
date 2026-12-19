"""Infer a replay-only career RNG seed from four unmodified gate delays.

This is an offline diagnostic for old HorseACT exports. The worker never sees
recorded delays. Keep the run with the export's seed as the primary result.
"""

import bisect
from dataclasses import dataclass
from functools import cache
import json
from pathlib import Path
import struct


M = (1 << 31) - 1
MAX_OFFSET = 512
ANCHORS = 4
_FLOAT = struct.Struct("<f")


@dataclass(frozen=True)
class Recovery:
    seed: int
    first_draw: int
    anchor_gates: tuple[int, ...]


def _single(value):
    return _FLOAT.unpack(_FLOAT.pack(value))[0]


@cache
def _start_data():
    data = Path(__file__).resolve().parents[1] / "data"
    skills = json.loads((data / "skill_data.json").read_bytes())
    # Avoid any skill capable of changing the start, even if it might have
    # failed its wisdom check. Its delay remains available for validation.
    modifiers = {sid for sid, skill in skills.items() for alt in skill["alternatives"]
                 for effect in alt["effects"] if effect["type"] == 10 and effect["target"] == 1}
    parameters = json.loads((data / "global_parameters.json").read_bytes())["parameters"]
    return modifiers, _single(parameters["startDelayMax"])


def _interval(delay, maximum):
    # A .NET double is rounded to single both before and after the multiply.
    # Find every possible integer draw mapping to this exact float.
    def sample(draw):
        return _single(_single(draw * (1.0 / M)) * maximum)

    draws = range(M)
    return range(bisect.bisect_left(draws, delay, key=sample),
                 bisect.bisect_right(draws, delay, key=sample))


def _stream(seed, length, correction=None):
    # Same subtractive generator as src/retail_random.rs. With a correction
    # tuple, compute the affine stream for one of the four first-pass cases.
    state = [0] * 56
    previous = state[55] = 161803398 - seed
    current = 1
    for i in range(1, 55):
        state[21 * i % 55] = current
        previous, current = current, (previous - current) % M
    for turn in range(4):
        for i in range(1, 56):
            diff = state[i] - state[1 + (i + 30) % 55]
            if correction is None:
                if diff > M:
                    diff -= 1 << 32
                elif diff < -M - 1:
                    diff += 1 << 32
                state[i] = diff + M if diff < 0 else diff
            else:
                if turn == 0 and i in (24, 55):
                    diff += correction[int(i == 55)]
                state[i] = diff % M
    for k in range(length):
        i = 1 + k % 55
        diff = state[i] - state[1 + (k + 21) % 55]
        if diff == M:
            diff -= 1
        state[i] = diff + M if diff < 0 else diff
        yield state[i]


@cache
def _basis():
    # Before normalization only slot 55 can be negative. In the first mix
    # it is subtracted at slot 24 and updated at slot 55. Signed i32 wrapping
    # can change the result at those two slots by -2 and +2 modulo M.
    length = MAX_OFFSET + 18
    curves = [list(_stream(0, length, (a, b))) for a in (0, -2) for b in (0, 2)]
    slope = [(y - x) % M for x, y in zip(curves[0], _stream(1, length), strict=True)]
    inverse = [pow(x, -1, M) if x else 0 for x in slope]
    return curves, slope, inverse


def recover_seed(race, starts):
    """Return one unambiguous seed magnitude and draw offset, or no recovery."""
    horses = race["horses"]
    if not race.get("singleMode") or not ANCHORS < len(horses) <= 18 or len(starts) != len(horses):
        return None
    order = sorted(range(len(horses)), key=lambda i: horses[i]["gateIndex"])
    if [horses[i]["gateIndex"] for i in order] != list(range(len(horses))):
        return None
    modifiers, maximum = _start_data()
    gates = tuple(gate for gate, i in enumerate(order)
                  if not any(str(s["skillId"]) in modifiers for s in horses[i]["skills"]))[:ANCHORS]
    if len(gates) != ANCHORS:
        return None
    limits = {g: _interval(starts[order[g]], maximum) for g in gates}
    if not all(limits.values()):
        return None
    first, second, *rest = sorted(gates, key=lambda g: len(limits[g]))
    curves, slope, inverse = _basis()
    candidates = set()
    for offset in range(MAX_OFFSET + 1):
        i, j = offset + first, offset + second
        for base in curves:
            for draw in limits[first]:
                seed = (draw - base[i]) * inverse[i] % M
                if (base[j] + seed * slope[j]) % M not in limits[second]:
                    continue
                if any((base[offset + g] + seed * slope[offset + g]) % M not in limits[g]
                       for g in rest):
                    continue
                # Check the real signed generator, including both endpoints
                # of the magnitude range. Never select by race outcome.
                for magnitude in (seed,) if seed else (0, M):
                    actual = list(_stream(magnitude, offset + len(horses)))
                    if all(actual[offset + g] in limits[g] for g in gates):
                        candidates.add((magnitude, offset))
    if len(candidates) != 1:
        return None
    seed, offset = candidates.pop()
    if seed == min(abs(race["seed"]), M):
        return None
    return Recovery(seed, offset, gates)
