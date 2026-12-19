"""Refresh Global race definitions from an installed read-only master.mdb."""
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUNDLED = ROOT / "data/skill_data.json"


def project(row, curves):
    details = []
    for d in (1, 2):
        condition = row[f"condition_{d}"]
        # Special Week 100101111 has an unused second slot with literal "0".
        if not condition or condition == "0":
            continue
        effects = []
        for slot in (1, 2, 3):
            idx = f"_{d}_{slot}"
            kind = row["ability_type" + idx]
            if not kind:
                continue
            effect = dict(type=kind, target=row["target_type" + idx],
                          targetValue=row["target_value" + idx],
                          additionalActivate=row["additional_activate_type" + idx],
                          valueUsage=row["ability_value_usage" + idx],
                          modifier=row["float_ability_value" + idx])
            if kind in curves:
                effect["levelModifiers"] = [curves[kind].get(n, 1.0) for n in range(1, 11)]
            effects.append(effect)
        details.append(dict(condition=condition, precondition=row[f"precondition_{d}"] or "",
                            baseDuration=row[f"float_ability_time_{d}"],
                            durationUsage=row[f"ability_time_usage_{d}"],
                            cooldown=row[f"float_cooldown_time_{d}"], effects=effects))
    result = dict(rarity=row["rarity"], wisdomCheck=row["activate_lot"], priority=row["priority"],
                  tags=[int(t) for t in str(row["tag_id"]).split("/") if t.isdigit()],
                  alternatives=details, isGeneralSkill=bool(row["is_general_skill"]))
    if not details:
        if row["skill_category"] != 101 or row["ability_type_1_1"] not in (501, 502, 503):
            raise ValueError(f"Missing race definition for {row['id']}")
        result["raceInactive"] = True
    result["popularity"] = [[row[f"popularity_add_param_{i}"], row[f"popularity_add_value_{i}"]]
                            for i in (1, 2) if row[f"popularity_add_param_{i}"]]
    return result


def refresh(master, dest):
    if master.resolve() == dest.resolve() or dest.suffix != ".json":
        raise ValueError("Choose a separate JSON destination")
    db = sqlite3.connect(master.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        db.execute("BEGIN")
        curves = {}
        for r in db.execute("SELECT * FROM skill_level_value"):
            curves.setdefault(r["ability_type"], {})[r["level"]] = r["float_ability_value_coef"] / 10000
        current = {str(r["id"]): project(r, curves) for r in db.execute("SELECT * FROM skill_data ORDER BY id")}
    finally:
        db.close()
    if not all(str(i) in current for i in (210261, 210262, 210271, 210272, 210281, 210282, 100101111)):
        raise ValueError("The master predates Grand Masters")
    table = json.loads((dest if dest.is_file() else BUNDLED).read_bytes())
    # The queue uses the presence of these master columns to distinguish a
    # current Global definition from a retained, out-of-snapshot definition.
    for key in table.keys() - current.keys():
        table[key].pop("popularity", None)
    table.update(current)
    encoded = json.dumps(table, separators=(",", ":"), sort_keys=True).encode() + b"\n"
    if not dest.is_file() or dest.read_bytes() != encoded:
        dest.write_bytes(encoded)
    print(f"{len(current)} Global skills including {sum(v['rarity']==6 for v in current.values())} evolutions")
    print(f"{len(table) - len(current)} additional definitions retained")
    print("Master SHA256", hashlib.sha256(master.read_bytes()).hexdigest())
    print("Table SHA256", hashlib.sha256(dest.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("master", type=Path)
    parser.add_argument("--dest", type=Path, default=BUNDLED)
    args = parser.parse_args()
    refresh(args.master, args.dest)
