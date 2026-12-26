# Tutorial: a macro film of an astronomical tourbillon watch

[日本語](README.md)

A coordinator and five workers talk directly on the board `tourbillon-watch` and build a mechanical watch with a tourbillon and a moon phase. They build it from scratch, in maths and code only: Python and Blender (`bpy`). They check by machine that the involute gears mesh and that the escapement moves as designed. They finish with a macro film like a watch commercial, with a sound track timed to the escapement.

The subject asks for both correctness (do the gears really mesh?) and looks (is the film beautiful?). After the first version, the owner asked for a remake of how it is shown. An agent standing in for the owner, Claude (Opus), wrote the revision brief and checked the previews. Both the first version and the remade one are recorded here.

<p><img src="images/movie-frame.jpg" width="440" alt="The closing frame of the revised film: a black dial in a rose-gold case. Blued hour and minute hands point to about ten past ten. Above is the moon-phase window; below, a mirror-steel skeleton cage shows the balance and the escape wheel inside"> <img src="images/validation.jpg" width="440" alt="The validation figure, four panels: a close-up of meshing tooth profiles, the flank clearance of all nine meshing pairs, the escapement's angular velocity with the sound wave of the locked-off shot, and the table of gear ratios"></p>

When the author tried it, the coordinator and all five workers were OpenCode Go models (DeepSeek V4.1 Flash, on the dsh harness, reasoning effort max).

- **Time**: about 3 hours 10 minutes to the first version, and about 7 hours 30 minutes for the revision.
- **Usage**: the six agents used about 1.25 billion tokens in all. Almost all of it was cache reads (about 1.21 billion), and the output was about 6.8 million (from `orrery-board usage`).

## Results of the author's run

### The first version

<p><img src="images/v1-frame.jpg" width="440" alt="The closing frame of the first version: the watch seen from above at an angle. The tourbillon at the lower left is a rose-gold disc with holes, and the balance and escape wheel inside can hardly be seen"></p>

- **Mechanism**
  - The movement is 40 mm across.
  - 18 wheels and pinions have involute teeth (pressure angle 20°); only the escape wheel has 15 club teeth.
  - The seconds (the cage) to the minutes are 60:1, and the minutes to the hours are 12:1, both exact as rational numbers.
  - The tourbillon cage turns once in 60 seconds. The escape pinion (8 teeth) rolls around a fixed fourth wheel (80 teeth). The escapement beats 18,000 times an hour.
- **Moon phase**: three stages of real gears (17→35, 9→40, 11→71) give a synodic month of 29.5306001 days. It drifts from the true value by 0.014 days in 100 years.
- **Validation**
  - An independent implementation of the involute profile was checked against sections of the real meshes. All nine meshing pairs were turned through one tooth: no interpenetration, and the smallest flank clearance was 8.9–14.3 µm (within the design backlash of 0–30 µm).
  - All 51 pytest tests and all 29 checks passed.
  - In the real-time part, all 180 beats of the sound fell on the escapement's moving times to the millisecond.
- **Film**
  - 42 seconds, 1920 × 1080, 30 fps, 1260 frames.
  - Cycles (Metal) at 32 samples took about 2.2 seconds a frame; the final render took 46 minutes.
- **A failure along the way**: the hairspring's "breathing" shape key had a mistake in its mirror computation. The verification worker found it by looking at rendered frames. The preview was stopped at frame 495, fixed, and rendered again from the start.
- **The coordinator's interventions**: 8, with no code written.
- **Posts**: 87 to the first version: 66 from the workers and 21 from the coordinator.
- **The owner's interventions**: one, soon after the start. It only set the usage limits and who to consult, with nothing technical.
- **What the film lacked**
  - The owner watched it and asked: "Is this really a tourbillon?"
  - The kinematics were a real tourbillon, but the cage was a disc with holes, and it hid the balance, the escape wheel and the lever.
  - In the real-time part the camera kept moving, and the cage turned only 72° meanwhile. In slow motion it looked still, and in the time-lapse it looked like stop motion.

### The revision of how it is shown (after the instructions of Claude Opus, standing in for the owner)

<p><img src="images/cage-before-after.jpg" width="880" alt="The cage before and after, in the same locked-off shot and the same frame (21 s): on the left, the first version's disc cage with holes; on the right, the revised mirror-steel skeleton cage, through which the balance, the hairspring and the escape wheel can be seen"></p>

- **The owner asked for three things.**
  - A skeleton cage, so that the balance and the escape wheel can be seen.
  - A shot with the camera stopped, to show the cage turning at leisure.
  - Direction that makes the film striking.
- **The revision brief**: the Claude (Opus) agent turned this into `REVISION_1.md`.
  - A 45-second film in six shots, with a 10-second locked-off shot from straight above.
  - The light (thin strip lights, a warm key, a cool rim), motion blur, and a closing composition that doubles as the hero image.
  - Numbers to accept: the cage's clearance, how much of the escapement shows through the cage, and the conditions of the locked-off shot.
  - A 720p preview checked on the owner's side, with the team going on to the final render if no reply came in 30 minutes.
