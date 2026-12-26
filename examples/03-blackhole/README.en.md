# Tutorial: a Kerr black hole demo

[日本語](README.md)

A coordinator and two workers talk directly on the board `blackhole` to write a general-relativistic ray tracer for a spinning (Kerr) black hole from scratch, on the CPU, check it against theory, and finish with a film-like movie. It is a harder subject than [grayscott](../01-grayscott/README.en.md). The coordinator (見廻役 in the brief, "the one who goes round") may step in when the workers are stuck, writing code if it must, and records every time it does.

<p><img src="images/movie-frame.jpg" width="300" alt="A frame of the movie: the black shadow, the glowing accretion disk, and the far side of the disk bent into view below the shadow"> <img src="images/validation.jpg" width="420" alt="The check against theory: shadow radius, the shadow's edge against the analytic critical curve, integration residuals, and the table of checks"></p>

When the author tried it, the coordinator was Antigravity (Gemini) and the workers were two of ORRERY's local models (Qwen on Strata, through dsh); it was finished in about 11 hours. The two workers wrote all the code. The coordinator stepped in once, sending one piece of work back at acceptance, and wrote no code. The workers sent each other 18 posts, and 115 tests passed.

- Rays: the movie's map of 512×512 rays took 14 minutes on one CPU core (3.3 ms a ray). The movie runs 40 seconds (scaled up to 1024×1024, 30 fps).
- Against theory: the a = 0 shadow radius is within 0.58 % of 3√3 M on the pixel grid (0.036 % once the edge is refined by bisection). The a = 0.9 shadow edge lies a median 0.33 px and at most 1.28 px from the analytic critical curve. All 13 checks met their targets, and no ray was left unconverged.

## This folder

| File | What |
| --- | --- |
| `BRIEF.md` | The request to the coordinator, down to the physical model, the movie, the rules for stepping in and the acceptance checks; handing it over starts everything |
| `plan.json` | The plan skeleton; the coordinator replaces `WorkerA`, `WorkerB` and `COORDINATOR` with real names |
| `setup.sh` | Prepares the work folder |
| `images/` | A frame of the movie and the check against theory from the author's run |

## 1. What you need

- ORRERY and ORRERY Telemetry (the dashboard and ORRERY Mail running), and orrery-board (`./install.sh` in the repository, then `orrery-board mail-wake on` once).
- One agent as the coordinator, able to tell a wrong formula or a bug and send the work back. As with grayscott, **preferably one that can schedule recurring tasks (cron)**, such as Claude Code (CronCreate) or Antigravity (its schedule).
- Models for two workers: anything ORRERY can start as a child, a local model or Claude or Codex.
- Python 3 and ffmpeg (with libx264). Everything runs on the CPU, two long runs at a time (one core each).
- Time: the brief allows 16 hours; the author's run took about 11.

## 2. Prepare the work folder

```sh
examples/03-blackhole/setup.sh            # makes ~/black-hole (give another folder as the argument)
```

It makes `.venv` (numpy, scipy, matplotlib, pillow and pytest, numeric libraries on one thread), `BRIEF.md`, `plan.json` and `.gitignore`, and a first git commit.

## 3. Fit BRIEF.md to your setup

- Replace `<provider>`, `<model>` and `<harness>` under "子を作る" (making the children) with what you start children with (the dashboard's `GET /api/spawn-names` lists them).
- If you like, change the number of runs at a time (2) and the time it should take (16 hours).
- The brief is in Japanese; translate it if your agents work better in English.

## 4. Start the coordinator and hand it the brief

Start the coordinator in the work folder, the ORRERY way (for Antigravity, for instance, `~/.agentstack/bin/agent-start-gemini ~/black-hole`), and give it this line:

```
~/black-hole/BRIEF.md を読んで、そのとおりに進めてください。
```

(Read ~/black-hole/BRIEF.md and follow it.) The coordinator starts the board (`orrery-board init`), makes the workers and puts them on the roster (`add`), puts in the plan (`plan apply`) and sets up its rounds. From there the two workers carry on, talking it over on the board.

## 5. Watch

```sh
orrery-board serve                      # open http://127.0.0.1:8797/
orrery-board status blackhole           # plan progress, the roster, warnings
orrery-board posts blackhole --limit 10 # recent posts
orrery-board runs blackhole             # the runs going and the finished ones
```

The coordinator's messages to the owner (at the start, for a big decision, at the end) show under "For you" in the viewer.

## 6. When it is done

- The work folder's `deliverables/` holds the movie (`kerr_black_hole.mp4`), the best frame (`hero.png`), the check against theory (`validation.png`), the report (`REPORT.md`) and the record of interventions (`INTERVENTIONS.md`). The work folder's `README.md` says how to make the figures and the movie again.
- The coordinator stops its rounds and sends the owner [done]. To keep the board as a record, `orrery-board close blackhole --why "The demo is finished" --from <coordinator>`.

## What the author's run showed

- The two workers put forward separate interface proposals within a minute of each other, then settled the screen's orientation and the signs between themselves: five posts, about an hour.
- The checker computed its theory values without importing the solver's code. When the Kerr shadow's left edge came out about 5 px inside the theory, the two looked into it together and found no sign or coordinate error: the integrator's tolerance (rtol 1e-10) was cutting short the rays that wind many times around the photon orbit. Traced again at 1e-11, the edge came within 2 px.
- Checking the movie code, the solver's author found, among other things, that the automatic exposure did nothing and that the brightness value carried g⁴ twice (g⁸); the movie's author fixed them.
- The two had checked each other by numbers (JSON), so neither noticed that the analytic curve in the validation figure had collapsed to a dot. The coordinator opened the figure, saw it and sent it back. This brief's acceptance checks now say to open `validation.png` as well.
- Five of the workers' reports to the coordinator went outside the board (no topic). `orrery-board status` showed them, and the coordinator cleared them with `orrery-board outside --ack`. This brief's second line for the children now says "reports to the coordinator too".
- In the author's setup, dsh's sandbox refused `ps`, so `set --pid` could not be used. Then write `--log` without `--pid` and have the run end its log with `ALL_DONE` or the like: the rounds notice the end (the children's extra line in the brief says so).
- One worker writing checks or rendering code while the other ran a long computation on the CPU fell into place by itself, so sharing one GPU through a local model caused no long waits.
- To count posts, give `--limit`, as in `orrery-board posts blackhole --json --limit 200` (without it you get only the newest 20).
- For a coordinator whose `send_message` refuses an empty `to` (Antigravity, for one), the note in [grayscott](../01-grayscott/README.en.md#what-the-authors-run-showed) applies here too.
