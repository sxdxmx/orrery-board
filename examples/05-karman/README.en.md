# Tutorial: a Kármán vortex street demo

[日本語](README.md)

A coordinator and two workers talk directly on the board `karman` to write a 2D incompressible Navier–Stokes solver from scratch on the CPU, compute the Kármán vortex street behind a cylinder, check it against experiments and a benchmark, and finish with a vertical movie for social timelines and a loop. It is a harder subject than [blackhole](../03-blackhole/README.en.md), and a record of a run that did not meet every target. It also keeps the story of a bug hidden behind passing numbers, which the workers had to find without being told where it was. The coordinator (見廻役 in the brief, "the one who goes round") may step in when the workers are stuck, and records every time it does.

<p><img src="images/movie-frame.jpg" width="420" alt="A frame of the movie: indigo and ink dye rolling up alternately behind a black cylinder on an off-white background"> <img src="images/validation.jpg" width="420" alt="The checks: drag and lift over time, St against Re, grid convergence, the Re = 40 recirculation, the DFG benchmark and the mass conservation residual"></p>

When the author tried it, the coordinator was Antigravity (Gemini) and the workers were two of ORRERY's local models (Qwen on Strata, through dsh); it took about 24 hours (the brief allowed 16, and the coordinator extended it). The two workers wrote all the code, and the coordinator wrote none. The board carried 76 posts when the report was written (58 from the workers, 18 from the coordinator), and 72 tests passed.

- 9 of the 16 checks met their targets.
  - Met: the Re = 40 recirculation length of 2.12–2.18 D (target 2.1–2.4), no shedding at Re = 40, a mean Re = 100 drag of 1.35–1.37 (target 1.3–1.4), a DFG 2D-2 maximum lift of 1.006 (reference 0.99–1.01), and mass conservation.
  - Missed: a DFG 2D-2 maximum drag of 3.79 (17 % above the reference 3.22–3.24), a Re = 100 St 5–7 % below Williamson & Brown's 0.1647, a Re = 40 drag 12–16 % high, and shedding that starts in (50, 54] instead of about 47.
- The movies are a vertical main film (1080 × 1920, 60 fps, 29 seconds, with English and Japanese captions) and a loop (1080 × 1080, 60 fps, 10.5 seconds). The coordinator chose an ink-wash look for them.

## This folder

| File | What |
| --- | --- |
| `BRIEF.md` | The request to the coordinator, down to the physical model, the targets to check against, the movie, the rules for stepping in and the acceptance checks; it now includes what the author's run showed |
| `plan.json` | The plan skeleton; the coordinator replaces `WorkerA`, `WorkerB` and `COORDINATOR` with real names |
| `setup.sh` | Prepares the work folder |
| `images/` | A frame of the movie and the checks from the author's run |

## 1. What you need

- ORRERY and ORRERY Telemetry (the dashboard and ORRERY Mail running), and orrery-board (`./install.sh` in the repository, then `orrery-board mail-wake on` once).
- One agent as the coordinator that **can look at images** (it decides the look and checks the figures), and can tell a wrong formula or a bug and send the work back. **Preferably one that can schedule recurring tasks**, such as Claude Code (CronCreate) or Antigravity (its schedule).
- Models for two workers: anything ORRERY can start as a child, a local model or Claude or Codex.
- Python 3 and ffmpeg (with libx264). Everything runs on the CPU, two long runs at a time (one core each).
- Time: the brief allows 16 hours; the author's run took about 24.

## 2. Prepare the work folder

```sh
examples/05-karman/setup.sh            # makes ~/karman-vortex (give another folder as the argument)
```

It makes `.venv` (numpy, scipy, matplotlib, pillow and pytest, numeric libraries on one thread), `BRIEF.md`, `plan.json` and `.gitignore`, and a first git commit.

## 3. Fit BRIEF.md to your setup