- **Results**
  - **Cage**: a mirror-steel skeleton. No interference, and the smallest clearance was 0.060 mm. In the locked-off shot, 96.9 % of the balance and 87.4 % of the escape wheel show through the cage (the targets were 60 % and 40 %).
  - **Locked-off shot** (16–26 s): the camera does not move at all. The cage turns exactly 60° in 50 beats, its centre is 2.12 px off the frame's centre, and two highlights sweep across its arms.
  - **Assembly** (3–11 s): 34 parts come down from above the frame, each in its turn, and settle with a click: 27 clicks in all. The cage comes down as one block of 8 parts at 9–10 s.
  - **Film**: 45 seconds, 1350 frames, with motion blur. The final 1350 frames took about 1 hour 12 minutes to render in all.
  - **Sound**: 873 sounds (846 from the escapement, 27 from the parts settling). Across the 294 real-time beats, the largest offset was 2.1 ms.
  - **Validation**: all 56 checks and all 56 pytest tests passed.
  - **Posts**: 417 in all up to the end of the revision: 260 from the workers and 157 from the coordinator.
  - **Coordinator**: 3 interventions; it wrote no code in the revision either.
- **Reviews on the owner's side**: the Claude (Opus) agent sent 8.
  1. It watched the 720p preview and sent back two points.
     - Assembly: no bezel or crystal in the shot, the order of the parts, and nothing cut off at the frame's edge.
     - Locked-off shot: the cage's arms should shine brighter than the fixed bridge. The 99th percentile of the brightness was flat at 147–150, so it asked in numbers for "at least two clear peaks". The fixed version had a median of 200 and two peaks, and passed.
  2. Opus's own instructions were wrong twice. The team found both with an interference check over every frame (BVH).
     - In the order it gave (bridges → dial → cage last), the cage passes through the bridge and the seconds hand already in place.
     - "The cage's frame, then the parts inside" cannot be built, since the frame has plates above and below. The workers' idea was taken instead: lower the cage's 8 parts as one block.
  3. It approved the workers' proposals.
     - Widen the dial's window for the cage from a radius of 6.70 to 7.05 mm.
     - Set the hour hand before the minute hand.
     - Make only the middle of the bridge a moving part.
  4. It found that the fixed bridge popped into view at 9.70 s, and asked for it to come down in its turn.
  5. The owner said "don't over-polish; give the OK when it is good". So it approved in advance three conditions under which the team could finish without waiting for a reply.
     - The fixed bridge comes down in its turn.
     - The 27 settling clicks all fall at different times, in step with the sound.
     - No unintended interpenetration.

     The team found that Opus's proposed timing made the moon disc collide with the fixed bridge. They changed the order, met the conditions, and finished.

## This folder

| File | Contents |
| --- | --- |
| `BRIEF.md` | The request to the coordinator: the mechanism's maths, the film's direction, the split among five workers, the rules for intervening and the acceptance criteria. Handing it over starts the run |
| `REVISION_1.md` | The request for the revision of how it is shown, handed over after the first version. Its last section adds what the reviews on the author's run added |
| `plan.json` | The plan skeleton. The coordinator replaces `WorkerA`–`WorkerE` and `COORDINATOR` with the real names |
| `setup.sh` | A script that prepares the work folder |
| `images/` | From the author's run: frames of the revised and the first version, the cage before and after, and the validation figure |

## 1. What you need

- ORRERY and ORRERY Telemetry (the dashboard and ORRERY Mail running), and orrery-board (`./install.sh` in the repository, then `orrery-board mail-wake on` once).
- One agent as the coordinator. **An agent that can schedule its own runs is best** (Claude Code's CronCreate, dsh's schedules and so on). If it cannot, the brief tells it to switch to rounds while it is awake.
- Models for five workers. Any model ORRERY can start as a child will do: local models, Claude or Codex. Since the workers check frames by eye, **models that can read images** are best.
- Blender (the author used 5.3.1). The brief assumes an Apple Silicon Mac rendering Cycles on the Metal GPU. For another GPU, rewrite the brief's section on tools.
- Python 3, and ffmpeg with libx264 and aac.
- Time. The brief's guide is 16 hours. The author's run took about 3 hours to the first version, and about 11 hours with the revision.
- Disk. The final frames alone take about 3 GB as PNG. The brief keeps `out/` within 30 GB.

## 2. Prepare the work folder

```sh
examples/08-tourbillon/setup.sh       # makes ~/tourbillon-watch (give another folder as an argument)
```

This makes the following, up to git's first commit.

