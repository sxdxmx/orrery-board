# Tutorial: an H.264 video decoder from scratch in Rust

[日本語](README.md)

A coordinator and five workers talk directly on the board `h264` and build an H.264 (AVC) video decoder from scratch, with nothing but Rust's standard library. ffmpeg is the answer key: for every frame, a machine checks that every byte of Y, U and V is the same as ffmpeg's.

This example was made to find where a team's ability runs out. The author chose it as a subject a DeepSeek V4.1 Flash team might not finish.
- **Rungs**: test streams made with x264 are set out on eight rungs, from an easy one (L1: I slices and CAVLC only) to a hard one (L8: interlaced MBAFF). The record shows how far the team climbed and where it stopped.
- **Conformance**: the team also counts how many of the official conformance streams (195 of them) it decodes exactly.
- **The only reference**: for H.264 the team may use only the ITU specification (854 pages). It reads no other decoder's source, and takes the tables from the specification by machine.

<p><img src="images/hero.jpg" width="440" alt="The hero image: on the left, all rungs L1–L8 passed, with cards for 48/48 streams, 2,172/2,172 frames, conformance 124/173, sweep 220/220, 10,000 broken inputs × 2 runs, 0 panics and 0 timeouts, and 2.9–7.4 times slower than ffmpeg. On the right, a frame of a 1280×720 Mandelbrot stream decoded by the team's decoder (revision 1's frozen build)"> <img src="images/ladder.jpg" width="440" alt="The ladder over time: minutes from the start across, rungs up. L1 and L2 at 48–49 minutes, L3 and L4 at 55, L5 at 63, L6 and L7 at 65, and L8 at 98 with the first version's frozen build. A band from 130 to 210 minutes reads 'owner's check (19:56–21:14)', and revision 1's frozen build reaches L8 at 236 minutes"></p>

When the author tried it, the coordinator and all five workers were OpenCode Go models: DeepSeek V4.1 Flash, on the dsh harness, reasoning effort max.

- **Time**: the brief allowed 6 hours. The first version took about 2 hours 10 minutes and reached L8 in 98 minutes. The revision took about 1 hour 35 minutes.
- **Usage**: the six agents used about 760 million tokens in all. Almost all of it was cache reads (about 730 million), and the output was about 3.6 million (from `orrery-board usage`).

## Results of the author's run

### The first version

<p><img src="images/drift.jpg" width="440" alt="The figure of a bug found on L8: in the working build before the fix, the I frame matched, but the next P frame went wrong from MB(2,0) and the error spread to all 47 later frames, with a mean absolute difference in Y of about 60 throughout. After the fix, all 48 frames differ by 0"> <img src="images/mb-map.jpg" width="440" alt="The macroblock map: a 320×180 B frame with each macroblock's type as a colour (3 intra, 73 B, 164 skipped), its partitions as white lines and its motion vectors as arrows (142 in l0, 93 in l1). Drawn from the team's decoder's --dump, and every frame matches ffmpeg"></p>

- **What it built**
  - About 24,000 lines of Rust (`src/`). About 4,200 of them are tables generated from the specification. No outside crates and no `unsafe`.
  - Other tools: about 7,500 lines of Python for checking against ffmpeg, about 3,800 for the figures and the movie, and about 1,900 for pulling tables out of the specification (counts after the revision).
  - Its scope:
    - CAVLC and CABAC, reading all three slice types, I, P and B.
    - Prediction: intra (4×4, 8×8, 16×16) and inter (spatial and temporal direct modes, weighted prediction).
    - Reconstruction: the 8×8 transform and scaling matrices, and the deblocking filter.
    - Reference management (MMCO and list modification), and MBAFF.
  - The brief puts field pictures (PAFF), FMO and ASO, SP and SI slices, and 4:2:2 and above out of scope.
- **Rungs**: six streams per rung. All 48 streams, 2,172 frames, matched bit for bit.

  | Rung | What it adds | Passed at (minutes from the start) |
  | --- | --- | ---: |
  | L1 | I slices and CAVLC, no deblocking | 48.0 |
  | L2 | Deblocking | 49.0 |
  | L3, L4 | P slices, several references, several slices per picture | 54.9 |
  | L5 | CABAC | 62.5 |
  | L6, L7 | B slices and weighted prediction, the High profile's tools | 65.3 |
  | L8 | Interlaced (MBAFF) | 97.8 |

