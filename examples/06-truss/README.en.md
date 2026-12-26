# Tutorial: a steel truss bridge that collapses (3D elastoplastic FEM)

[日本語](README.md)

A coordinator and four workers talk directly on the board `truss` and write a 3D nonlinear elastoplastic FEM from scratch with NumPy and SciPy. They compute a steel truss bridge going past its peak load and collapsing, check the code against theory, and finish with a movie made like a film.

The subject is as hard as examples 03 and 05. Besides the split among four workers, it shows a remake after the team first reported "done": the first version had not reached a collapse.

<p><img src="images/movie-frame.jpg" width="440" alt="A frame of the movie: a 3D steel truss bridge on a dark background, its middle sagging 3 m, the members with large plastic strain glowing amber. Top left: support reaction 6.91 MN, peak plastic strain 30.75 %, 153 of 275 elements yielded; bottom right: the support reaction against the midspan deflection"> <img src="images/validation.jpg" width="440" alt="The validation figure: two linear-elastic checks, Euler buckling, elastoplastic beams, the energy balance of the main run, and a check that the top chord is in compression and the bottom chord in tension"></p>

When the author tried it, the coordinator and the workers were all OpenCode Go models (DeepSeek V4.1 Flash, on the dsh harness).

- **Time**: about 2 h 10 min to the first version and about 1 h 40 min for the remake, about 4 hours in all.
- **Usage**: about 20 % of OpenCode Go's weekly allowance.

## Results of the author's run

- **Structure**: a 40 m Pratt truss (two main trusses, 5 m high, 8 panels) with 177 nodes, 275 elements and 1062 degrees of freedom. Elements are corotational beam-columns; sections are fiber models with yield and isotropic hardening.
- **First version**: arc-length continuation (quasi-static) found the peak load, 10.24 MN, and followed the falling path to a midspan deflection of -0.497 m.
  - Tests and checks passed, but the movie showed a bent bridge, short of the "overall collapse" the brief asked for.
  - The owner asked the coordinator to compare the brief with the deliverables and fill the gap, and the remake began.
- **Remake**: three ways of solving were tried.
  - Implicit dynamics (Newmark-β) shrank its step after the peak and stopped at -0.27 m.
  - Arc-length continuation pushed deeper stalled near -0.77 m. A restart with a looser tolerance left the original path (6.8 MN → 5.1 MN at the same -0.5 m).
  - One worker added explicit dynamics (central differences) and followed the collapse with the load held a little above the peak (10.6 MN). The midspan reached -3.00 m, with a peak equivalent plastic strain of 30.75 %, 153 of 275 elements yielded, and support reactions falling from 10.54 to 6.91 MN. It took 13,073 steps, with no NaN and no inverted element.
- **Step check**: the explicit step was 53 % of the stability limit worked out from the eigenvalues. A run with half the step followed the same course.
- **Energy balance**:
  - 0.672 % for arc-length.
  - For explicit dynamics it grew with the depth of the collapse: 3.99 % at -1.0 m and 7.72 % at -3.0 m.
  - The report does not call this "within 1 %"; it narrows the cause down to how plastic work is summed.
- **Checks against theory**:
  - A linear-elastic cantilever and a 3D frame agree within 0.08 %.
  - Euler buckling agrees within -0.19 % by the Southwell method.
  - The full plastic collapse load of elastoplastic beams comes out +2.96 % (simply supported) and +3.14 % (cantilever), which the report calls a conditional pass.
  - Signs check out: the top chord is in compression (-4.88 MN), the bottom chord in tension (+4.26 MN).
- **Tests and posts**: 139 tests pass. The board had 131 posts by late in the remake: 22 between workers, 51 from workers to the coordinator, and 55 from the coordinator to workers.
- **Coordinator interventions**: 10, with no FEM code. It wrote only a small launcher that starts runs detached, and its own coordination notes.
- **Owner interventions**: two.
  1. After the first [done]: compare the brief with the deliverables and fill the gap (no technical content).
  2. During the remake: a pasted technical review written by another AI (Claude Opus).
     - Switching the movie to the explicit run was the team's own decision, made before the review arrived.
     - From the review came six points:
       - the half-step check
       - the warning that the loosened arc-length path had left the original one
       - drawing the HUD from the support reactions
       - extending the run to -3 m
       - an honest account of the methods
       - restarting the rounds
     - One of the review's guesses was wrong: it suspected rotations were updated by addition, and the team read the code and showed an exponential map.
- **Stopping and what is left out**:
  - The run stops when the midspan reaches -3.0 m (a stop condition).
  - Fracture (element deletion) was not required and is not modelled. Near the end, strains are past what real steel would survive.
- **Movie**: 1920 × 1080, 30 fps, 40 s.

## This folder

| File | Contents |
| --- | --- |
| `BRIEF.md` | The brief for the coordinator: physical model, movie, the four workers' split, how to intervene, and acceptance. Hand it over and the work starts |
| `plan.json` | A plan skeleton. The coordinator replaces `WorkerA` to `WorkerD` and `COORDINATOR` with the real names |
| `setup.sh` | Prepares the work folder |
| `images/` | A frame of the author's movie and the validation figure |

