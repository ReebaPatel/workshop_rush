"""Synthetic data generation, cleaning (with data-quality flags) and loading.

Run:  python -m workshop.datagen
Writes into ./data:
  bays.csv, technicians.csv         resources
  requests_raw.csv                  messy booking requests (deliberately contains errors)
  requests_clean.csv                standardised bookings
  data_issues.csv                   every missing / conflicting record that was found
  schedule.csv                      the original, valid day plan
"""
from __future__ import annotations

import os
import random

import pandas as pd

from .core import CLOSE, SLOT_MIN, Problem, PRIORITY_NAME, replan, t2u, u2t, validate

DATA_DIR = os.environ.get("DATA_DIR", "data")
BOOKING_CUTOFF = 36  # online bookings must finish by 17:00 (unit 36); the last hour is kept as buffer

BAYS = [("B1", "general"), ("B2", "general"), ("B3", "general;ev"),
        ("B4", "general;heavy"), ("B5", "general")]
TECHS = [("T1", "general;ev", "08:00", "17:00", 70),
         ("T2", "general", "08:00", "16:00", 55),
         ("T3", "general;heavy", "09:00", "18:00", 75),
         ("T4", "general;ev;heavy", "08:00", "14:00", 90),
         ("T5", "general", "10:00", "18:00", 55)]   # last column: hourly pay in AED (assumption)
# list price per job in AED (assumption)
PRICES = {"Oil change": 250, "Brake service": 900, "Tyre & alignment": 450, "AC repair": 1100,
          "Full service": 1500, "EV battery check": 1800, "EV charging-system repair": 2800,
          "EV software update": 600, "Heavy-vehicle brake service": 3200, "Heavy-vehicle suspension": 4500}
RETAIL_SLA_AED_PER_HOUR = 40
# job name -> (equipment/skill needed, duration in minutes)
JOBS = {
    "Oil change": ("general", 45), "Brake service": ("general", 90),
    "Tyre & alignment": ("general", 60), "AC repair": ("general", 90),
    "Full service": ("general", 120), "EV battery check": ("ev", 120),
    "EV charging-system repair": ("ev", 75), "EV software update": ("ev", 45),
    "Heavy-vehicle brake service": ("heavy", 150), "Heavy-vehicle suspension": ("heavy", 180),
}
CUSTOMERS = ["Ahmed Khan", "Sara Ali", "Omar Farooq", "Layla Hassan", "John Smith", "Maria Garcia",
             "Raj Patel", "Fatima Noor", "Chen Wei", "Elena Petrova", "Yusuf Demir", "Aisha Bello",
             "Tom Becker", "Noor Saleh", "Ivan Novak", "Hana Kim", "Zayed Mansour", "Priya Nair",
             "Carlos Ruiz", "Dina Haddad"]
VEHICLES = {"general": ["Toyota Camry", "Honda Civic", "Nissan Patrol", "Kia Sportage", "Ford Focus"],
            "ev": ["Tesla Model 3", "Tesla Model Y", "Nissan Leaf", "BYD Atto 3", "Hyundai Ioniq 5"],
            "heavy": ["Isuzu Truck", "Volvo FH Truck", "Mercedes Actros", "Hino Bus"]}


def generate(seed: int = 3, n_general: int = 9, n_ev: int = 4, n_heavy: int = 3, out: str = DATA_DIR):
    """Generate a day. If the random day is too full to schedule completely, try the next seed."""
    for attempt in range(50):
        try:
            return _generate(seed + attempt, n_general, n_ev, n_heavy, out)
        except AssertionError:
            continue
    raise RuntimeError("could not generate a schedulable day")


