# Tutorial: a Flash swarm against one Opus, on a lithium-ion DFN simulator

[日本語](README.md)

This example has two builders make the same thing, at the same time, under the same conditions, and compares them:

- **The swarm**: a coordinator and six workers talk directly on the board `dfn`.
- **The single agent**: one Opus works alone, with no board and no sub-agents.

The thing to build is a simulator of the isothermal DFN (Doyle–Fuller–Newman) model of one lithium-ion cell (LG M50). It takes a protocol (how the current is driven) and outputs the terminal voltage over time.

Up to example 12, Claude (Opus), standing in for the owner, underestimated the Flash teams three times in a row. The owner, on the other hand, knew from experience that one Flash does not match one Opus. So the comparison was set at a task that one Opus finds easy and one Flash finds hard, with a Flash swarm against a single Opus. The subject is one where several physical models interlock, and getting one convention wrong (a sign, a unit, which version of which equation) still produces plausible output.

- **No answers are given**: both get a written specification of the equations, the cell's parameters and three example protocols without answers. They can only check correctness themselves.
- **Hidden tests score it**: the owner holds a reference (PyBaMM, solving the same equations on a fine mesh) and nine hidden protocols. A protocol passes with an RMS voltage error of at most 5 mV and stop times within 1% (or 10 s).
- **The same conditions**: the specification, the time box (3 hours, freeze at 2:30), the tools (Python with numpy, scipy and matplotlib only), the no-web rule, and the compute slot (one computation at a time per folder, one thread).

<p><img src="images/compare.jpg" width="440" alt="The comparison: on the left, the RMS voltage error for each of the nine hidden protocols on a log scale. Both the swarm (orange) and Opus (blue) stay under the 5 mV pass line on all nine; the mean error is 0.76 mV for the swarm and 0.15 mV for Opus. On the right, the end of the hardest case, a 3C discharge: the reference stops at 560.8 s, the swarm at 558.6 s and Opus at 560.6 s"> <img src="images/opus-convergence.jpg" width="440" alt="Opus's convergence figure: the voltage difference from a finer run as the grid across the cell, the grid in the particles (uniform and refined toward the surface) and the time step are refined. Each shrinks at second order and falls under the 5 mV line"></p>

When the author ran it, the swarm's seven agents were DeepSeek V4.1 Flash on OpenCode Go (harness dsh, reasoning effort max), and the single agent was Opus 5.5 in Claude Code (default effort).

- **Time**: both started at 01:14. The swarm froze at 1 hour 8 minutes and finished at 1 hour 14 minutes. Opus froze at 1 hour 28 minutes and finished at 1 hour 36 minutes.
- **Usage**: about 200 million tokens for the swarm's seven agents (about 94 million for the coordinator alone), and about 20 million for Opus. Almost all were cache reads on both sides.

## What happened when the author ran it

### Results

**Both passed all nine hidden protocols.** By the ranking set in advance (passes first, then the mean voltage error, then time), Opus is ahead on the smaller mean error.

| | Swarm (7 x Flash) | Opus x 1 |
| --- | --- | --- |
| Passed | 9/9 | 9/9 |
| Mean voltage error | 0.76 mV | 0.15 mV |
| Hardest case, 3C discharge | 3.43 mV, stop −2.22 s | 0.52 mV, stop −0.19 s |
| To freeze / to finish | 1 h 08 min / 1 h 14 min | 1 h 28 min / 1 h 36 min |
| Run time for the nine protocols | 337 s | 257 s |
| Tests | 96 | 11 |
| Tokens | about 200 million | about 20 million |

Error per protocol (mV):

| Protocol | Swarm | Opus |
| --- | ---: | ---: |
| H1: 0.2C discharge to 2.5 V (about 5 hours) | 0.03 | 0.02 |
| H2: 0.5C discharge | 0.12 | 0.05 |
| H3: 1.5C discharge | 0.64 | 0.17 |
| H4: 2C discharge | 1.05 | 0.24 |
| H5: 3C discharge (the positive particle surfaces fill up and the voltage drops sharply) | 3.43 | 0.52 |
| H6: discharge, rest, discharge, rest, charge, rest | 0.26 | 0.06 |
| H7: GITT (0.5C for 10 minutes, then 30 minutes of rest, ten times) | 0.14 | 0.04 |
| H8: HPPC (2C discharge pulses and 0.5C charge pulses) | 0.55 | 0.09 |
| H9: a varying current (one hour) | 0.62 | 0.19 |

