#!/usr/bin/env python3
"""Check the form of a simulator's output against its protocol (not the values).

    python3 tools/check_output.py <protocol.json> <out.csv>

Checks: the header, numbers only, time from 0 and never decreasing, at least one row every 10 s of
simulated time, the current column following the protocol, voltages inside 2.5–4.2 V (with 1 mV slack).
"""
import csv, json, math, sys

def schedule(proto):
    """(start, end, kind, value) for each step, with end = start + nominal duration (a stop may end it earlier)."""
    out, t = [], 0.0
    for s in proto["steps"]:
        if s["type"] == "profile":
            d = float(s["points"][-1][0])
        else:
            d = float(s["duration_s"])
        out.append((t, t + d, s))
        t += d
    return out

def expected_current(step, tau):
    if step["type"] == "rest":
        return 0.0
    if step["type"] == "current":
        return float(step["current_A"])
    pts = step["points"]
    for (t0, i0), (t1, i1) in zip(pts, pts[1:]):
        if t0 <= tau <= t1:
            return i0 + (i1 - i0) * (tau - t0) / (t1 - t0) if t1 > t0 else i1
    return float(pts[-1][1])

def main():
    proto = json.load(open(sys.argv[1]))
    rows = list(csv.reader(open(sys.argv[2])))
    problems = []
    if not rows or [h.strip() for h in rows[0]] != ["time_s", "current_A", "voltage_V"]:
        problems.append("the first line must be: time_s,current_A,voltage_V")
    data = []
    for k, r in enumerate(rows[1:], start=2):
        try:
            t, i, v = (float(x) for x in r)
            if not all(map(math.isfinite, (t, i, v))):
                raise ValueError
            data.append((t, i, v))
        except ValueError:
            problems.append(f"line {k}: not three finite numbers")
            break
    if data:
        if abs(data[0][0]) > 1e-9:
            problems.append("time must start at 0")
        for (t0, _, _), (t1, _, _) in zip(data, data[1:]):
            if t1 < t0 - 1e-9:
                problems.append(f"time goes back at t={t1}"); break
            if t1 - t0 > 10.0 + 1e-6:
                problems.append(f"gap of {t1 - t0:.1f} s after t={t0} (at most 10 s)"); break
        if any(v < 2.499 or v > 4.201 for _, _, v in data):
            problems.append("a voltage is outside 2.5–4.2 V")
        # the current must follow the protocol (checked away from step boundaries; a step may stop early)
        sched = schedule(proto)
        shift, bad = 0.0, 0
        for t, i, v in data:
            for start, end, st in sched:
                if start + 1.0 < t < end - 1.0:
                    if abs(i - expected_current(st, t - start)) > 1e-3 * max(1.0, abs(i)) and st.get("stop_voltage_V") is None:
                        bad += 1
                    break
        if bad:
            problems.append(f"{bad} rows whose current does not follow the protocol")
    if problems:
        print("FORM NOT OK:"); [print("  -", p) for p in problems]; sys.exit(1)
    print(f"form OK: {len(data)} rows, t_end = {data[-1][0]:.1f} s, V_end = {data[-1][2]:.4f} V")

if __name__ == "__main__":
    main()