## 1. What you need

- ORRERY and ORRERY Telemetry (the dashboard and ORRERY Mail running), and orrery-board (`./install.sh` in this repository, then `orrery-board mail-wake on` once).
- An agent as the coordinator, **preferably one that can schedule itself** (Claude Code's CronCreate, dsh's schedules and the like). If it cannot, the brief tells it to go round while it is awake instead.
- Models for four workers: anything ORRERY can start as a child, local models, Claude or Codex alike.
- Python 3 and ffmpeg (with libx264). Everything runs on the CPU, at most two long runs at a time. PyVista (VTK) draws the 3D steel.
- Time. The brief allows 16 hours; the author's run took about 4.

## 2. Prepare the work folder

```sh
examples/06-truss/setup.sh            # makes ~/truss-collapse (give another folder as an argument)
```

It makes the following, with a first git commit:

- `.venv` (numpy, scipy, matplotlib, pillow, pytest and pyvista; numeric libraries on one thread each, Matplotlib's cache inside the work folder)
- `BRIEF.md`, `plan.json` and `.gitignore`

The work folder is its own git repository, so children commit without writing outside their folder.

## 3. Fit BRIEF.md to your setup

- In "子を作る" (making the children), set `<provider>`, `<model>` and `<harness>` to the values you use for children (the dashboard's `GET /api/spawn-names` lists them).
- If a connection has usage limits, adjust where the "使用量" (usage) section stops work (85 % of a 5-hour window, 60 % of a weekly one).
- Change the number of runs at a time (2) or the time allowed (16 hours) if you like.
- The brief is in Japanese; translate it if you want the agents to read English.

## 4. Start the coordinator and hand it the brief

Start the coordinator in the work folder (the usual ORRERY way) and give it this line:

```
~/truss-collapse/BRIEF.md を読んで、そのとおりに進めてください。
```

The coordinator starts the board (`orrery-board init`), makes four workers and puts them on the roster (`add`), applies the plan (`plan apply`) and schedules its rounds. A sandbox that writes only inside the work folder (dsh, for one) asks once, at `init`, for permission to write outside it.

From then on the four workers talk it over on the board.

## 5. Watch

```sh
orrery-board serve                   # open http://127.0.0.1:8797/
orrery-board status truss            # plan progress, roster, warnings
orrery-board posts truss --limit 10  # recent posts
orrery-board runs truss              # runs going on, and runs finished
```

The coordinator's posts for the owner (when it starts, when a decision is needed, when it is done) show under "For you" in the viewer.

## 6. When it is done

- The work folder's `deliverables/` holds the following; the work folder's `README.md` says how to rebuild the runs, figures and movie.
  - the movie (`truss_collapse.mp4`) and the hero frame (`hero.png`)
  - the checks (`validation.png`, `validation.json`) and the report (`REPORT.md`)
  - the intervention log (`COORDINATOR_INTERVENTIONS.md`)
- **Compare the brief with the deliverables**: tests passing is not the same as reaching what the brief asked for (here, an "overall collapse"). In the author's run, this is where the remake came from.
- The coordinator stops its rounds once a round lists nothing and every task is done, and sends the owner a [done]; the viewer shows a green "finished".
- To keep the board as a record: `orrery-board close truss --why "the demo is finished" --from <coordinator>`.

## What the author's run showed

- **The first version stopped short of a collapse**
  - Arc-length continuation followed the path past the peak cleanly, but stalled deep in it.
  - It reached a deflection of 1/81 of the span, which did not look like a collapse on screen.
  - What worked in the remake was holding the load a little above the peak and following the fall with explicit dynamics.
  - This BRIEF.md adds what the remake taught:
    - that explicit dynamics may be used, with a margin on the step and a half-step check
    - drawing the HUD from the support reactions
    - the stop condition, and how to report when fracture is left out
- **A looser tolerance changed the path**: restarted with a looser tolerance, arc-length continuation landed on another branch. When joining paths, check that the values agree at the same point.
- **Runs vanished at the end of a turn**
  - Under dsh, runs of about 8 minutes started with `nohup … &` vanished silently at the end of a turn, three times.
  - The coordinator wrote a small launcher that starts a run in a session of its own.
  - That is why orrery-board now has `launch`, which this BRIEF.md uses.
- **Starting the board**: `init` run inside dsh's sandbox could not write the registry and left an unusable board folder. Today's `init` leaves nothing behind and says what to do; BRIEF.md says to run it with permission.
- **A member that worked in silence**: one worker posted once in 60 posts while it worked, and the coordinator could not tell whether it was alive. With four workers, short progress posts are worth making a rule.
- **Where the load goes**: a version that loaded the middles of the floor beams lost its floor beams first (fully plastic before the truss). The report gives this as the reason for loading the bottom-chord nodes directly, the usual idealisation for a truss.
- **Movie size**: written at CRF 16, the movie came out at 185 MB. BRIEF.md now suggests 100 MB or less.