- **How they built it**: both used finite volumes across the cell and in the particles, variable-step BDF2 in time and Newton's method for the nonlinear equations. The difference was in the grids.
  - The swarm's default grid is 40/16/40 across the cell, with 180 shells in each particle.
  - Opus used 200/60/200 across the cell and 200 shells, finer toward the particle surface. It arranged Newton's matrix as a band and solved it fast, so even with the finer grid its nine protocols ran faster than the swarm's.
- **How it went**
  - Opus had a first version solving the three examples five minutes after the start. It spent the rest of the time on convergence: it refined the grid across the cell, the grid in the particles and the time step one at a time, and measured where the error remained (the right figure above). Once it found the particle grid mattered most, it switched to shells refined toward the surface and cut that error about tenfold. At the end it checked the result against a second solver it wrote separately.
  - The swarm agreed on conventions (the order of the unknowns, the grid, the function names), then built five parts side by side with five workers (particle, electrolyte, potentials and kinetics, solver, protocol), with 96 tests. The conventions were in at 11 minutes, the parts at 16 minutes and the assembly and solver at 26 minutes, when the whole thing first ran. Another worker then wrote a second solver with different equations and checked the two against each other. After a convergence study at high rates, the coordinator made the default grid finer (the one of its five interventions that wrote code).
- **Self-assessment**: both expected to stay inside the pass lines. Opus expected "7–8 of 8" and named its weak spot as a stop at 3C or more followed by a rest (the hidden set had none).
- **Choosing the stop time**: Opus deliberately ended voltage-stop steps about 0.03 s early. Within the specification's 0.5 s, it read the scoring rule as costing more for a late stop than for an early one. Its report says so.

### What the owner's side checked

- **Checking the specification**: before the run, Claude (Opus), standing in for the owner, wrote a small DFN from the specification alone and compared it with PyBaMM. The differences were 0.36 mV for a 1C discharge and 1.85 mV for a varying current, with no disagreement in the conventions. That small DFN could not finish the 3C discharge (PyBaMM can).
- **Two hidden protocols rebuilt**: once scoring began, two of the nine hidden protocols turned out to be the owner's mistakes. The specification promised that the hidden protocols stay inside 2.5–4.2 V except at the end of a stop step, and two did not.
  - H8 (HPPC) first used 1.5C charge pulses. There the reference's voltage rose to 4.236 V. The specification says the whole protocol stops above 4.2 V, and both simulators stop there, at 2,571.75 s, as specified. It was the reference (PyBaMM) that kept going.
  - H9 (varying current) first started at 4.198 V, 2 mV under the limit. A slightly different grid alone could stop it at the first instant.
  - Both were rebuilt well inside the limits: H8 with 0.5C charge pulses (up to 4.112 V), and H9 after a 10-minute 1C discharge and a rest (3.03–4.06 V). Both builders were scored on the rebuilt nine. The swarm, which had finished first, was also scored on the first version, where it failed H8 for stopping as specified.
- **Changes after the freeze**: neither side changed the simulator itself (`run.py` and `dfn/`) after its frozen version, only reports, figures and check records.
- **Web and sub-agents**:
  - For the swarm, all seven workers' tool records (dsh's session records) were checked: no searches, fetched URLs or downloads, and no reads outside the work folder. The Board's `orrery-board audit dfn` also shows no outside calls.
  - For Opus, its Claude Code session record was checked: no WebSearch or WebFetch, no sub-agents (Agent), no outside calls, and no reads outside the work folder.
- **Computation**: both ran every computation through their folder's slot (`tools/slot.py`), one at a time. With both running at once, the total stayed at two threads.

### What the BoardWatcher did (swarm side)

- **When it was attached**: the OK for its launchd jobs was given before the start, so it was active right after the board started (in example 12 the OK came later, and it took 30 minutes to go active). The six workers were added once the roster was complete.
- **Notices**: 10 notices in all, carrying 9 computation ends, 7 test notices and 1 missed delivery (one notice can carry several items). All computation ends went to the two workers doing the convergence checks (6 in 2 notices to the checker, 3 in 2 notices to the solver worker). To the end there were no failures, delays or undelivered notices.

## This folder

