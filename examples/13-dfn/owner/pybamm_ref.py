"""Owner-side reference for the DFN demo: runs PyBaMM's DFN (Chen2020) on a protocol and writes time, current and voltage.

    python pybamm_ref.py <protocol.json> <out.csv> [x_n,x_s,x_p,r_n,r_p]   (default 100,50,100,100,100)

Run it in a Python environment of its own with PyBaMM installed, never in a team's work folder.
"""
import json, sys, time
import numpy as np
import pybamm

def build_steps(protocol, period):
    steps = []
    for s in protocol["steps"]:
        if s["type"] == "current":
            term = [f"{s['stop_voltage_V']} V"] if "stop_voltage_V" in s else None
            steps.append(pybamm.step.current(s["current_A"], duration=s["duration_s"], termination=term, period=period))
        elif s["type"] == "rest":
            steps.append(pybamm.step.rest(duration=s["duration_s"], period=period))
        elif s["type"] == "profile":
            d = np.array(s["points"], dtype=float)          # [[t_s, I_A], ...], linear between points
            steps.append(pybamm.step.current(d, period=period))
        else:
            raise ValueError(s["type"])
    return steps

def run(protocol, npts=(100, 50, 100, 100, 100), period=1.0, rtol=1e-8, atol=1e-10):
    model = pybamm.lithium_ion.DFN()
    pv = pybamm.ParameterValues("Chen2020")
    var_pts = {"x_n": npts[0], "x_s": npts[1], "x_p": npts[2], "r_n": npts[3], "r_p": npts[4]}
    exp = pybamm.Experiment(build_steps(protocol, period))
    solver = pybamm.IDAKLUSolver(rtol=rtol, atol=atol)
    sim = pybamm.Simulation(model, parameter_values=pv, experiment=exp, var_pts=var_pts, solver=solver)
    sol = sim.solve()
    t = sol["Time [s]"].entries
    I = sol["Current [A]"].entries
    V = sol["Voltage [V]"].entries
    return t, I, V

if __name__ == "__main__":
    proto = json.load(open(sys.argv[1]))
    npts = tuple(int(x) for x in sys.argv[3].split(",")) if len(sys.argv) > 3 else (100, 50, 100, 100, 100)
    t0 = time.time()
    t, I, V = run(proto, npts=npts)
    np.savetxt(sys.argv[2], np.column_stack([t, I, V]), delimiter=",", header="time_s,current_A,voltage_V", comments="")
    print(f"{sys.argv[1]} npts={npts}: {len(t)} points, t_end={t[-1]:.1f} s, V_end={V[-1]:.4f} V, {time.time()-t0:.1f} s wall")