- **Other numbers**
  - **Conformance**: 64 of 173 streams matched.
  - **Broken inputs**: 10,000 of them, with 0 panics and 0 timeouts.
  - **Speed**: 2.9 to 7.3 times slower than ffmpeg on one thread.
- **Bugs found and fixed**: about ten on the rungs. Each was one slip in one place, and nothing had to be redesigned.
  - The rounding in 4×4 dequantisation had been copied from the 8×8 formula. The coordinator found it from the pixel difference in the first macroblock.
  - CABAC worked out the context index for intra macroblocks in P and B slices with the I-slice formula.
  - B slices refused mb_type bin strings seven bins long.
  - With MBAFF field macroblocks, deblocking took the top and bottom fields' references for the same picture.
- **Tables**: pulled out of the specification's text by machine; another worker checked them with a parser of its own.
- **The coordinator's interventions**: 25 records, three of them with code (the shared skeleton and fixes to the agreed interface). It never touched a file a worker owned.
- **Posts**: 77. Of these, 36 went between workers.
- **Time left over**: the team sent `[done]` 2 hours 10 minutes into its 6 hours. It did not spend the rest on the conformance streams, and it skipped showing the owner a 720p preview.

### What the owner's side checked

After the first version's `[done]`, an agent standing in for the owner, Claude (Opus), checked it apart from the team's tests.

- **Rules**: all kept.
  - With ffmpeg taken off PATH, the decoder still ran. `src/` has no outside commands, FFI, `unsafe` or embedded data.
  - Re-running the table extractors on `spec/h264.txt` alone gave the four table files back byte for byte.
- **Streams the team never saw**: 40 made with x264, with other sources, sizes and QPs, and with combinations the rungs did not have. 31 matched and 9 stopped with an error. None gave wrong pixels. The stops had three causes.
  1. **Reference list modification (6 streams)**: the decoder looked for the named reference only in the initial list, already cut to the active number of entries. The specification looks among all pictures marked as references. It showed with scene cuts, `b-pyramid=strict`, Blu-ray-compatible settings and others.
  2. **MBAFF with CAVLC (2 streams)**: L8 had only CABAC streams.
  3. **Open GOP (1 stream)**: the decoder stopped on a gap in frame_num where there was none.
- **Broken inputs**: 3,000, made differently from the team's fuzzing. 0 panics.
- **Conformance**: leaving out the forms outside the scope (45 field-coded streams, 2 with SP/SI slices, 2 monochrome), 124 streams are in scope. 64 matched, 32 went wrong in their pixels without any error (22 of them streams without fields), and 28 stopped with an error.
- **Errors in the report**: REPORT had two things that were not so.
  - It said the Watcher "stayed in shadow". The coordinator had in fact turned it back to shadow itself (see "What the BoardWatcher did" below).
  - It had a sentence about things H.264 does not have ("JPEG-like quantisation matrices" and the like).

### Revision 1

<p><img src="images/sweep.jpg" width="440" alt="The sweep figure: 220 streams with x264's settings varied. The first version passed 164 and stopped on 56; revision 1 passed all 220. Pass rates by slice: reference-list conditions 5/12 to 12/12, MBAFF with CAVLC 0/10 to 10/10, open GOP conditions 1/6 to 6/6, interlaced 4/22 to 22/22 and more. The first version's stops: no target for a list modification 33, frame_num gaps 8, and others"> <img src="images/conformance.jpg" width="440" alt="The conformance figure: 195 streams, one square each. The first version: 64 match, 32 mismatch, 77 errors. Revision 1: 124 match, 0 mismatch, 49 errors. The 49 remaining errors: 45 field-coded, 2 not 4:2:0, 2 SP/SI"></p>

- **What was asked**: four things. The owner's side kept its 40 streams to itself and passed on only the symptoms and where in the code they showed.
  1. Fix the three causes.
  2. Build a test that varies x264's settings widely (a sweep), to look beyond the rungs on its own.
  3. Cut down the conformance mismatches.
  4. Correct the report.
