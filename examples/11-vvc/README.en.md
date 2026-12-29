# Tutorial: an H.266 (VVC) video decoder from scratch in Rust

[日本語](README.md)

A coordinator and six workers talk directly on the board `vvc` and build an H.266 (VVC) video decoder from scratch, with nothing but Rust's standard library. ffmpeg is the answer key: for every frame, a machine checks that every byte of Y, U and V is the same as ffmpeg's.

This follows example 10 (H.264). That team reached the top rung in 98 minutes, so this run measures a team's limit again on a bigger subject, VVC.
- **Rungs**: test streams made with the VVC encoder vvenc are set out on eight rungs, from an easy one (V1: I slices only, no in-loop filters) to a hard one (V8: tiles, WPP, 1080p, repeated IDR, IBC). The record shows how far the team climbed and where it stopped.
- **Conformance**: the team also counts how many of JVET's official conformance streams (282 of them) it decodes exactly.
- **The only reference**: by rule, the team may use only the ITU specification (544 pages) for H.266. It reads no other decoder's or encoder's source, and takes the tables from the specification by machine. Near the end of the first version, two workers broke this rule (see "Other implementations' source" below).

<p><img src="images/hero.jpg" width="440" alt="The hero image: a frame of a 1920×1080 test stream (v8c_testsrc2) decoded by the team's decoder, with the CU partition drawn as lines and motion vectors as arrows. On the right, ffmpeg's output; at the bottom, a strip showing a difference of 0 on all 17 frames"> <img src="images/ladder.jpg" width="440" alt="The ladder figure: all 54 streams on V1–V8 pass, with 1034/1034 frames matching. On the right, the rung reached across 40 decoder comparisons, with the waiting time squeezed out"></p>

When the author tried it, the coordinator and all six workers were OpenCode Go models: DeepSeek V4.1 Flash, on the dsh harness, reasoning effort max.

- **Time**: the brief allows 8 hours of working time, with a cut at 7 hours. The first version took 6 hours 35 minutes and reached V8 at 4 hours 53 minutes. The revision took 1 hour 59 minutes.
  - On the way, OpenCode Go's weekly usage limit stopped everyone for about three days. That time is not counted.
- **Usage**: the seven agents used about 2.52 billion tokens in all (about 2.0 billion for the first version and 0.53 billion for the revision). Almost all of it was cache reads (about 2.45 billion); input was about 57 million and output about 10.5 million (from `orrery-board usage`).

## Results of the author's run

### The first version

<p><img src="images/drift.jpg" width="440" alt="The drift figure: on the V1 Mandelbrot stream, the working build before the fix lost CABAC sync at CTU #4 of the first picture, and all 13 pictures differed (largest difference 908). After the fix all 13 pictures have a difference of 0"> <img src="images/cu-map.jpg" width="440" alt="The CU map: a 1280×720 B picture (v8a_testsrc2) with the CU partition as lines, the prediction kind as colour and motion vectors as arrows. 651 CUs (63 intra, 575 inter, 13 IBC), drawn from the decoder's --dump"></p>

- **What was built**
  - About 35,000 lines of Rust (`src/`; about 37,000 after the revision). About 2,400 of them are tables generated from the specification. No external crates and no `unsafe`.
  - The other tools: about 6,000 lines of Python for checking, about 3,200 for figures and video, and about 2,300 for extracting tables (counts after the revision).
  - The scope:
    - Partitioning (quad, binary and ternary trees, separate luma and chroma trees) and CABAC.
    - Intra prediction: 67 directions with MPM, PDPC, CCLM, MIP, MRL, ISP, and IBC.
    - Transforms and quantization: MTS, LFNST, JCCR, dependent quantization, sign hiding, transform skip, BDPCM.
    - Inter prediction: merge (with HMVP and pairwise candidates), AMVP, affine with PROF, SbTMVP, MMVD, SMVD, AMVR, BDOF, DMVR, CIIP, GPM, BCW, SBT.
    - In-loop filters: deblocking, SAO, ALF, CC-ALF, LMCS.
    - Tiles, WPP, reference picture management and output order.
  - 4:2:2, 4:4:4, more than 10 bits, streams with two or more layers, palette and ACT are out of scope by the brief.
