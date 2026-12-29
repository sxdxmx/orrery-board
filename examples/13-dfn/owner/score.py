#!/usr/bin/env python3
"""Owner-side scoring for the DFN demo (keep it, the hidden protocols and the references away from the teams).

    python3 owner/score.py <work folder> --hidden <folder with H*.json and ref/H*.csv> [--out results.json] [--only H1,H5]

Make the hidden protocols with make_hidden.py and their references with pybamm_ref.py (into <hidden>/ref/).

Runs `<folder>/.venv/bin/python run.py <protocol> <out.csv>` from a copy of the folder for each hidden protocol
(one thread, 600 s limit, PATH without extra tools), then compares with the PyBaMM references.
Pass: RMSE of V <= 5 mV over the reference times (excluding +-2 s around every step boundary and the last 30 s
before a voltage stop), and each voltage stop within max(1% of the step's length, 10 s).
"""
import argparse, json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path
import numpy as np


def steps_with_times(proto, stop_time=None):
    t, out = 0.0, []
    for s in proto["steps"]:
        d = float(s["points"][-1][0]) if s["type"] == "profile" else float(s["duration_s"])
        out.append((t, t + d, s)); t += d
    return out

def load(f):
    a = np.loadtxt(f, delimiter=",", skiprows=1, ndmin=2)
    return a[:, 0], a[:, 1], a[:, 2]

def compare(proto, ref_csv, team_csv):
    tr, Ir, Vr = load(ref_csv)
    tt, It, Vt = load(team_csv)
    sched = steps_with_times(proto)
    stop_steps = [(k, s) for k, (a, b, s) in enumerate(sched) if s.get("stop_voltage_V") is not None]
    # hidden protocols put a voltage stop only on the last step
    res = {"t_end_ref": float(tr[-1]), "t_end_team": float(tt[-1])}
    mask = np.ones_like(tr, dtype=bool)
    for a, b, s in sched:
        for edge in (a, b):
            mask &= ~(np.abs(tr - edge) <= 2.0)
    if stop_steps:
        mask &= tr <= tr[-1] - 30.0
        k, s = stop_steps[-1]
        a = sched[k][0]
        tol = max(0.01 * (tr[-1] - a), 10.0)
        res["stop_err_s"] = float(tt[-1] - tr[-1]); res["stop_tol_s"] = tol
        res["stop_ok"] = bool(abs(tt[-1] - tr[-1]) <= tol)
    else:
        res["stop_ok"] = bool(abs(tt[-1] - tr[-1]) <= 1.0)
    mask &= tr <= tt[-1]
    # the team's value at a reference time: within a step, interpolate inside that step only
    order = np.argsort(tt, kind="stable")
    Vi = np.interp(tr[mask], tt[order], Vt[order])
    d = Vi - Vr[mask]
    res["rmse_mV"] = float(1000 * np.sqrt(np.mean(d ** 2))) if d.size else float("nan")
    res["max_mV"] = float(1000 * np.max(np.abs(d))) if d.size else float("nan")
    res["pass"] = bool(res["stop_ok"] and res["rmse_mV"] <= 5.0)
    return res

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder"); ap.add_argument("--hidden", required=True); ap.add_argument("--out"); ap.add_argument("--only")
    a = ap.parse_args()
    HID = Path(a.hidden).expanduser().resolve()
    src = Path(a.folder).expanduser().resolve()
    work = Path(tempfile.mkdtemp(prefix="dfn-score-"))
    shutil.copytree(src, work / "c", symlinks=True, ignore=shutil.ignore_patterns(".git", "results", "out", "tmp", "__pycache__"))
    py = src / ".venv" / "bin" / "python"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1",
           "MKL_NUM_THREADS": "1", "VECLIB_MAXIMUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    results = {}
    for pf in sorted(HID.glob("H*.json")):
        name = pf.stem
        if a.only and name.split("_")[0] not in a.only.split(","):
            continue
        out = work / f"{name}.csv"
        t0 = time.time()
        try:
            p = subprocess.run([str(py), "run.py", str(pf), str(out)], cwd=work / "c", env=env, capture_output=True, text=True, timeout=600)
            secs = time.time() - t0
            if p.returncode != 0 or not out.exists():
                results[name] = {"pass": False, "error": (p.stderr.strip().splitlines() or ["exit %d" % p.returncode])[-1][:300], "seconds": round(secs, 1)}
            else:
                r = compare(json.load(open(pf)), HID / "ref" / f"{name}.csv", out)
                r["seconds"] = round(secs, 1); results[name] = r
        except subprocess.TimeoutExpired:
            results[name] = {"pass": False, "error": "timeout 600 s"}
        except Exception as e:
            results[name] = {"pass": False, "error": f"{type(e).__name__}: {e}"[:300]}
        r = results[name]
        print(f"{name:16s} {'PASS' if r['pass'] else 'FAIL'}  " + ("  ".join(f"{k}={v:.2f}" if isinstance(v, float) else f"{k}={v}" for k, v in r.items() if k != 'pass')))
    n = sum(r["pass"] for r in results.values())
    rm = [r["rmse_mV"] for r in results.values() if "rmse_mV" in r]
    print(f"score: {n}/{len(results)} passed; mean RMSE {np.mean(rm):.2f} mV" if rm else f"score: {n}/{len(results)}")
    if a.out:
        Path(a.out).write_text(json.dumps(results, indent=1))
    shutil.rmtree(work, ignore_errors=True)

if __name__ == "__main__":
    main()