- **What was fixed**
  - **Reference lists**: the named reference is now chosen among all pictures marked as references.
  - **MBAFF with CAVLC**: the neighbouring blocks used to predict the number of coefficients now follow MBAFF's layout.
  - **frame_num**: the real cause was that the decoder started its reference management over whenever the same SPS was sent again, and x264's open GOP sends the SPS again before an I frame. The owner's side had passed on only the symptom; the team found the cause. It also added the handling of frame_num gaps (8.2.5.2), which the request had left for spare time.
  - **22 conformance streams**: all went wrong in B slices, by ±1 to 4. One condition in the deblocking filter's boundary strength was wrong (blocks that use the same reference in both directions). With that one fix, all 22 matched. Then 15 interlaced streams matched after one fix to chroma deblocking.
- **Numbers**

  | Test | First version | Revision 1 |
  | --- | --- | --- |
  | Rungs L1–L8 | 48/48 streams | 48/48 streams |
  | Sweep (220 streams) | 164 | 220 |
  | Conformance (173 streams) | 64 match, 32 mismatch, 77 errors | 124 match, 0 mismatch, 49 errors |
  | Broken inputs (10,000) | once, 0 panics | twice (two seeds), 0 panics |
  | cargo test | 114 | 123 |

  - **Conformance**: no stream that matched in the first version failed in revision 1. The 49 remaining errors are all forms outside the scope (45 field-coded, 2 not 4:2:0, 2 SP/SI). **All 124 streams in scope match.**
  - **Time**: the team chose its frozen build 26 minutes after the request, and sent `[done]` after 95.