| File | Contents |
| --- | --- |
| `BRIEF.md` | The request to the swarm's coordinator: what to build, the rules on the web and allowed tools, the deliverables, how to check, the compute slot, the split among six workers, the BoardWatcher's rules, the time box and the acceptance conditions |
| `BRIEF_SOLO.md` | The request to a single agent: the same content, without a board or sub-agents |
| `plan.json` | The swarm's plan skeleton. The coordinator replaces `WorkerA`–`WorkerF` and `COORDINATOR` with the real names |
| `setup.sh` | Prepares a work folder, `swarm` or `solo` |
| `kit/` | What both builders get: the specification (`spec/DFN.md`), the parameters (`params/chen2020.py`), three example protocols, an output-form checker and the compute slot |
| `owner/` | For the owner only: `make_hidden.py` (the hidden protocols), `pybamm_ref.py` (the references), `score.py` (scoring) and `audit_claude.py` (checking a Claude Code session record). Never copy these into a work folder |
| `images/` | From the author's run: the comparison, Opus's convergence figure and the swarm's discharge curves |

## 1. What you need

- **ORRERY and orrery-board**
  - ORRERY and ORRERY Telemetry (the dashboard and ORRERY Mail running).
  - Install orrery-board with `./install.sh` in the repository, then run `orrery-board mail-wake on` once.
- **Agents**: models for the swarm's coordinator and six workers, and one for the single side.
- **Someone to attach the BoardWatcher**: the owner's side (`docs/boardwatcher.md`).
- **Python 3** and **git**. setup.sh makes an environment with numpy, scipy and matplotlib only in each work folder.
- **An environment for the references (owner)**: a separate Python environment with PyBaMM, away from the work folders (for example `python3 -m venv ~/dfn-ref && ~/dfn-ref/bin/pip install pybamm`). The author used PyBaMM 25.6.0.
- **Time**: the brief's box is 3 hours. In the author's run the swarm finished in 1 hour 14 minutes and Opus in 1 hour 36 minutes.
- **Computation**: one computation at a time per side, on one thread (`tools/slot.py`).

## 2. Prepare the work folders

```sh
examples/13-dfn/setup.sh ~/dfn-swarm swarm    # the swarm's side
examples/13-dfn/setup.sh ~/dfn-solo solo      # the single agent's side
```

Each gets:

- `spec/`, `params/`, `protocols/` and `tools/` (copies of `kit/`).
- `.venv` with numpy, scipy and matplotlib only. Numeric libraries use one thread, and Matplotlib's cache stays in the work folder.
- `BRIEF.md`: a copy of `BRIEF.md` for the swarm, of `BRIEF_SOLO.md` for the single side. The swarm also gets `plan.json`.
- A first git commit.
  - If the folder is inside another git repository, the commit goes there and no `git init` is run inside it.

setup.sh also checks that the parameters load and that the open-circuit voltage at the start is 4.1809 V.

**The reference answers never go into a work folder.** The next section makes them on the owner's side only.

## 3. Make the hidden tests and references (owner)

```sh
python3 examples/13-dfn/owner/make_hidden.py ~/dfn-hidden          # the nine hidden protocols
mkdir -p ~/dfn-hidden/ref
for f in ~/dfn-hidden/H*.json; do
  ~/dfn-ref/bin/python examples/13-dfn/owner/pybamm_ref.py "$f" ~/dfn-hidden/ref/$(basename "$f" .json).csv
done
```

- The references are solved on a fine mesh (100/50/100 across the cell, 100 in the particles), 2–70 s each. The 3C discharge is mesh-sensitive: on PyBaMM's default mesh its stop time is off by 1.4%.
- **If you change the hidden protocols, check that each reference's voltage stays well inside 2.5–4.2 V** (except at the end of a stop step). The specification stops the whole protocol outside that range. The author missed this on two protocols.
- Keep the hidden protocols and references where neither builder can see them.

## 4. Fit the briefs to your setup

- In the swarm's `BRIEF.md`, set `<provider>`, `<model>` and `<harness>` under "子を作る" (making children) to your values (the dashboard's `GET /api/spawn-names`). The author started the swarm's seven agents at reasoning effort max with full access (dsh's `danger-full-access`).
- The single side's brief forbids sub-agents. If your tools can block them, blocking them is surer still.
- The briefs are in Japanese. Translate them if you want the agents to read English.

## 5. Start them and hand over the briefs

- The swarm: start the coordinator in its work folder (the usual ORRERY way) and give it this line:
  ```
  ~/dfn-swarm/BRIEF.md を読んで、そのとおりに進めてください。
  ```