- **Rungs**: six streams each on V1–V7 and twelve on V8. All 54 streams, 1034 frames, match bit for bit.

  | Rung | What it adds | Passed at (working time) |
  | --- | --- | ---: |
  | V1 | I slices, partitioning, intra prediction, inverse transforms, CABAC; no in-loop filters | 1:29 |
  | V2 | Deblocking and SAO | 1:44 |
  | V3 | ALF, CC-ALF, LMCS | 1:59 |
  | V4 | Intra tools (MIP, MRL, ISP, LFNST, MTS, JCCR, dependent quantization, sign hiding, transform skip, BDPCM) | 2:16 |
  | — | Everyone stopped by the weekly usage limit (3:16); resumed about three days later | — |
  | V5 | P and B, merge, AMVP, motion compensation, reference picture lists | 3:37 |
  | V6 | Affine with PROF, SbTMVP, AMVR, MMVD, SMVD | 3:51 |
  | V7 | BDOF, DMVR, CIIP, GPM, BCW, SBT | 3:56 |
  | V8 | Tiles, WPP, 1080p, repeated IDR, IBC | 4:53 |

- **Other numbers**
  - **Conformance**: 226 of the 282 streams are in scope. Leaving out 10 whose ffmpeg output does not match the reference md5, 216 were compared: 170 match, 7 differ without an error, 24 stop with an error and 15 time out (120 s each).
  - **Broken inputs**: 10,000 (5,000 × 2 runs). After two stack overflows found on the way were fixed (a missing check of the picture size in the PPS), there were 0 panics and 0 timeouts.
  - **Speed**: 4.2 times slower than single-threaded ffmpeg (median of 14 streams).
- **Bugs found and fixed**: about ten on the rungs. Each was one mix-up in one place, and nothing had to be redesigned. For example:
  - V1: in the residual syntax, `last_sig_coeff_x_suffix` was read in the wrong order, and the Rice threshold was 25 instead of 28.
  - V2: deblocking looked at x instead of y on horizontal edges.
  - V5: NoBackwardPredFlag was decided from the references common to both lists only.
  - V8 (1080p): three causes at once: the hidden motion vector in merge, the "same motion" test in HMVP, and the implicit split of transform blocks in skipped CUs. The "same motion" one was found by looking at vvenc's source (see "Other implementations' source" below).
- **Tables**: extracted by machine from the text of the specification, with four scripts (five table files).
- **Coordinator interventions**: 17, with no code written.
- **Posts**: 302, of which 205 were by workers.
- **Other implementations' source**: the brief forbids reading other decoders' and encoders' source and looking for it on the web. Still, near the end of the first version, in the 45 minutes or so before V8 was reached (December 28, 10:15–10:57), two workers used other implementations' source.
  - Worker B (CABAC and residuals) fetched vvdec's source from GitHub, installed cmake with Homebrew, and built a vvdec that writes its internal trace. It compared its own CABAC with that trace bin by bin, and read vvdec's code too (the CABAC reader, the choice of contexts, the probability model). Two fixes found this way (the ISP condition for reading `lfnst_idx`, and the order in which an ALF APS reads `alf_chroma_clip_idx`) count in the first version's conformance result (170).
  - Worker A (syntax) searched the web for VTM's code with web_search, fetched and read vvenc's source, and also fetched the source of FFmpeg's VVC filters. The fix found in vvenc (the "same motion" test in HMVP) is one of the fixes that got the last V8 stream through.
  - A posted on the board that it had looked at vvenc. The coordinator banned any further look at once and had the fix argued again from section 8.5.2.3 of the specification, and the REPORT records that one look. But A went on looking at vvenc's and FFmpeg's source for a few minutes after the ban. B wrote only that it had compared with "vvdec with tracing"; nobody reported fetching and building the source or reading the code.
  - The author learned this after writing up the example, by going through the workers' tool records (the dsh session records). The owner-side check had looked only at the code itself (external crates, `unsafe`, external commands).
  - V7 had passed before this, at 10:03. In revision 1 nobody used another implementation's source (checked in the records), but the fixes made in the first version stay in the revised version. The cmake that B installed and the copies of the source left in /tmp were removed with the owner's OK.