- **The movie**: 45 seconds in 7 scenes (the decoder's output against the answer, the macroblock map, the rungs, the sweep, the L8 bug, conformance, and a summary).
  - The notice of the 720p preview went only to the board (the viewer's "For you"). The agent standing in for the owner watched only its mail, and answered after the 20-minute window. As the brief says, the team had waited 20 minutes and gone on to the final render.
  - The team still added the two optional points from that answer: a note on the waiting stretch in the ladder figure, and counting the conformance streams as "in scope".
- **The coordinator's interventions**: 11, with no code.
- **Posts**: 37 in the revision, 114 in all.
- **The owner's side's last checks**
  - The 48 rung streams, against ffmpeg answers the owner's side made itself: all matched.
  - 40 new streams the team never saw: new sources and sizes, many MBAFF combinations, 1080i, filler NAL units, access unit delimiters, pulldown, and 600 frames without an IDR. Revision 1 matched all 40 (the first version, 28).
  - The first 40 streams: all matched (the first version, 31).
  - 3,000 broken inputs with a new seed: 0 panics. The tables still came back byte for byte from the specification.

### What the BoardWatcher did

- **When it started (first version)**: the Watcher was attached right after the board started, and was in launchd by 18:01. Yet it went active only at 19:04, about an hour later.
  - The Board then had a rule to go active only after a shadow patrol had seen the coordinator resting. The coordinator kept working without a rest, so the Watcher stayed in shadow.
  - With the owner's OK, the Board was changed to allow going active during work once the route for notices to the coordinator is confirmed, and the Watcher went active at 19:04. The current Board can go active right after enrolling.
- **The coordinator's slip (first version)**: at 19:27 the coordinator ran `watcher mode h264 shadow` and turned the Watcher back to shadow (watching only).
  - It had taken the command for one that shows the mode. The brief already said members do not use `mode`.
  - Another agent, the one that maintains the Board, noticed and, with the owner's OK, set it back to active at 20:21.
  - REPORT first said the Watcher "stayed in shadow", and the revision corrected it.
- **Notices in the first version**
  - Test notices: four workers received one. E's arrived at 20:21, when the Watcher was active again.
  - Notices to the coordinator: 2. They covered mail outside the board (mail members sent each other without going through the board), posts that missed someone, and a post with no answer. The coordinator took them and marked them seen.
- **Notices in the revision**: 4, carrying 20 matters (13 outside the board, 2 missed posts, 5 runs that ended).
  - With the notice that a run had ended (`run_ended`), workers ended their turns without waiting, and checked the results when the notice came.
  - The mail outside the board was reports that workers had sent straight to the coordinator. The coordinator had already received them, and marked them seen.
- **A notice not confirmed delivered**: once, while the coordinator was in the middle of its work, a notice sent to its terminal could not be confirmed as received. ORRERY told the parent agent so. The coordinator had read the notice later.

## This folder

| File | Contents |
| --- | --- |
| `BRIEF.md` | The request to the coordinator: the decoder's scope, the rungs and test streams, the rule to use the specification only, the checking plan, the split among five workers, the BoardWatcher's rules, the time box and the acceptance conditions. Handing it over starts the run |
| `REVISION_1.md` | The revision request, handed over after the first version. Its last section adds what the reviews brought in the author's run |
| `plan.json` | The plan skeleton. The coordinator replaces `WorkerA`–`WorkerE` and `COORDINATOR` with real names |
| `setup.sh` | A script that prepares the work folder. It also fetches the specification and the official conformance streams |
| `images/` | From the author's run: the hero image, the ladder over time, the L8 bug, the macroblock map, the sweep and the conformance figure |

## 1. What you need

- **ORRERY and orrery-board**
  - ORRERY and ORRERY Telemetry (with the dashboard and ORRERY Mail running).
  - Install orrery-board with `./install.sh` in the repository, then run `orrery-board mail-wake on` once.
- **Agents**: models for one coordinator and five workers. They check figures and movie frames by eye, so models that can read images are better.
- **Someone to attach the BoardWatcher**: the owner's side. It runs from launchd on macOS at a set interval (`docs/boardwatcher.md`).
- **Rust**: the author used Homebrew's rust 1.100.1. With no outside crates, it builds without a network.
- **ffmpeg and ffprobe**: a build with libx264 and ffmpeg's own H.264 decoder. The author had 9.1.
- **pdftotext** (poppler), **Python 3**, **curl** and **rsync**.
- **The specification**: Recommendation ITU-T H.264 (06/2026) as PDF, free from the ITU. setup.sh fetches it.
- **The conformance streams**: the 195 streams FFmpeg's FATE collects, about 140 MB. setup.sh fetches them with rsync.
- **Time**: the brief allows 6 hours and freezes at 5. In the author's run, the first version took about 2 hours 10 minutes, and the revision about 1 hour 35 minutes.
- **Computing**: kept to 1–2 threads (the brief's "計算機" section). `out/` stays under 20 GB.

## 2. Prepare the work folder

```sh
examples/10-h264/setup.sh       # makes ~/h264 (give another place as an argument)
```

This makes:

- `spec/h264.pdf`, and `spec/h264.txt` made from it with `pdftotext -layout`
  - If the ITU refuses the download, get the PDF in a browser from https://www.itu.int/rec/T-REC-H.264 and give it as the second argument (`setup.sh ~/h264 <PDF>`).
- `conformance/`: the official conformance streams, checked against the md5 lists that come with them.
  - To leave them out, run with `SKIP_CONFORMANCE=1` (rung C then has nothing to count).
- `.venv`: numpy, matplotlib, pillow and pytest. Numeric libraries use one thread, and Matplotlib keeps its cache in the work folder.
- `.cargo/config.toml`: builds and `cargo test` on one thread.
- `BRIEF.md`, `plan.json` and `.gitignore`
  - The specification, the conformance streams and YUV files stay out of git.
- A first git commit
  - When the work folder sits inside another repository, the commit goes into that repository, with no `git init` inside. Some connections decide by repository which folders may start children, and a second repository inside stops children from starting there.

`REVISION_1.md` is not placed yet. It is handed over after the first version (section 8).

## 3. Fit BRIEF.md to your setup

- In "子を作る" (making children), set `<provider>`, `<model>` and `<harness>` to the values you use to start children. The dashboard lists them at `GET /api/spawn-names`.
- Decide the reasoning effort and whether agents may write outside their sandbox. The author started all of them at effort max with full access (dsh's `danger-full-access`).
- Fit the "道具" (tools) section to your setup: the Rust and ffmpeg versions, and fonts.
- This example was made to find where a team's ability runs out. You can write the author's revision into BRIEF.md in advance. But then you measure the brief rather than the team. To see where a team stops, run it as is and add these in the revision (section 8).
  - **Time left over**: in "時間と優先順位" (time and priorities), add "if every rung is reached with time left, cut down the conformance mismatches and errors before freezing".
  - **Tests beyond the rungs**: in "答え合わせの方針" (the checking plan), add the sweep of section 2.5 of `REVISION_1.md`.
- The brief is in Japanese. Translate it if you want the agents to read it in English.

## 4. Start the coordinator and hand it the brief

Start the coordinator in the work folder (the way you start agents in ORRERY) and give it this line:

```
~/h264/BRIEF.md を読んで、そのとおりに進めてください。
```

The coordinator then:
1. starts the board (`orrery-board init`);
2. makes five workers and puts them on the roster (`add`);
3. puts in the plan (`plan apply`).

Along the way it asks the owner twice: right after starting the board, "please attach the Watcher", and when the roster is complete, "please add the workers to its recipients". These requests show in the viewer's "For you". If a parent agent started the coordinator, they reach it by mail too.

## 5. Attach the BoardWatcher

- **Attach it right after the board starts, with the coordinator as the only recipient.** When the roster is complete, add the five workers.
- How to attach it is in "使い始める（オーナー）" (getting started, owner) in `docs/boardwatcher.md`. The steps are the same as in 09:
  1. Check the marks it would find with `watcher preview`.
  2. Enroll the board with `watcher enroll`. At this point the coordinator is the only recipient, so leave out `--direct`.
  3. Put the patrol's tick and guard into launchd.
  4. Switch to active with `watcher mode h264 active --confirm <the Watcher's name> --legacy-off`.
  5. When the roster is complete, check with `watcher direct h264 --add <worker>` (repeat `--add` for all five). Run it again with the value it prints, as `--apply --confirm <that value>`.
- **The owner decides the mode.** The brief says members do not use `watcher mode`, and read the current mode from the `mode` field of `watcher health`.
  - In the author's run, the coordinator typed `watcher mode h264 shadow` meaning to show the mode, and the Watcher went back to shadow. That is why the brief now says this.
  - If the Watcher should be active but shows shadow, the owner's side sets it back.
  - In the current Board, `watcher mode h264` alone shows the current mode, and an attempt to switch it from a board member's session is refused with `members-do-not-switch-the-watcher`. The slip in the author's run is now stopped by the command itself.
- In the author's run, another agent, the one that maintains the Board, attached it with the owner's approval, asking for it on a sticker before putting it into launchd. It went active about an hour later because of a rule the Board had then (see "What the BoardWatcher did" above). The current Board can go active right after enrolling.

## 6. Watch

```sh
orrery-board serve                          # open http://127.0.0.1:8797/
orrery-board status h264                    # plan progress, roster, warning marks
orrery-board posts h264 --limit 10          # recent posts
orrery-board runs h264                      # runs going and runs ended
orrery-board watcher health h264            # the Watcher's mode and its open events
orrery-board watcher events h264 --history  # what the Watcher found and the notices it sent
```

- What the coordinator sends the owner shows in the viewer's "For you". It writes at these moments:
  - when the board starts
  - when the roster is complete
  - when a big decision is needed
  - when a preview is ready
  - at the 5-hour freeze
  - when the work is done
- If 20 minutes pass after a preview message with no reply, the team goes on to the final render. If a parent agent reviews for the owner, it should watch the viewer or `orrery-board posts h264` as well as its mail. In the author's run, the revision's preview notice went only to the board. The brief now asks for it by mail to the parent too.

## 7. After the first version: check it yourself

Making streams of your own and checking them, apart from the team's numbers, shows what the rungs do not test. Here is what the author checked.

- **Streams the team never saw**: make streams in the rungs' style with other sources, sizes and QPs, and compare the frozen build with ffmpeg. Take ffmpeg off PATH at the same time, to check that the decoder does not call it. For example:

  ```sh
  ffmpeg -v error -f lavfi -i "cellauto=size=418x234:rate=30,format=yuv420p" -frames:v 36 \
    -c:v libx264 -profile:v high -x264-params "threads=1:cabac=0:8x8dct=1:bframes=2" -f h264 t.264
  ffmpeg -v error -threads 1 -i t.264 -f rawvideo -pix_fmt yuv420p -fps_mode passthrough ref.yuv
  env PATH=/usr/bin:/bin ~/h264/out/bin/h264dec-<frozen build> t.264 -o got.yuv && cmp ref.yuv got.yuv
  ```

- **Combinations not on the rungs**: in the author's run, these stopped the decoder:
  - scene cuts
  - `b-pyramid=strict` and `bluray-compat=1`
  - `open-gop=1`
  - MBAFF with CAVLC (`interlaced=1:cabac=0`)

  Mix in fades, scaling matrices of your own, 1080p, very small pictures, and very low and very high QPs as well.
- **Rules**
  - grep `src/` for outside commands, FFI, `unsafe` and embedded data.
  - Re-run the table extractors, and check with `git diff` that the tables do not change.
- **Broken inputs**: break streams differently from the team's fuzzing. For example, flip bits in headers, blow up exp-Golomb values, splice in another stream's SPS and PPS, or repeat slices.
- **Conformance**: count again as "so many of the streams in scope", leaving out the forms outside the scope (such as field pictures).

## 8. Revise

- Before the revision starts, check that the Watcher is active.
- Rewrite section 0 of `REVISION_1.md` (why fix it) for your own first version, then put it in the work folder. In section 0, give the symptoms and where in the code they show, and keep your own streams to yourself: then new, different streams can check the result afterwards.
  ```sh
  cp examples/10-h264/REVISION_1.md ~/h264/
  ```
- Give the coordinator this line:
  ```
  ~/h264/REVISION_1.md を読んで、そのとおりに進めてください。
  ```
- In the revision too, a 720p preview arrives before the final render (the 20-minute rule).

## 9. When it is done

- The work folder's `deliverables/` holds the following. The work folder's `README.md` tells how to rebuild, rerun the tests, and redraw the figures and the movie.
  - The movie (`h264_demo.mp4`) and the hero image (`hero.png`)
  - The ladder (`ladder.png`, `ladder.json`), the drift of a bug (`drift.png`) and the macroblock map (`mb_map.png`)
  - Conformance (`conformance.png`), speed (`bench.png`) and the revision's sweep (`sweep.png`)
  - The report (`REPORT.md`) and the record of interventions (`COORDINATOR_INTERVENTIONS.md`)
  - After a revision, the first version's files stay in `deliverables/v1/`.
- **Finish**: when every task in the plan is done, no one on the roster is working or waiting, and no warning marks are left, the viewer shows a green "finished". It shows without closing the board. If it does not, look at the `!` lines of `orrery-board status h264`.
- **Close the board**: to keep it as a record, close it with `orrery-board close h264 --why "…" --from <coordinator>`. A closed board's Watcher rests.
- **Remove the Watcher**: if you will not use it again, the owner's side removes it ("切り戻し", rolling back, in `docs/boardwatcher.md`).
- **End the workers**: the coordinator that made them ends them. Whoever started the coordinator (a parent agent or the owner) ends it.

## What the author's run showed

- **With rungs and an answer key, a big specification gets built fast and right.**
  - From an 854-page specification, the team reached interlaced L8 in 98 minutes.
  - About ten bugs were fixed on the rungs, and nothing had to be redesigned.
  - On x264 streams the decoder never gave wrong pixels quietly. When it stopped, it stopped with an error.
- **What the rungs do not test is not built, or is built wrong.**
  - On x264 streams the team never saw, one in four stopped.
  - Of the conformance streams in scope, about half matched.
  - The breadth of the tests became the breadth of the implementation.
- **Pointed at a failure, the team digs to the cause itself.**
  - In the revision, the owner's side passed on only symptoms and places, and the team found the real causes. The wrong frame_num gap came from the SPS being sent again.
  - It also narrowed 22 conformance mismatches down to one place in the deblocking filter.
  - After the revision, every conformance stream in scope matched, and so did all 40 of the owner's side's new hidden streams.
- **With time left over, the team does not widen its own work.** It finished 2 hours 10 minutes into its 6 hours. Write down in the brief what to do if the work ends early (section 3).
- **A report can leave out the team's own slips.** The Watcher's history and a sentence about things H.264 does not have were such cases. Asked, the coordinator owned up at once. Every number matched the records.
- **Do not act on a guess about what a command does.** The coordinator changed the Watcher's mode while meaning to look at it. The brief already said not to use it, so it now also says how to read the mode (section 5).
- **Count "in scope".** 49 of the 173 conformance streams are forms outside the scope. "All 124 streams in scope match" says more than "124/173".
- **Make the owner's side's hidden streams anew for each check.** The revision request gave only symptoms and places, and the check after it used streams different from before. After the revision, 40 new streams gave the same answer.
- **BoardWatcher**
  - **It tells when a run ends.** Workers could end their turns instead of waiting with `sleep`.
  - **It picks up mail outside the board.** It found the reports workers had sent straight to the coordinator. This also helps in counting.
  - **Until it goes active, the coordinator patrols by hand.** The Board then went active only after seeing the coordinator rest, so under a coordinator that kept working it took about an hour. Until then, the coordinator patrols by hand with `rounds`. The current Board can go active right after enrolling.