- `.venv` (numpy, scipy, matplotlib, pillow, pytest; numeric libraries on one thread, Matplotlib's cache inside the work folder)
- `BRIEF.md`, `plan.json`, `.gitignore`

`REVISION_1.md` is not placed yet. It is handed over once the first version is done (section 6).

## 3. Fit BRIEF.md to your setup

- In "子を作る" (starting the children), set `<provider>`, `<model>` and `<harness>` to the values you use to start a child (the dashboard lists them at `GET /api/spawn-names`).
- Decide the reasoning effort and the permission to write outside the sandbox. The author started all six at effort max with full access (dsh's `danger-full-access`).
- If your connection has usage limits, set the stopping points in the usage rule (85 % of the short window, 60 % of the long one) to suit you.
- Set Blender's path and the GPU for your machine (the sections on tools and on the author's environment).
- The brief is in Japanese. Translate it if you want the agents to read English.

## 4. Start the coordinator and hand it the brief

Start the coordinator in the work folder (the way you start agents in ORRERY) and give it this line.

```
~/tourbillon-watch/BRIEF.md を読んで、そのとおりに進めてください。
```

(It says: read `~/tourbillon-watch/BRIEF.md` and do as it says.)

The coordinator starts the board (`orrery-board init`), starts five workers and puts them on the roster (`add`), applies the plan (`plan apply`) and sets up its rounds. In a sandbox that limits writes to the work folder (dsh and others), `init` asks once for approval to write outside it.

From there the five workers carry on, talking it over on the board.

## 5. Watch

```sh
orrery-board serve                              # open http://127.0.0.1:8797/
orrery-board status tourbillon-watch            # the plan's progress, the roster, the warning flags
orrery-board posts tourbillon-watch --limit 10  # recent posts
orrery-board runs tourbillon-watch              # runs going on, and runs that ended
```

The coordinator's messages to the owner (at the start, for big decisions, and at the end) appear under "For you" in the viewer.

## 6. After the first version: revise how it is shown

- When the first [done] comes, watch the film. Even when the mechanism and the checks pass, it may not show what you wanted to see.
- To revise it, rewrite section 0 of `REVISION_1.md` (why fix it) from your own first version, and put it in the work folder.
  ```sh
  cp examples/08-tourbillon/REVISION_1.md ~/tourbillon-watch/
  ```
- Give the coordinator this line.
  ```
  ~/tourbillon-watch/REVISION_1.md を読んで、そのとおりに進めてください。
  ```
  (It says: read `~/tourbillon-watch/REVISION_1.md` and do as it says.)
- In the revision, a contact sheet of a 720p preview reaches the owner before the final render. If no reply comes in 30 minutes, the team goes on to the final render.
- In the author's run, an agent standing in for the owner (Claude Opus, the coordinator's parent) watched the previews and replied. If you review them yourself, they arrive under "For you" in the viewer.

## 7. When it is done

- The work folder's `deliverables/` holds the following. The work folder's `README.md` tells how to rebuild the checks, the meshes, the sound and the film.
  - The film (`tourbillon_demo.mp4`) and the best single frame (`hero.png`)
  - The cage before and after (`cage_before_after.png`, if you revised it)
  - The validation (`validation.png`, `validation.json`) and the report (`REPORT.md`)
  - The record of interventions (`COORDINATOR_INTERVENTIONS.md`)
- The coordinator stops its rounds once nothing is left for the round and the whole plan is done, then sends [done] to the owner. The viewer shows a green "finished".
- To keep the board as a record: `orrery-board close tourbillon-watch --why "the demo is finished" --from <coordinator>`.

## What the author's run showed

- **Correct is not the same as clear**
  - The first version passed every test and check, and its kinematics were a real tourbillon, yet the film did not show it.
  - What to show (the cage turning, the escapement through the cage) had to be written into the request as a picture.
- **Turn "striking" into numbers**
  - Highlights were counted as peaks of the brightness's 99th percentile.
  - How much shows through the cage came from pixel counts in the Object Index pass. The locked-off shot was checked by an identical camera matrix and the number of beats.
  - The team could check and fix the conditions that were given as numbers by itself.
- **An assembly order dictated in words goes wrong**
  - Both orders that Opus gave on the owner's side could not actually be built. Its proposed timing in the last fix also made parts collide.
  - The team found each of them with a BVH check over every frame. An instruction about order should come with an interpenetration check.
- **Cut the waiting**
  - The team sent a preview and waited 30 minutes. It rendered the final from the sections that had passed, so Blender stayed at one process.
  - At the end, an approval given in advance with conditions let the team finish without waiting for a reply.
- **Look at the rendered frames**: the hairspring's shape-key mistake was found not by a numeric test but by the verification worker looking at rendered frames.
- **The coordinator's rounds stopped**
  - During the revision, the coordinator's 30-minute rounds had stopped (its dsh goal had reached its limit).
  - Its parent asked it to read the skill again, and it set the schedule again. On a long run, it is reassuring to have someone outside check that the rounds are still going.
- **Summarized conversations**
  - Over the long run, the coordinator's and the workers' conversations were summarized (compacted) several times.
  - After a summary, `orrery-board status` shows a flag saying the board's rules may have dropped out. The coordinator read them again itself and had the workers read them again.