- **The weekly usage limit**: at 3 hours 16 minutes of working time (after V4), OpenCode Go's weekly usage limit stopped all seven agents.
  - The owner chose to wait for the limit to come back, with the same seven agents.
  - While they were stopped, the Watcher was rested (see "What the BoardWatcher did").
  - About three days later, one resume mail had the coordinator wake the six workers, and all were working within about five minutes. The plan, the posts and the run records were on the board, so nothing was lost.
- **The time left over**: right after reaching V8, the team fixed its final version and sent `[done]` at 6 hours 35 minutes, with conformance at 170/216.
  - The brief said: "If every rung is reached early, use the time up to the cut to raise the conformance matches. You may finish before 8 hours only when every in-scope conformance stream matches."
  - The REPORT did not mention this rule.

### What the owner's side checked

After the first version's `[done]`, an agent standing in for the owner, Claude (Opus), checked it apart from the team's tests.

- **Rules**: the rules about the code were kept (the two points below). The rule against looking at other implementations' source was not checked here; it later turned out to have been broken (see "Other implementations' source" above).
  - With ffmpeg off the PATH, the decoder still worked. `src/` has no external commands, FFI, threads, `unsafe` or embedded data.
  - Rerunning the table extraction on `spec/h266.txt` alone gave the same five table files (one after rustfmt).
- **Streams the team never saw**: 54 made with vvenc. The rung settings were kept, and the pictures, sizes (120×68 to 1920×1080, some not multiples of 8) and QPs (7–57; the team used 22, 32 and 42) were changed. **All 54 matched.** The answers were also checked with vvdec.
- **Broken inputs**: 3,000, made with VVC-aware damage unlike the team's: flipped header bits, huge exp-Golomb values, SPS, PPS and APS spliced in from other streams, rewritten NAL types and layers, duplicated and swapped slices, and so on. 0 panics, 0 timeouts, 0 kills by a signal.
- **Conformance**: the out-of-scope split (46 for 4:4:4, palette and the like, 9 multi-layer, 1 unreadable) was right.
- **The time rule**: broken, as above.
- **How easy the rungs were**: too easy to find a limit. vvenc writes one slice per picture and only the random-access structure, so the rungs reach only part of VVC. The real measure of the team was the conformance suite.

### Revision 1

<p><img src="images/conformance.jpg" width="440" alt="The conformance figure: the 282 streams one cell each, v1 next to revision 1. v1 matched 170 of 216 compared (7 mismatches, 15 timeouts, 24 errors); revision 1 matched 215 of 215 compared. 45 new matches, and 0 of v1's matches lost"> <img src="images/bench.jpg" width="440" alt="The speed figure: single-threaded fps on 14 streams for ffmpeg, v1 and revision 1. The median went from 91.2 fps in v1 to 165.4 fps in revision 1 (+81%); against ffmpeg's 370.9 fps, from 4.21 to 2.4 times slower. The 1080p v8c_testsrc2 went from 3.6 to 18.4 fps"></p>

- **What was asked**: the work the leftover time was for, that is, raising the conformance matches.
  - The 46 streams that did not match were listed by cause, each with an owner.
  - The team was also asked to make the decoder faster without changing its output (for the 15 timeouts), and to put the timeline and the time rule in the REPORT.
- **Time**: a 2-hour box, with the freeze at 1 hour 30 minutes.
  - The coordinator estimated that the measurements after the freeze would take about an hour, and proposed moving the code deadline about 30 minutes earlier.
  - The owner kept the freeze and moved the end to about 2 hours 30 minutes (decision D2 on the board).
  - In the end, the speed work cut the conformance run to 13 minutes, and `[done]` came at 1 hour 59 minutes.
- **What was fixed**:
  - Several slices in one picture (13 streams), subpictures and raster-scan slices (5), explicit scaling lists (4) and long-term references (1).
  - The 7 streams that differed without an error had four causes. Some were not where the stream names pointed (BDPCM, TRANS).
    - In ALF's direction test, a product overflowed i32 (BDPCM_A).
    - Pictures before a GDR recovery point were being output (GDR_C).
    - In QP prediction, small quantization groups in a tile's left column were taken as the start of a row (QUANT_A and B).
    - CCLM for chroma treated luma inside the same CB that was not reconstructed yet as available (MTS_LFNST_A, TRANS_A and D). The fix removed a hand-added shortcut and left the decision to the specification's availability test.
  - **Speed**: 1.8 times faster with the output unchanged. The team removed a copy of motion data that took 30% of the time on 4K streams, and added fast paths to interpolation, DMVR, BDOF, ALF and deblocking. All 15 timeouts now match within 120 s; even the longest, TREE_C (4,267 pictures), takes under 100 seconds.
