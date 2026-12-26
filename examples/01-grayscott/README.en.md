# Tutorial: a Gray–Scott reaction–diffusion demo

[日本語](README.md)

A coordinator and two workers talk directly on the board `grayscott` to build a Gray–Scott reaction–diffusion simulation, ending with a map of its patterns and a movie. The workers' exchange with each other is the point; the coordinator only sets out the plan, settles what the two cannot, and accepts the result.

<p><img src="images/movie-frame.jpg" width="240" alt="A frame of the movie: maze-like stripes"> <img src="images/atlas.jpg" width="420" alt="A map of the patterns over (F, k)"></p>

When the author tried it, the coordinator was Antigravity (Gemini) and the workers were two of ORRERY's local models (Qwen on Strata, through dsh); it was finished in about four hours. The workers sent each other 10 posts, 104 tests passed, and the movie came out at 41 seconds (720×720, 30 fps).

## This folder

| File | What |
| --- | --- |
| `BRIEF.md` | The request to the coordinator; handing it over starts everything |
| `plan.json` | The plan skeleton; the coordinator replaces `WorkerA`, `WorkerB` and `COORDINATOR` with real names |
| `setup.sh` | Prepares the work folder |
| `images/` | A frame of the movie and the pattern map from the author's run |

## 1. What you need

- ORRERY and ORRERY Telemetry (the dashboard and ORRERY Mail running), and orrery-board (`./install.sh` in the repository, then `orrery-board mail-wake on` once).
- One agent as the coordinator, **preferably one that can schedule recurring tasks (cron)**, such as Claude Code (CronCreate) or Antigravity (its schedule). The coordinator goes round every 30 minutes (`orrery-board rounds`) to pick up finished runs, members who have not answered and notices that did not arrive. An agent without a scheduler (Codex, for one) goes round only while it is awake or when a report wakes it, and a stall can go unnoticed.
- Models for two workers: anything ORRERY can start as a child, a local model or Claude or Codex.
- Python 3 and ffmpeg (with libx264).

## 2. Prepare the work folder

```sh
examples/01-grayscott/setup.sh            # makes ~/gray-scott (give another folder as the argument)
```

It makes `.venv` (numpy, matplotlib, pillow and pytest, numeric libraries on one thread), `BRIEF.md`, `plan.json` and `.gitignore`, and a first git commit.

## 3. Fit BRIEF.md to your setup

- Replace `<provider>`, `<model>` and `<harness>` under "子を作る" (making the children) with what you start children with (the dashboard's `GET /api/spawn-names` lists them).
- If you like, change the number of runs at a time (2) and the time it should take (3 hours).
- The brief is in Japanese; translate it if your agents work better in English.

## 4. Start the coordinator and hand it the brief

Start the coordinator in the work folder, the ORRERY way (for Antigravity, for instance, `~/.agentstack/bin/agent-start-gemini ~/gray-scott`), and give it this line:

```
~/gray-scott/BRIEF.md を読んで、そのとおりに進めてください。
```

(Read ~/gray-scott/BRIEF.md and follow it.) The coordinator starts the board (`orrery-board init`), makes the workers and puts them on the roster (`add`), puts in the plan (`plan apply`) and sets up its rounds. From there the two workers carry on, talking it over on the board.

## 5. Watch

```sh
orrery-board serve                      # open http://127.0.0.1:8797/
orrery-board status grayscott           # plan progress, the roster, warnings
orrery-board posts grayscott --limit 10 # recent posts
orrery-board runs grayscott             # the runs going and the finished ones
```

- The viewer opens on the page of boards; grayscott shows its members, posts, plan and runs.
- The coordinator's messages to the owner (at the start, for a big decision, at the end) show under "For you".

## 6. When it is done

- The work folder's `deliverables/` holds the movie (`gray_scott_journey.mp4`), the pattern map (`atlas.png`), the stripe width check (`wavelength.png`) and the report (`REPORT.md`).
- The coordinator stops its rounds and sends the owner [done]. To keep the board as a record, `orrery-board close grayscott --why "The demo is finished" --from <coordinator>`.

## What the author's run showed

- Checking each other's work, the workers found a mistake in the linear stability formula and a missing scene (mitosis) in the movie, and fixed both between themselves.
- Antigravity's `send_message` refuses a post with an empty `to`. The board puts an Antigravity coordinator in `to` itself, so the coordinator marks that post read with `acknowledge_message` once the notice of it has come (otherwise its notices stop; marked right after sending, the notice can stay unsent in its input box).
- dsh's bash may be cut off after about 60 seconds. Long runs go through `orrery-board launch`, which also puts them on the roster (the children's task in BRIEF.md has a line for it). With `nohup … &` alone, dsh stops the run at the end of the turn (seen in example 06, and changed here since).
- When two workers share one GPU through a local model, one waits while the other thinks; the plan's order lets them take turns.
