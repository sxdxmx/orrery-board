# Tutorial: a snowflake (dendrite) demo

[日本語](README.md)

A coordinator and three workers talk directly on the board `snowflake` to write a phase-field model of dendritic solidification from scratch in NumPy, grow snowflakes with it, and finish with checked numbers and a film-like movie. The subject is about as easy as [grayscott](../01-grayscott/README.en.md), which leaves room to watch three workers split the work, a worker handed over part-way, and acceptance by numbers.

<p><img src="images/movie-frame.jpg" width="400" alt="A frame of the movie: a fern-like snowflake with six main arms and side branches glowing like ice on a navy background"> <img src="images/morphology.jpg" width="420" alt="The morphology map: three crystals computed with the same model under different conditions (close to a hexagonal plate, a sectored plate, a stellar fern), with their parameters"></p>

When the author tried it, the coordinator and the workers were all OpenCode Go models (DeepSeek V4.1 Flash): a team of OpenCode only. The first solver worker ran DeepSeek V4 Pro and was replaced by a Flash one, on the owner's call, about 30 minutes in. It was finished in about 2 hours 20 minutes, using about 8 % of the OpenCode Go monthly allowance.

- The workers wrote all the code. The coordinator stepped in twice (the solver handover the owner asked for, and one line of pytest settings) and wrote no solver, rendering or checking code.
- The board carried 51 posts, 39 of them between workers. 20 tests passed.
- All nine checks met their targets:
  - the sum of T − Kφ under zero-flux walls: relative change 4.3 × 10⁻¹⁴
  - grid anisotropy (δ = 0, radius 40 cells): fourth Fourier component 0.00089
  - turning θ0 by 15° turns the main arms by 15.000°
  - the six main arms' spacing: 59.5–61.0°
  - tip speed: 0.055 % change over the last third of growth, and 8.8 % between Δx and Δx/2
- The full runs used a 1024 × 1024 grid at about 45 ms a step on one CPU core; the three for the movie took about 29 minutes together. The movie runs 57.7 seconds (1920 × 1080, 30 fps), and the hero still is 4K.

## This folder

| File | What |
| --- | --- |
| `BRIEF.md` | The request to the coordinator, down to the physical model, the movie, how the three workers split the work, the rules for stepping in and the acceptance checks; handing it over starts everything |
| `plan.json` | The plan skeleton; the coordinator replaces `WorkerA`, `WorkerB`, `WorkerC` and `COORDINATOR` with real names |
| `setup.sh` | Prepares the work folder |
| `images/` | A frame of the movie and the morphology map from the author's run |

## 1. What you need

- ORRERY and ORRERY Telemetry (the dashboard and ORRERY Mail running), and orrery-board (`./install.sh` in the repository, then `orrery-board mail-wake on` once).
- One agent as the coordinator, **preferably one that can schedule recurring tasks**, such as Claude Code (CronCreate) or Antigravity (its schedule). Without that, the brief tells it to go round while it is awake instead.
- Models for three workers: anything ORRERY can start as a child, a local model or Claude or Codex.
- Python 3 and ffmpeg (with libx264). Everything runs on the CPU, up to three long runs at a time (one core each).
- Time: the brief allows 12 hours; the author's run took about 2 hours 20 minutes.

## 2. Prepare the work folder

```sh
examples/04-snowflake/setup.sh            # makes ~/snowflake (give another folder as the argument)
```

It makes `.venv` (numpy, scipy, matplotlib, pillow and pytest, numeric libraries on one thread), `BRIEF.md`, `plan.json` and `.gitignore`, and a first git commit. The work folder is its own git repository, so a child can commit without writing outside its folder.

## 3. Fit BRIEF.md to your setup

- In "実行役を作る" (making the workers), set `<provider>`, `<model>` and `<harness>` to what you use to start a child (the dashboard's `GET /api/spawn-names` lists them).
- With a connection that has usage limits, fit the stopping points in "使用量" (usage: 85 % of a 5-hour window, 60 % of a weekly one) to yours.
- Change the number of runs at a time (three) or the time allowed (12 hours) if needed.
- The brief is in Japanese; translate it if you want the agents to read English.

## 4. Start the coordinator and ask it

Start the coordinator in the work folder (the way ORRERY starts an agent) and give it this one line:

```
~/snowflake/BRIEF.md を読んで、そのとおりに進めてください。
```

("Read ~/snowflake/BRIEF.md and go ahead as it says.") The coordinator starts the board (`orrery-board init`), makes the three workers and puts them on the roster (`add`), puts in the plan (`plan apply`) and sets up its rounds. From there the three workers work it out on the board.

## 5. Watch

```sh
orrery-board serve                       # open http://127.0.0.1:8797/
orrery-board status snowflake            # plan progress, roster, warnings
orrery-board posts snowflake --limit 10  # recent posts
orrery-board runs snowflake              # runs going and runs finished
```

What the coordinator sends the owner (when it starts, when a big decision is needed, when it is done) shows under "For you" in the viewer.

## 6. When it is done

- The work folder's `deliverables/` holds the movie (`snowflake.mp4`), the best still (`hero.png`), the checks (`validation.png`, `validation.json`), the morphology map (`morphology.png`, `morphology.json`), the report (`REPORT.md`) and the record of interventions (`INTERVENTIONS.md`). The work folder's `README.md` says how to make the runs, figures and movie again.
- The coordinator stops its rounds and sends the owner [done]. To keep the board as a record: `orrery-board close snowflake --why "the demo is done" --from <coordinator>`.

## What the author's run showed

- The three first agreed on the grid, the units, what a snapshot npz holds and the orientation conventions, in `snow/interface.md`. The checking worker never imported the solver: it measured everything from the npz files alone.
- Handing the solver over took `orrery-board brief` and `handover`. The first solver worker left a note: "the main arms sit every 60° as they should, but the valleys between the arms are deeper in some directions (looks like the grid)". Its successor rewrote the anisotropy terms and the valleys came out even.
- Grid anisotropy missed its target on the coarse grid (Δx = 0.03, an interface thinner than one cell; fourth component 0.064) and passed once refined to Δx = 0.015. The report said so, including the miss.
- The report did not dress up its numbers. It said on its own that the glow (aura) is styling rather than the temperature field itself, that frames were blended in between to make the movie smooth, and that the three shapes are not compared at the same time.
- Small captions could not be read even at 1080p, and a crystal that looked like a hexagonal plate when shown small had notched faces in the computed field. This BRIEF.md now asks for captions readable at that size and for naming shapes from the computed field.
- The author's work folder sat inside another git repository, so children allowed to write only in that folder asked for permission to write outside it at every commit. `setup.sh` makes the work folder its own repository, so that does not happen.
- With a brief of the same form, the Kármán vortex street example ([05](../05-karman/README.en.md)) took about 24 hours. How easy the subject is (a sturdy standard model, acceptance you can put in numbers) shapes both the time and the result.