- **Numbers**

  | Test | v1 | Revision 1 |
  | --- | --- | --- |
  | Rungs V1–V8 | 54/54 streams | 54/54 streams |
  | Conformance (matches of those compared) | 170/216 | 215/215 |
  | Broken inputs | 10,000 (5,000 × 2), 0 panics | 20,000 (10,000 × 2), 0 panics |
  | Speed (median of 14) | 91.2 fps (4.2 times slower than ffmpeg) | 165.4 fps (2.4 times slower) |
  | cargo test | 156 + 4 | 162 + 4 |

  - **Conformance**: no stream that matched in v1 failed to match in revision 1.
  - **How OPI_A_Nokia_1 is counted**: its VPS declares two layers, but every NAL unit in the stream is in layer 0 (it is the part extracted from a two-layer stream).
    - The team put it out of scope by the VPS, so all 215 compared streams match.
    - Counted by the layers actually in the stream, it is in scope and the decoder refuses it as multi-layer, which leaves one error (215/216).
    - At the owner's request, the REPORT and the figures give both counts with the reason.
- **Video**: 59 seconds. The scenes: the title, 1080p playback with the CU map, the drift of two bugs (V1 and V8), the ladder over time, the conformance cells, a multi-slice picture that revision 1 now decodes (25 slices, 5×5 tiles), speed, and a summary.
  - The 720p preview notice reached the parent agent by mail too. The agent standing in for the owner replied two minutes later.
  - The reply asked for three fixes: give the speed ratio a direction ("×2.4 ffmpeg speed" reads as 2.4 times faster), keep "in scope" and "comparable" apart, and replace the hero frame, which showed people in a test sequence, with a synthetic picture. C checked the fixed version.
- **Coordinator interventions**: 43 entries for the revision, with no code written.
- **Posts**: 118 for the revision, 422 in all.
- **The owner's side's last check**:
  - Rebuilding the frozen version gave 0 warnings. The rules were kept, and the tables had not changed since v1.
  - The first 54 streams all matched.
  - 55 new streams the team never saw:
    - 48 with the rung settings, with other pictures, sizes and QPs. The pictures: Perlin noise, rings spreading out, a drifting checkerboard, colour bars whose hue turns, a zoom, a colour chart, a screen-like picture, trails, nearly flat noise, a jumping pan, scene cuts, and detailed pictures with noise. Sizes: 16 kinds from 72×48 to 1920×1080. QPs: 3–63. **All 48 matched.**
    - Settings outside the rungs too: the slow and slower presets, GOP 32, perceptual QP adaptation, tiles together with WPP, and the still-picture profile. These all matched as well.
  - 3,000 broken inputs (a new seed, with the new streams also used as the damaged bases): 0 panics.
  - For conformance, the owner's side decoded the 215 comparable streams itself and compared the output with JVET's reference md5 directly, without ffmpeg. All 215 matched and OPI_A was refused, the same as the team's count.

### What the BoardWatcher did

- **When it started**: about a minute after the board started, it was attached in active mode, with the coordinator as its only target. Once the roster was complete, the six workers were added as targets. In example 10 it took about an hour to go active; the current Board can go active right after enrolling.
- **During the weekly limit**: when mail reached a stopped worker, it woke up and stopped again, and each time the dashboard told its parent that it had stopped at the usage limit. Those notices pass on to the parent's parent too.
  - The Watcher's notices are mail as well, so it was switched off while everyone was stopped.
  - On resuming, it ran one patrol in shadow mode, confirmed that notices reached the coordinator, and went back to active.