def _generate(seed, n_general, n_ev, n_heavy, out):
    rnd = random.Random(seed)
    os.makedirs(out, exist_ok=True)
    pd.DataFrame(BAYS, columns=["bay_id", "equipment"]).to_csv(f"{out}/bays.csv", index=False)
    pd.DataFrame(TECHS, columns=["tech_id", "skills", "shift_start", "shift_end", "hourly_aed"]).to_csv(
        f"{out}/technicians.csv", index=False)

    rows, i = [], 1
    for eq, n in (("general", n_general), ("ev", n_ev), ("heavy", n_heavy)):
        jobs = [j for j, (e, _) in JOBS.items() if e == eq]
        for _ in range(n):
            job = rnd.choice(jobs)
            dur = JOBS[job][1]
            latest = 32 - dur // SLOT_MIN  # requests end by 16:00, leaving evening room to absorb breakdowns
            prio = rnd.choices([1, 2, 3], weights=[3, 3, 4])[0]
            fleet = prio == 1                      # High priority = commercial fleet contract with SLA penalties
            rows.append({
                "revenue_aed": int(round(PRICES[job] * rnd.uniform(0.9, 1.1), -1)),
                "fleet": fleet,
                "sla_aed_per_hour": rnd.choice([150, 200, 250, 300]) if fleet else RETAIL_SLA_AED_PER_HOUR,
                "visits": rnd.randint(1, 8),
                "flexible": (not fleet) and rnd.random() < 0.3,
                "booking_id": f"BK{i:02d}", "customer": rnd.choice(CUSTOMERS),
                "vehicle": f"{rnd.choice(VEHICLES[eq])} ({rnd.randint(100, 999)}-{rnd.choice('ABCDEFGHJK')}{rnd.choice('ABCDEFGHJK')})", "job": job, "equipment": eq,
                "duration_min": dur,
                "priority": prio,
                "requested_time": u2t(rnd.randint(0, latest)),
            })
            i += 1
    raw = pd.DataFrame(rows)

    # Deliberately dirty records, to demonstrate the data-quality step
    dirty = [
        {"booking_id": "BK90", "customer": "Sam Wilson", "vehicle": "Ford Focus", "job": "Oil change",
         "equipment": "general", "duration_min": None, "priority": 3, "requested_time": "09:30",
         "revenue_aed": None},                                                                              # missing duration + revenue
        {"booking_id": "BK91", "customer": "Lina Aziz", "vehicle": "Honda Civic", "job": "Tyre & alignment",
         "equipment": "general", "duration_min": 50, "priority": 2, "requested_time": "13:10"},            # not on 15-min grid
        {"booking_id": "BK92", "customer": "Mo Salah", "vehicle": "Kia Sportage", "job": "Windscreen polish",
         "equipment": "general", "duration_min": 30, "priority": 3, "requested_time": "11:00"},            # unknown job
        {"booking_id": "BK93", "customer": "Eva Long", "vehicle": "Nissan Leaf", "job": "EV software update",
         "equipment": "ev", "duration_min": 45, "priority": None, "requested_time": "17:45"},              # no priority + past closing
        {"booking_id": "BK01", "customer": "Duplicate Row", "vehicle": "Toyota Camry", "job": "Oil change",
         "equipment": "general", "duration_min": 45, "priority": 3, "requested_time": "08:00"},            # duplicate id
    ]
    first = rows[0]  # one genuine conflict: same vehicle booked twice at the same time
    dirty.append({"booking_id": "BK94", "customer": first["customer"], "vehicle": first["vehicle"], "job": "Oil change",
                  "equipment": "general", "duration_min": 45, "priority": 3, "requested_time": first["requested_time"]})
    for d in dirty:
        if d["booking_id"] != "BK90" and d["job"] in PRICES:
            d.setdefault("revenue_aed", PRICES[d["job"]])
    raw = pd.concat([raw, pd.DataFrame(dirty)], ignore_index=True)
    raw.to_csv(f"{out}/requests_raw.csv", index=False)

    clean, issues = clean_requests(raw)
    clean.to_csv(f"{out}/requests_clean.csv", index=False)
    issues.to_csv(f"{out}/data_issues.csv", index=False)

    prob = _problem_from_frames(pd.read_csv(f"{out}/bays.csv"), pd.read_csv(f"{out}/technicians.csv"), clean)
    sched, info = replan(prob, {b: None for b in prob.bookings}, "balanced", 20)
    assert all(a is not None for a in sched.values()), "initial schedule could not place every booking"
    assert not validate(prob, sched), "initial schedule invalid"
    pd.DataFrame([{"booking_id": b, "bay": a["bay"], "tech": a["tech"], "start": u2t(a["start"]),
                   "end": u2t(a["start"] + prob.bookings[b]["duration"])} for b, a in sched.items()]
                 ).to_csv(f"{out}/schedule.csv", index=False)
    return prob, sched, issues