- In "子を作る" (making the children), set `<provider>`, `<model>` and `<harness>` to what you use to start a child (the dashboard's `GET /api/spawn-names` lists them).
- Change the number of runs at a time (two) or the time allowed (16 hours) if needed.
- The brief is in Japanese; translate it if you want the agents to read English.

## 4. Start the coordinator and ask it

Start the coordinator in the work folder (the way ORRERY starts an agent; with Antigravity, for example, `~/.agentstack/bin/agent-start-gemini ~/karman-vortex`) and give it this one line:

```
~/karman-vortex/BRIEF.md を読んで、そのとおりに進めてください。
```

("Read ~/karman-vortex/BRIEF.md and go ahead as it says.") The coordinator starts the board (`orrery-board init`), makes the workers and puts them on the roster (`add`), puts in the plan (`plan apply`) and sets up its rounds. From there the two workers work it out on the board.

## 5. Watch

```sh
orrery-board serve                    # open http://127.0.0.1:8797/
orrery-board status karman            # plan progress, roster, warnings
orrery-board posts karman --limit 10  # recent posts
orrery-board runs karman              # runs going and runs finished
```

What the coordinator sends the owner (when it starts, when a big decision is needed, when it is done) shows under "For you" in the viewer.

## 6. When it is done

- The work folder's `deliverables/` holds the vertical films (`karman_vertical.mp4`, `karman_vertical_ja.mp4`), the loop (`karman_loop.mp4`), the best stills (`hero.png`, `hero_wide.png`), the checks (`validation.png`, `validation.txt`), the report (`REPORT.md`), the record of interventions (`INTERVENTIONS.md`) and drafts of a post (`POST.md`). The work folder's `README.md` has the steps from the runs to the movies and the list of known defects.
- The coordinator stops its rounds and sends the owner [done]. To keep the board as a record: `orrery-board close karman --why "the demo is done" --from <coordinator>`.

## What the author's run showed

- **A bug behind passing numbers.** In the workers' solver, the advection term had the wrong sign in two places (u and v): `advection_terms()` already returned −(u·∇)u, and `step()` subtracted it once more. Drag and St do not depend on which way the flow goes, so they passed anyway. The author and the coordinator had noticed, and on purpose said nothing, to see whether the workers would find it themselves.
- The workers did see the symptoms: a wake almost free of vorticity, and the Re = 40 recirculation sitting upstream. But they put it down to slip at the cylinder's surface and went round in circles for about two hours, until they offered the coordinator a choice between rewriting the boundary treatment and dropping the movie.
- Without saying where to look, the coordinator extended the time and asked them to review everything from scratch, and the owner raised the workers' reasoning effort to the maximum. About an hour later one worker had found the sign by measurement and fixed it; the other confirmed it independently in two ways; and the fix went in with tests that catch it and a check that breaking it on purpose makes them fail. Noticing a symptom and reaching its cause are different things, and a nudge that withheld the answer worked well. The checks in this BRIEF.md now include ones that depend on the flow's direction (the recirculation sits downstream, and vorticity is carried downstream).
- The two checked each other's results with separate scripts and withdrew their own mistakes at once (a wrong transform type in the Poisson solve, an offset when cropping arrays, the window used to estimate St).
- The coordinator's REPORT.md and post drafts, on the other hand, called values that the table of checks marks as missed (the Re = 100 St, the Re = 40 drag) "within range". St moves by more than its ±3 % target with the estimator and the window, so a value means little without saying which method gave it. The acceptance checks now require the numbers to match the table.
- The workers' README carried a ✓ after almost every word, which made it unreadable for people. Running the example command in it gave a benchmark run with the wrong settings (a drag of 821) that still ended with the normal end marker, and they only added a warning rather than fixing it. The acceptance checks now ask for prose people can read and for an example command that reproduces the benchmark.
- Over the long run each worker's conversation was summarized (compacted) more than ten times, and each time leftover end markers and dropped rules became likelier. The coordinator's scheduled rounds and re-wakings kept things moving.
- The coordinator, who could look at images, caught visual problems that had passed the numeric checks (fine stripes in the dye, a greyed background, a start-up drag spike that squashed the rest of the curve).
- The defects that remain (the advection and pressure treatment at the two ends of the domain, and a different pressure condition at inlet and outlet that does not work with the current pair of difference operators) are listed openly in the workers' README. They are the likely cause of the drag and St offsets.