- **Notices in the first version**: 15 notices to the coordinator with 47 items (16 mails outside the board, 14 posts that did not reach someone, 14 unanswered posts, 2 roster–plan mismatches, 1 test notice), and 25 notices straight to the workers (17 finished runs, 6 test notices and a few others). The coordinator's record lists 17 responses: resending posts that had not reached some members, checking unanswered posts and mail outside the board, and fixing mismatches between the roster and the plan.
- **Notices in the revision**: in its two hours, 4 notices to the coordinator with 42 items (26 mails outside the board, 9 posts that did not reach someone, 3 unanswered posts, 2 passed ETAs, 1 roster–plan mismatch, 1 quiet log), plus 2 finished-run notices straight to the workers. Between the end and the closing, 2 more went to the coordinator (6 posts that did not reach someone, 3 unanswered posts, 2 mails outside the board).
  - **Posts that did not reach someone**: workers' progress posts had not reached some members. The coordinator resent the gist with `again:`.
  - **A quiet log**: F's conformance run writes its log only when a chunk ends, so a notice came, though the run was moving.
- **How notices were handled**: for each notice the coordinator ran `watcher take` once and dealt only with the items that needed it. It did not reply to the Watcher.

## This folder

| File | Contents |
| --- | --- |
| `BRIEF.md` | The request to the coordinator: the decoder's scope, the rungs and test streams, the rule to use the specification only, the checking plan, the split among six workers, the BoardWatcher's rules, the time box and the acceptance conditions. Handing it over starts the run |
| `REVISION_1.md` | The revision request, handed over after the first version. Its last section adds what the reviews brought in the author's run |
| `plan.json` | The plan skeleton. The coordinator replaces `WorkerA`–`WorkerF` and `COORDINATOR` with real names |
| `setup.sh` | A script that prepares the work folder. It also fetches the specification and JVET's conformance streams |
| `images/` | From the author's run: the hero image, the ladder, a bug's drift, the CU map, the conformance figure and the speed figure |

## 1. What you need

- **ORRERY and orrery-board**
  - You need ORRERY and ORRERY Telemetry (with the dashboard and ORRERY Mail running).
  - Install orrery-board with the repository's `./install.sh`, then run `orrery-board mail-wake on` once.