def clean_requests(raw: pd.DataFrame):
    """Standardise to the 15-minute grid and flag every missing / conflicting record."""
    issues, keep = [], []
    seen = set()
    for _, r in raw.iterrows():
        bid, r = r["booking_id"], r.to_dict()

        def flag(kind, action):
            issues.append({"booking_id": bid, "issue": kind, "action": action})

        if bid in seen:
            flag("duplicate booking id", "dropped duplicate row")
            continue
        seen.add(bid)
        if r["job"] not in JOBS:
            flag(f"unknown job type '{r['job']}'", "dropped - needs manual review")
            continue
        eq, default_min = JOBS[r["job"]]
        r["equipment"] = eq
        if pd.isna(r["duration_min"]):
            flag("missing duration", f"filled with standard {default_min} min for '{r['job']}'")
            r["duration_min"] = default_min
        if int(r["duration_min"]) % SLOT_MIN:
            new = -(-int(r["duration_min"]) // SLOT_MIN) * SLOT_MIN
            flag(f"duration {int(r['duration_min'])} min not on 15-min grid", f"rounded up to {new} min")
            r["duration_min"] = new
        if pd.isna(r["priority"]):
            flag("missing priority", "defaulted to Medium (2)")
            r["priority"] = 2
        if pd.isna(r.get("revenue_aed")):
            flag("missing revenue", f"filled with list price AED {PRICES[r['job']]}")
            r["revenue_aed"] = PRICES[r["job"]]
        fleet = bool(r.get("fleet")) if not pd.isna(r.get("fleet")) else False
        sla = r.get("sla_aed_per_hour")
        sla = (150 if fleet else RETAIL_SLA_AED_PER_HOUR) if pd.isna(sla) else int(sla)
        visits = 1 if pd.isna(r.get("visits")) else int(r["visits"])
        flexible = False if pd.isna(r.get("flexible")) else bool(r["flexible"])
        dur = int(r["duration_min"]) // SLOT_MIN
        req = t2u(r["requested_time"])
        if req + dur > BOOKING_CUTOFF:
            flag("job would finish after the 17:00 booking cut-off", f"requested time moved to {u2t(BOOKING_CUTOFF - dur)}")
            req = BOOKING_CUTOFF - dur
        keep.append({"booking_id": bid, "customer": r["customer"], "vehicle": r["vehicle"], "job": r["job"],
                     "equipment": eq, "duration_min": int(r["duration_min"]), "priority": int(r["priority"]),
                     "requested_time": u2t(req), "revenue_aed": int(r["revenue_aed"]), "fleet": fleet,
                     "sla_aed_per_hour": sla, "visits": visits, "flexible": flexible})
    clean = pd.DataFrame(keep)
    # conflicting records: same vehicle requested at overlapping times
    for v, g in clean.groupby("vehicle"):
        g = g.assign(s=g.requested_time.map(t2u), e=lambda d: d.s + d.duration_min // SLOT_MIN).sort_values("s")
        rows = g.to_dict("records")
        for a, b in zip(rows, rows[1:]):
            if b["s"] < a["e"]:
                issues.append({"booking_id": b["booking_id"], "issue": f"vehicle '{v}' double-booked with {a['booking_id']}",
                               "action": "kept - flagged; the scheduler never overlaps the two jobs"})
    return clean, pd.DataFrame(issues, columns=["booking_id", "issue", "action"])


def _problem_from_frames(bays, techs, bookings) -> Problem:
    return Problem(
        bays={r.bay_id: {"equipment": set(r.equipment.split(";"))} for r in bays.itertuples()},
        techs={r.tech_id: {"skills": set(r.skills.split(";")), "start": t2u(r.shift_start), "end": t2u(r.shift_end),
                           "hourly": float(r.hourly_aed)}
               for r in techs.itertuples()},
        bookings={r.booking_id: {"customer": r.customer, "vehicle": r.vehicle, "job": r.job,
                                 "equipment": r.equipment, "duration": r.duration_min // SLOT_MIN,
                                 "priority": int(r.priority), "requested": t2u(r.requested_time),
                                 "revenue": int(r.revenue_aed), "fleet": bool(r.fleet),
                                 "sla_per_hour": int(r.sla_aed_per_hour), "visits": int(r.visits),
                                 "flexible": bool(r.flexible)}
                  for r in bookings.itertuples()})


def load(data_dir: str = DATA_DIR):
    """Load the problem and the original (valid) schedule from CSV."""
    prob = _problem_from_frames(pd.read_csv(f"{data_dir}/bays.csv"), pd.read_csv(f"{data_dir}/technicians.csv"),
                                pd.read_csv(f"{data_dir}/requests_clean.csv"))
    s = pd.read_csv(f"{data_dir}/schedule.csv")
    sched = {r.booking_id: {"bay": r.bay, "tech": r.tech, "start": t2u(r.start)} for r in s.itertuples()}
    return prob, sched


if __name__ == "__main__":
    prob, sched, issues = generate()
    print(f"Generated {len(prob.bookings)} bookings, {len(prob.bays)} bays, {len(prob.techs)} technicians.")
    print(f"Data-quality issues flagged: {len(issues)}")
    print(issues.to_string(index=False))
