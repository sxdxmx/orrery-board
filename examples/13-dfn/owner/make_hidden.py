#!/usr/bin/env python3
"""Write the nine hidden protocols the author scored with (owner side; keep them away from the teams).

    python3 owner/make_hidden.py <folder>        # writes <folder>/H1_cc_0p2C.json … H9_drive.json

Every protocol starts from the specification's initial state. Only the five constant-current discharges end on a
voltage stop; the others stay well inside 2.5–4.2 V in the reference (check this again if you change them: the
specification promises it, and a protocol that crosses a limit stops early in a correct simulator).
"""
import json, sys
from pathlib import Path
import numpy as np

def protocols():
    P = {
        "H1_cc_0p2C": {"steps": [{"type": "current", "current_A": 1.0, "duration_s": 20000, "stop_voltage_V": 2.5}]},
        "H2_cc_0p5C": {"steps": [{"type": "current", "current_A": 2.5, "duration_s": 8000, "stop_voltage_V": 2.5}]},
        "H3_cc_1p5C": {"steps": [{"type": "current", "current_A": 7.5, "duration_s": 3000, "stop_voltage_V": 2.5}]},
        "H4_cc_2C": {"steps": [{"type": "current", "current_A": 10.0, "duration_s": 2400, "stop_voltage_V": 2.5}]},
        "H5_cc_3C": {"steps": [{"type": "current", "current_A": 15.0, "duration_s": 1500, "stop_voltage_V": 2.5}]},
        "H6_rest_charge": {"steps": [
            {"type": "current", "current_A": 5.0, "duration_s": 1800}, {"type": "rest", "duration_s": 3600},
            {"type": "current", "current_A": 5.0, "duration_s": 1500}, {"type": "rest", "duration_s": 3600},
            {"type": "current", "current_A": -2.5, "duration_s": 3600}, {"type": "rest", "duration_s": 1800}]},
        "H7_gitt": {"steps": [x for _ in range(10) for x in (
            {"type": "current", "current_A": 2.5, "duration_s": 600}, {"type": "rest", "duration_s": 1800})]},
        # HPPC: the charge pulse is 0.5C. (The author's first version used 1.5C, which passes 4.2 V in the reference.)
        "H8_hppc": {"steps": [x for _ in range(4) for x in (
            {"type": "current", "current_A": 5.0, "duration_s": 720}, {"type": "rest", "duration_s": 1800},
            {"type": "current", "current_A": 10.0, "duration_s": 10}, {"type": "rest", "duration_s": 40},
            {"type": "current", "current_A": -2.5, "duration_s": 10}, {"type": "rest", "duration_s": 40})]},
    }
    # A drive-like profile, after 10 minutes at 1C and a rest, so that it does not start next to 4.2 V.
    rng = np.random.default_rng(20261229)
    t = np.arange(0, 3601, 10.0)
    I = 3.5 + 4.0 * np.sin(2 * np.pi * t / 600) + 3.0 * np.sin(2 * np.pi * t / 97 + 1.0) + rng.normal(0, 2.0, t.size)
    I = np.clip(np.round(I, 2), -5.0, 12.0)
    P["H9_drive"] = {"steps": [{"type": "current", "current_A": 5.0, "duration_s": 600}, {"type": "rest", "duration_s": 300},
                               {"type": "profile", "points": [[float(a), float(b)] for a, b in zip(t, I)]}]}
    return P

if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "hidden"); out.mkdir(parents=True, exist_ok=True)
    for name, p in protocols().items():
        (out / f"{name}.json").write_text(json.dumps(p))
    print(f"wrote {len(protocols())} protocols to {out}")