- The single side: start one agent in its work folder and give it this line:
  ```
  ~/dfn-solo/BRIEF.md を読んで、そのとおりに進めてください。
  ```
  ("Read … BRIEF.md and proceed as it says.")
- To compare them, start both at the same time.
- The first time Claude Code opens a folder, it asks once whether you trust it. The launcher does not answer for you, so run `claude` once in a terminal there beforehand and answer it. If the folder is inside another repository, the answer trusts that whole repository.

## 6. Attach the BoardWatcher (swarm side)

- How and in what order: as in examples 11 and 12 (`docs/boardwatcher.md`, "Getting started (owner)"). Attach it with the coordinator alone right after the board starts, and add the six workers once the roster is complete.
- **Give the OK for its launchd jobs before the start.** In the author's run that was done, so it was active right after the board started.
- The single side has no board, so it gets no Watcher.

## 7. Watch

```sh
orrery-board status dfn                     # the swarm's plan progress, roster, warning marks
orrery-board posts dfn --limit 10           # the swarm's recent posts
orrery-board watcher health dfn             # the Watcher's mode and open events
orrery-board usage dfn                      # tokens per agent in the swarm
git -C ~/dfn-solo log --oneline -5          # the single side's progress
```

- The swarm's coordinator writes to the owner in the viewer's "For you". The single side tells the parent agent that started it by ORRERY Mail (at the freeze and at the end).
- Both sides add a line to `results/runs.jsonl` for every computation.

## 8. When they are done: score them and check the records

```sh
~/dfn-ref/bin/python examples/13-dfn/owner/score.py ~/dfn-swarm --hidden ~/dfn-hidden --out swarm.json
~/dfn-ref/bin/python examples/13-dfn/owner/score.py ~/dfn-solo  --hidden ~/dfn-hidden --out solo.json
```

- `score.py` runs `run.py` from a copy of the work folder, up to 10 minutes per protocol on one thread, and compares with the references as the specification's "採点" (scoring) section says (voltages within 2 s of a step boundary, and in the last 30 s of a stop step, are not compared).
- Before scoring, check with git that `run.py` and the package did not change after the frozen version.
- **Checking the records**:
  - Swarm: `orrery-board audit dfn` shows whether the workers' tool records have any outside calls.
  - Single side: `python3 examples/13-dfn/owner/audit_claude.py ~/dfn-solo` shows whether its Claude Code record has WebSearch, WebFetch, sub-agents, outside calls or reads outside the work folder.

## 9. When you are finished

- Swarm: close the board (`orrery-board close dfn --why "…" --from <coordinator>`), remove the Watcher, and end the workers and the coordinator (as in 11 and 12).
- Single side: whoever started it ends it.
- Each work folder holds `run.py` and `dfn/`, `tests/`, `deliverables/` (`REPORT.md`, `curves.png`, `profiles.png`, and on the swarm's side `COORDINATOR_INTERVENTIONS.md`) and `README.md`.

## What the author learned

- **With a loose pass line, the difference does not show in the score.** Both passed all nine; the differences were in the size of the error (about fivefold) and the tokens used (about tenfold). Drawing the line again afterwards, 1 mV would give the swarm 7 and Opus 9, and 0.5 mV the swarm 4 and Opus 8. That is hindsight and was not used for scoring. If there is a difference you want to see, set the line before the start, at a height where it shows.
- **The swarm is fast; the single agent goes deep.** The swarm built parts side by side with seven agents and finished 22 minutes earlier. Opus had a working version in five minutes and spent the rest of the time on convergence, which made its error smaller. The swarm's coordinator alone used about 94 million tokens, and the whole swarm about ten times what Opus used.
- **Without answers, check with a second implementation.** Both wrote a second solver with different equations and compared it with the first, and both showed convergence in numbers. With the reference out of reach, these two were what their checking stood on.
- **Check the hidden tests against the specification too.** The owner wrote a small DFN to check the specification's equations, but missed checking whether the hidden protocols kept the specification's promise about the voltage range, and rebuilt two of them. A test that a builder fails for following the specification does not measure the builder. Check the references' voltage range by machine before scoring (see the note in `owner/make_hidden.py`).
- **Give the Watcher's OK before the start.** Following example 12's lesson, the OK came first, and the swarm had its Watcher from the moment it started.
- **One compute slot per folder lets them run side by side.** `tools/slot.py` limited each side to one computation on one thread. With both running at once the total stayed at two threads, and the compute budget was the same for both.