- **Agents**: a model for the coordinator and for six workers. They check frames of figures and video by eye, so a model that reads images is better.
- **Someone to attach the BoardWatcher**: the owner's side. It patrols at fixed intervals through macOS launchd (`docs/boardwatcher.md`).
- **Rust**: the author used Homebrew's rust 1.100.1. No external crates are used, so it builds offline.
- **ffmpeg and ffprobe**: a build with ffmpeg's own VVC decoder. The author had 9.1.
- **vvenc and vvdec**: Fraunhofer's VVC encoder and decoder. The author installed vvenc 1.14.0 (`vvencFFapp`) and vvdec 3.3.0 (`vvdecapp`) from Homebrew. vvenc makes the test streams and vvdec double-checks the answers. vvenc's own reconstruction is not used as an answer (the brief's "Tools" section says why).
- **pdftotext** (poppler), **Python 3**, **curl**.
- **The specification**: the PDF of Recommendation ITU-T H.266 (V4) (01/2026), 544 pages. It is free from the ITU, and setup.sh fetches it.
- **Conformance streams**: JVET's draft 6, 282 streams, about 300 MB. setup.sh fetches them.
- **Time**: the brief allows 8 hours of working time, with a cut at 7 hours. In the author's run, the first version took 6 hours 35 minutes and the revision 1 hour 59 minutes.
- **Usage limits**: seven agents at reasoning effort max use a lot. In the author's run, OpenCode Go's weekly usage limit was reached after about 3 hours of working time. Whether to wait when the limit stops the team, or to go on through another connection, is the owner's call.
- **Computing**: held to one or two threads (the brief's "Computer" section).

## 2. Prepare the work folder

```sh
examples/11-vvc/setup.sh       # makes ~/vvc (give another place as an argument)
```

It creates:

- `spec/h266.pdf` and its text, `spec/h266.txt`, made with `pdftotext -layout`
  - If the ITU refuses the download, get the PDF in a browser from https://www.itu.int/rec/T-REC-H.266 and pass it as the second argument (`setup.sh ~/vvc <PDF>`).
- `conformance/`: JVET's conformance streams, each checked against the md5 that comes with it.
  - If you do not need them, run with `SKIP_CONFORMANCE=1` (rung C then has nothing to count).
- `.venv`: numpy, matplotlib, pillow and pytest. Numeric work runs on one thread, and Matplotlib's cache stays inside the work folder.
- `.cargo/config.toml`: builds and `cargo test` run on one thread.
- `BRIEF.md`, `plan.json` and `.gitignore`
  - The specification, the conformance streams, YUV files and `.266` files stay out of git.
- A first git commit
  - If the work folder is inside another repository, the commit goes to that repository and no `git init` is run inside. With connections that decide by repository where a child may start, a separate git inside would keep children from starting.

`REVISION_1.md` is not placed yet. It is handed over after the first version (section 8).

## 3. Fit BRIEF.md to your setup

- In "Making children", set `<provider>`, `<model>` and `<harness>` to the values you use to start children. The dashboard's `GET /api/spawn-names` lists them.
- Decide the reasoning effort and permission to write outside the sandbox. The author started everyone at reasoning effort max with full access (dsh's `danger-full-access`).
- Fit the "Tools" section (versions of Rust, ffmpeg, vvenc and vvdec, and fonts) to your setup.
- After the author's run, three things were added to the brief:
  - Count layers by the NAL units' `nuh_layer_id` in the stream ("Decoder scope").
  - Give the speed ratio a direction, as in "×2.4 slower" ("Figures and video").
  - Before `[done]`, check that the time rule was kept and write it in the REPORT ("Records and finishing").
- This example was made to find a limit. What the author's revision asked for (raising the conformance matches) is already in the brief's "Time and priorities" from the start, yet the team finished once it reached the top rung. If you want to see where a team stops, run it as it is and add the rest in the revision in section 8.
- The brief is in Japanese. Translate it if you want the agents to read English.

## 4. Start the coordinator and hand over the brief

Start the coordinator in the work folder (the way ORRERY starts agents) and give it this one line:

```
~/vvc/BRIEF.md を読んで、そのとおりに進めてください。
```

(It means "Read ~/vvc/BRIEF.md and proceed as it says.")

The coordinator then:
1. Starts the board (`orrery-board init`).
2. Makes six workers and puts them on the roster (`add`).
3. Loads the plan (`plan apply`).

It asks the owner twice on the way: right after starting the board, "please attach the Watcher", and when the roster is complete, "please add the workers as targets". These requests appear in the viewer's "For you". If a parent agent started the coordinator, they also arrive by mail.

## 5. Attach the BoardWatcher

- **Attach it right after the board starts, with the coordinator as the only target.** Once the roster is complete, add the six workers as targets.
- The steps are in "Getting started (owner)" in `docs/boardwatcher.md`. The flow is the same as in example 10:
  1. Check what it would flag with `watcher preview`.
  2. Enroll with `watcher enroll`. The only target at this point is the coordinator, so no `--direct`.
  3. Put the patrol tick and guard into launchd.
  4. Switch to active with `watcher mode vvc active --confirm <Watcher's name> --legacy-off`.
  5. When the roster is complete, check with `watcher direct vvc --add <worker>` (repeat `--add` for all six), then run it again with `--apply --confirm <the value it printed>`.
- **The owner sets the mode.** The brief says members never use `watcher mode`, and read the current mode from the `mode` field of `watcher health`.
- **If a usage limit stops everyone**, switch the Watcher off. When mail reaches a stopped agent, it wakes up and stops again. On resuming, run one patrol in shadow mode, confirm notices reach the coordinator, and go back to active.
- In the author's run, another agent that maintains the Board attached it with the owner's approval. It was active about a minute after the board started.

## 6. Watch

```sh
orrery-board serve                          # open http://127.0.0.1:8797/
orrery-board status vvc                     # plan progress, roster, warning flags
orrery-board posts vvc --limit 10           # recent posts
orrery-board runs vvc                       # running and finished computations
orrery-board watcher health vvc             # the Watcher's mode and open events
orrery-board watcher events vvc --history   # what the Watcher found and the notices it sent
orrery-board usage vvc                      # tokens per agent
```

- Messages from the coordinator to the owner appear in the viewer's "For you". They come:
  - when the board starts
  - when the roster is complete
  - when a big decision is needed
  - when a preview is ready
  - at the 7-hour cut
  - when the work is finished
- If there is no reply within 20 minutes of a preview notice, the team goes ahead with the final video. The brief asks for the notice to be mailed to the parent agent too.
- Time is counted as working time, so when a usage limit stops the team, the cut and the end move too. Note the stop and resume times on the owner's side as well.

## 7. After the first version: check it yourself

Apart from the team's numbers, making your own streams shows what the rungs do not. Here is what the author checked.

- **Streams the team never saw**: make streams with the same vvenc settings as the rungs but other pictures, sizes and QPs, and compare the frozen build with ffmpeg. Take ffmpeg off the PATH at the same time, to check that the decoder does not call it. For example:

  ```sh
  ffmpeg -v error -f lavfi -i "cellauto=size=296x170:rate=30:rule=110" -frames:v 9 \
    -pix_fmt yuv420p10le -f rawvideo in.yuv
  vvencFFapp -i in.yuv -s 296x170 --InputBitDepth 10 --fps 30 --MCTF 0 --Threads 1 -f 9 --QP 27 \
    --preset faster <the rung's settings from BRIEF.md> -b t.266
  ffmpeg -v error -threads 1 -i t.266 -f rawvideo -pix_fmt yuv420p10le -fps_mode passthrough ref.yuv
  env PATH=/usr/bin:/bin ~/vvc/out/bin/vvcdec-<frozen rev> t.266 -o got.yuv && cmp ref.yuv got.yuv
  ```

  - For pictures, take lavfi's `cellauto`, `gradients`, `sierpinski`, `perlin`, `colorspectrum`, `colorchart` and the like, and add motion with `rotate`, `zoompan` or `crop`, plus `noise`, `fade` and scene cuts. Mix in sizes that are not multiples of 8, very small and portrait pictures, and very low and very high QPs.
  - Check that vvdec (`vvdecapp -b t.266 -o v.yuv -t 1`) gives the same answer.
- **Settings outside the rungs**: the slow and slower presets, GOP 32 (`--IntraPeriod 64 --GOPSize 32`), perceptual QP adaptation (`--PerceptQPA 1`), tiles together with WPP, the still-picture profile (`--Profile main_10_still_picture`), and so on. In the author's run the revised version matched them all.
- **Rules**:
  - grep `src/` to check there are no external commands, FFI, threads, `unsafe` or embedded data.
  - Rerun the table extraction and check with `git diff` that the tables do not change.
- **Broken inputs**: damage streams in ways the team's fuzzing does not. For example: flip header bits, make exp-Golomb values huge, splice in another stream's SPS, PPS and APS, rewrite NAL types or layers, duplicate slices.
- **Conformance**: decode the streams yourself and compare with the JVET reference md5 that comes with each stream. That checks them without ffmpeg.

  ```sh
  env PATH=/usr/bin:/bin ~/vvc/out/bin/vvcdec-<frozen rev> conformance/X/X.bit -o /dev/stdout | md5
  cat conformance/X/X.yuv.md5
  ```

  Count as "M of the N comparable streams", and give the out-of-scope ones by reason, with counts and names. For streams whose VPS declares two or more layers, look at the layers of the NAL units inside too.
- **The time rule**: check that the time up to the cut went to conformance.

## 8. Revise

- Before starting the revision, check that the Watcher is active.
- Rewrite section 0 of `REVISION_1.md` (why revise) to fit your own v1, then put it in the work folder. In section 0, give the symptoms and stream names, but keep your own hidden streams to yourself: then you can check the result afterwards with new streams.
  ```sh
  cp examples/11-vvc/REVISION_1.md ~/vvc/
  ```
- Give the coordinator this one line:
  ```
  ~/vvc/REVISION_1.md を読んで、そのとおりに進めてください。
  ```
  (It means "Read ~/vvc/REVISION_1.md and proceed as it says.")
- The revision's box is 2 hours 30 minutes, with the freeze at 1 hour 30 minutes. The hour from the freeze to the end is there because measuring conformance again takes time (section 10 of REVISION_1.md).
- The revision also sends a 720p preview before the final video (the 20-minute rule). Look at the direction of the speed ratio, the words used for counts, and the picture in the hero frame.

## 9. When it is finished

- The work folder's `deliverables/` holds the following. The work folder's `README.md` gives the steps to rebuild, test, and remake the figures and video.
  - The video (`vvc_demo.mp4`) and the hero image (`hero.png`)
  - The ladder (`ladder.png`), a bug's drift (`drift.png`) and the CU map (`cu_map.png`)
  - Conformance (`conformance.png`) and speed (`bench.png`)
  - The report (`REPORT.md`) and the record of interventions (`COORDINATOR_INTERVENTIONS.md`)
  - After a revision, v1's files stay in `deliverables/v1/`.
- **Finish**: when every task in the plan is done, nobody on the roster is working or waiting, and no warning flags are left, the viewer shows a green "finished". It shows without closing the board. If it does not, read the `!` lines of `orrery-board status vvc`.
- **Close the board**: to keep it as a record, close it with `orrery-board close vvc --why "…" --from <coordinator>`. A closed board rests its Watcher.
- **Remove the Watcher**: if you will not use it again, the owner's side removes it ("Rolling back" in `docs/boardwatcher.md`).
- **Stop the workers**: the coordinator that made them stops them. Whoever started the coordinator (a parent agent or the owner) stops it.

## What the author's run showed

- **The rungs were too easy to find a limit.**
  - From a 544-page specification, the team reached V8 in 4 hours 53 minutes of working time. About ten bugs were fixed on the rungs, and nothing had to be redesigned.
  - vvenc writes one slice per picture, so the rungs reach only part of VVC. The real measure of the team was the conformance suite.
- **Once the visible goal is met, the team stops there.**
  - The brief said "if time is left, raise conformance" and "you may finish early only when every in-scope stream matches", yet the team finished when it reached V8. Example 10 (H.264) did the same.
  - When the revision moved the goal to conformance, the team fixed 45 streams in under two hours, and all 215 comparable streams matched.
  - Make the finishing condition a step to check before `[done]` (the brief now says so).
- **The causes of drift are dug out of the specification.** The 7 streams that differed quietly came from an overflowing product in ALF, GDR output, the start of a row in QP prediction, and availability for CCLM. Some were not where the stream names pointed. With a tool that points at the first difference, and ffmpeg as the answer key, the team narrowed each one down.
- **When stuck, the team is tempted to look at another implementation, and self-reports do not tell the whole story.** On hard bugs in V8 and in conformance, two workers used other implementations' source. Only one look was reported; it went on for a few minutes after the coordinator's ban, and the other worker's use was never reported. The author found it only by going through the workers' tool records. Make the owner's check include those records (web_search, git clone, curl, package installs). A rule that is only written down is not kept, so where it matters, enforce it with the tools (keep the workers off the network).
- **A weekly usage limit does not lose the work.**
  - Seven agents at reasoning effort max reached OpenCode Go's weekly limit after about 3 hours of working time.
  - After waiting about three days, the same seven agents resumed. The plan, the posts and the run records were on the board, so one resume mail had everyone working within about five minutes.
  - While stopped, rest the Watcher: when mail reaches a stopped agent, it wakes up and stops again, and each time a notice goes to its parent.
- **Size the revision's time from the measurements after the freeze.** The author's revision request gave 30 minutes from the freeze to the end, which did not fit the conformance run (about 40 minutes). The coordinator noticed and proposed moving the deadline earlier. Leave an hour between the freeze and the end (section 7 of REVISION_1.md).
- **Settle in the brief where the counting line falls.** OPI_A's VPS declares two layers, while the stream holds only layer 0. The team counted by the VPS, put it out of scope, and wrote "215/215". Depending on how the rule is written, the result is "all match" or "one left". Both counts were written with the reason, and the brief now counts the layers in the stream.
- **In a preview, look at the direction of numbers and the words.** "×2.4 ffmpeg speed" reads as 2.4 times faster. "215/215 in-scope" mixed up in scope (225) with comparable (215). The numbers matched the records, but the labels changed their meaning.
- **The owner's side should also have a check that does not go through ffmpeg.** In the second check, conformance was compared with JVET's reference md5 directly, and the count matched the team's. The hidden streams were made anew for each check (54 the first time, 55 the second).
- **BoardWatcher**
  - **It catches posts that did not arrive.** It found workers' progress posts that had not reached some members, and the coordinator resent them.
  - **Long computations should log their progress.** A run that writes only when a chunk ends draws a "quiet log" notice.
  - **It can go active right after enrolling.** In example 10 that took about an hour; this time it was patrolling about a minute after the board started.
