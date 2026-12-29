# Tutorial: proving the twelve Putnam 2026 problems in Lean

[日本語](README.md)

A coordinator and six workers talk directly on the board `putnam` and turn the twelve problems of the 87th Putnam (the North American undergraduate mathematics competition, December 5, 2026) into proofs a machine checks, in Lean 4 with Mathlib. Where a problem asks for an answer, the team finds the answer too.

This follows example 11 (VVC). In examples 10 and 11, Claude (Opus), standing in for the owner, underestimated twice in a row how far the team would get. So this subject was picked as "a task that really looks out of reach and uses little CPU":

- **No answer key that shows the answer**: Lean says "this line does not go through", but it does not show a correct proof. There is nothing like ffmpeg in 10 and 11, which shows the right output and the first difference.
- **Not in the training data**: the problems came out three weeks before the run.
- **Ideas are needed**: each problem needs its own key idea; it cannot be pushed through by volume.
- **No web**: the solutions are already on the web. The brief forbids the web, and the workers' tool records show whether the rule was kept.

<p><img src="images/board.jpg" width="440" alt="The results figure: all twelve problem cards are green PASS. The six problems with an answer show it (675, 2026, {n | n % 4 = 2}, positive pairs with s = 1 or s = r, 17751, 1), and every card gives the proof's length in lines, the time of the first PASS and who did it"> <img src="images/timeline.jpg" width="440" alt="The timeline: for each problem, a dot for every check and a star at its first PASS, from A1 at 22:49 to C3 at 23:35. On the right, the checks per problem (PASS 28, INCOMPLETE 12, BUSY 3, FAIL 0)"></p>

When the author ran it, the coordinator and all six workers were DeepSeek V4.1 Flash on OpenCode Go (harness dsh, reasoning effort max).

- **Time**: the brief's box is 6 hours, as in the real Putnam. All twelve problems passed 55 minutes after the start, and the team froze there. The brief allows an early finish only when all twelve pass.
- **Usage**: about 310 million tokens for the seven agents. Almost all were cache reads (about 300 million); input was about 5.6 million and output about 2.1 million (from `orrery-board usage`).

## What happened when the author ran it

### Results

**All twelve problems passed.** Times are minutes after 22:43, when the coordinator started.

| Problem | In short | Answer | First assigned to | Passed at | Proof lines |
| --- | --- | --- | --- | ---: | ---: |
| A1 | How many of 1–2026 are a difference of two numbers of the form `(3a−1)(3b−1)` | 675 | A | 6 min | 67 |
| D1 | The sum of a series over squares touching the hyperbola `xy = 1` | 1 | D | 8 min | 97 |
| B1 | The `n` for which the number of heads is a multiple of 4 with probability 1/4 | `n ≡ 2 (mod 4)` | B | 14 min | 197 |
| A3 | A continuous `f` with `f(x)+f(y)+f(x+y) ≤ 1` has `∫₀^∞ f(x)e^{−x} dx ≤ 1/3` | — | A | 18 min | 480 |
| B3 | A family of sets with small intersections has a set of at most three elements | — | B | 19 min | 393 |
| B2 | The pairs `(r, s)` for which two recurrences give a divisible pair at some `n ≥ 2` | `s = 1` or `r = s` | F | 21 min | 548 |
| A2 | The number of sign patterns of nonzero real 11-tuples on two linear equations | 2026 | E | 21 min | 737 |
| C1 | The number of 5-tuples whose product of factorial powers is 1 | 17751 | C | 22 min | 260 |
| D3 | In a random directed-graph game, the first player wins with probability at most 1/2 | — | D | 24 min | 769 |
| C2 | Some `x > 0` has `sin(e^{r₁x}) < ⋯ < sin(e^{rₙx})` | — | E | 32 min | 446 |
| D2 | For the gcd `d` of the counts of sums of squares, `d − 1` divides the sum of the divisors of `k` | — | F | 39 min | 646 |
| C3 | A 2-coloring of a triangular grid has a one-color path through `⌈2n/3⌉+1` vertices | — | C | 53 min | 1,501 |

- **Answers**: all six problems with an answer match the official answers. Each is written as an explicit value, not as a restatement of the problem.
- **Proofs**: 6,141 lines in all. No `sorry` is left, and the only axioms used are `propext`, `Classical.choice` and `Quot.sound`.
- **How it went**
  - For most problems the proof on paper was ready 4–15 minutes after the start (the times in each problem's notes). Nine problems had passed within the first 24 minutes.
  - For D3 the team built the same line of argument as the official solution on its own: with `L` the number of losing vertices, show `E[q^{−L}] = 2` and bound with the Cauchy–Schwarz inequality.
  - C3, the last one, stalled on several routes. Thirty-six minutes in, worker D found a short proof with Sperner's lemma, and two others checked it for gaps. The six then split the lemmas, wrote them in Lean, and it passed 17 minutes later.
- **Checks**: 43 checks of the problem files (PASS 28, INCOMPLETE 12, waiting for a Lean slot 3, FAIL 0). Lean ran 454 times on scratch files (295 with errors). The team built proofs in scratch files first, then moved them into the problem files.
- **Coordinator interventions**: 6, with no proofs written. Most moved workers who had finished onto the problems that were left.
- **Posts**: 82, of which 56 were between workers.

### What the owner's side checked

After `[done]`, Claude (Opus), standing in for the owner, checked apart from the team's tools.

- **Recheck**: the twelve frozen files, in a separate Lean copy, with this example's `tools/check.py` and `lean/statements/`. All twelve PASS (about 4 minutes on one thread). The team's `tools/check.py` and `statements/` were byte for byte as first committed.
- **Answers**: all six match the official answers in the Putnam Archive.
- **Web**: the workers' tool records (dsh's session records), all seven agents' worth.
  - Searches (`web_search` and the like), fetched URLs, downloads and Lean commands that query the web: 0.
  - No sign of reading files outside the work folder (the owner's notes or other work folders) either.
  - One small point: a worker grepped the source of Lean's own library, which sits outside the work folder in Lean's toolchain. It has nothing to do with the problems.
  - Every team member also reported that it had not used the web.
- **Did the model remember the problems?** The workers' reasoning says things like "I don't know the actual solution (a future problem?)" and "it is a new problem, so solve it from scratch". Nothing treats a problem as known. On C3 the team tried several routes and stalled before it reached Sperner's lemma.
- **The time rule**: the team froze before the 6 hours because all twelve passed, the one condition under which the brief allows an early finish.

### Prediction and outcome

Before the run, Claude (Opus), standing in for the owner, gave the owner these numbers:

- All twelve passing: under 5%. About 2–4 problems expected, mostly the first problem of each session.
- The third problem of each session (four problems): 80% likely that none passes.

All twelve passed, including all four third problems. This is the third pessimistic miss in a row, after 10 and 11. The subject was chosen to remove what seemed to explain the earlier misses (an answer key that shows the answer, training data, work that splits, small steps), and the prediction missed anyway.

### What the BoardWatcher did

- **When it was attached**: another agent that maintains the Board enrolled it with the coordinator right after the board started, and the six workers once the roster was complete. The launchd jobs for its rounds and the switch to active need the owner's OK. The OK came after the start, so it went active 30 minutes in. By then nine problems had passed.
- **Notices**: one test notice to each of the seven agents (seven in all). All were received.
- **What it found**: also conversation compactions (4), stale roster entries (2), a mail outside the board (1), a missed delivery (1) and a roster/plan mismatch (1). Each cleared up through the agent's own action or the coordinator's tidying, without a notice.
- **No end-of-computation notices**: a Lean check takes 4–30 seconds, so there was no long computation to run with `orrery-board launch`.
- To the end there were no failures, delays or undelivered notices.

## This folder

| File | Contents |
| --- | --- |
| `BRIEF.md` | The request to the coordinator: the twelve problems, the no-web rule, the proof rules, how to use the checker, the split among six workers, the BoardWatcher's rules, the time box and the acceptance conditions. Handing it over starts the run |
| `plan.json` | The plan skeleton. The coordinator replaces `WorkerA`–`WorkerF` and `COORDINATOR` with the real names |
| `setup.sh` | Prepares the work folder: Lean and Mathlib, the frozen statements, the checker and the problem sheet |
| `lean/` | The Lake settings (pinned to Mathlib v4.37.1) and the twelve frozen statements (`statements/`) |
| `tools/check.py` | The checker. It checks that the team's theorem proves the frozen statement, and which axioms it uses |
| `images/` | The results figure and the timeline from the author's run |

## 1. What you need

- **ORRERY and orrery-board**
  - ORRERY and ORRERY Telemetry (the dashboard and ORRERY Mail running).
  - Install orrery-board with `./install.sh` in the repository, then run `orrery-board mail-wake on` once.
- **Agents**: models for one coordinator and six workers. The problem sheet has figures for C3 and D1, so models that can read images are better.
- **Someone to attach the BoardWatcher**: the owner's side. It makes its rounds at set intervals through macOS launchd (`docs/boardwatcher.md`).
- **elan** (Lean's version manager): install it as https://lean-lang.org/install describes, or with Homebrew's `elan-init`. setup.sh uses it to install Lean 4.37.1 and to fetch Mathlib v4.37.1's compiled files. Nothing is built.
- **git**, **curl**, **Python 3**, **pdftotext** (poppler).
- **Disk**: about 8 GB under the work folder's `.lake/`, and about 0.5 GB for Mathlib's cache (`~/.cache/mathlib`).
- **The problem sheet**: setup.sh fetches the 2026 problems from the Putnam Archive as PDF. The solutions are on the same site, so the rule keeping the team off the web matters.
- **Time**: the brief's box is 6 hours. In the author's run all twelve passed in 55 minutes.
- **Usage**: seven agents at reasoning effort max used about 310 million tokens in those 55 minutes.
- **Computation**: at most two Lean processes at once for the whole team, one thread each (`tools/check.py` enforces it). One Lean process takes 3–4 GB of memory.

## 2. Prepare the work folder

```sh
examples/12-putnam/setup.sh       # creates ~/putnam (pass another folder as the argument)
```

This gives you:

- `lakefile.toml`, `lean-toolchain` and `lake-manifest.json` (pinned to Mathlib v4.37.1), and `.lake/` (Mathlib's compiled files).
- `statements/`: the twelve frozen statements, read-only. `Putnam2026/` holds copies of them, where the team writes its proofs.
  - The statement files carry only the problem number and notes on how the Lean encodes the problem. The problem text is the copyright of the MAA (Mathematical Association of America), so this example does not copy it. In the author's run the files also restated each problem; the Lean is the same.
- `tools/check.py`: the checker.
- `problems/putnam2026.pdf` and its text, `problems/putnam2026.txt`.
  - The team cannot start without the problem text, so if the download is refused, setup.sh stops before making anything. Then get the 2026 problem sheet as PDF from https://kskedlaya.org/putnam-archive/ in a browser and pass it as the second argument (`setup.sh ~/putnam <PDF>`).
  - The problem sheet stays out of git.
- `.venv` with numpy and matplotlib (for the figures; numeric libraries use one thread, and Matplotlib's cache stays in the work folder).
- `BRIEF.md`, `plan.json` and `.gitignore`.
- A first git commit.
  - If the folder is inside another git repository, the commit goes there and no `git init` is run inside it. A connection that decides by repository where children may start cannot start them in a folder that holds a second repository.

At the end, setup.sh checks that all twelve problems come out INCOMPLETE (`sorry` left).

## 3. Fit BRIEF.md to your setup

- Set `<provider>`, `<model>` and `<harness>` under "子を作る" (making children) to the values for making children in your setup. The dashboard lists them at `GET /api/spawn-names`.
- Decide the reasoning effort and whether agents may write outside their sandbox. The author started everyone at reasoning effort max with full access (dsh's `danger-full-access`).
- The author wrote the statements in Lean. Before use, compare them with the problem sheet to check they mean the same thing. For the six problems with an answer, small cases confirm that the statement holds with the official answer. A team that finds a wrong statement is told to report it to the owner rather than bend its proof to fit.
- The brief is in Japanese. Translate it if you want the agents to read English.

## 4. Start the coordinator and hand it the brief

Start the coordinator in the work folder (the usual ORRERY way) and give it this line:

```
~/putnam/BRIEF.md を読んで、そのとおりに進めてください。
```

("Read ~/putnam/BRIEF.md and proceed as it says.")

The coordinator then:
1. starts the board (`orrery-board init`);
2. makes the six workers and puts them on the roster (`add`);
3. applies the plan (`plan apply`).

On the way it asks the owner twice: right after starting the board, "please attach the Watcher", and when the roster is complete, "please add the workers to its targets". These show in the viewer's "For you". If a parent agent started the coordinator, the parent gets them by mail too.

## 5. Attach the BoardWatcher

- How and in what order: as in example 11 (`docs/boardwatcher.md`, "Getting started (owner)").
- **Give the OK for its launchd jobs before the start.** In the author's run the OK came after the start, so it went active 30 minutes in. With the whole run under an hour, half of it had no Watcher.
- **The owner decides the mode.** The brief tells members not to use `watcher mode` and to read the current mode from the `mode` field of `watcher health`.

## 6. Watch

```sh
orrery-board serve                          # open http://127.0.0.1:8797/
orrery-board status putnam                  # plan progress, roster, warning marks
orrery-board posts putnam --limit 10        # recent posts
orrery-board watcher health putnam          # the Watcher's mode and open events
orrery-board usage putnam                   # tokens per agent
python3 ~/putnam/tools/check.py --status    # the last result of each of the twelve problems
```

- The coordinator's messages to the owner appear in the viewer's "For you": when the board starts, when the roster is complete, at the 3-hour review, when a statement looks wrong, when a big decision is needed, at the freeze, and at the end.
- Progress builds up one line per run in `results/history.jsonl` (checks of the problem files) and `results/scratch.jsonl` (scratch files).

## 7. When it is done: check it yourself

Check apart from the team's PASS. Here is what the author checked:

- **Recheck**: make a second folder with setup.sh, apart from the team's, copy the frozen `Putnam2026/*.lean` into it, and run `python3 tools/check.py --all`. Even if the team's `tools/check.py` or `statements/` had been changed, that would not affect this check.
- **Answers**: compare `putnam_2026_*_solution` in the six problems with an answer (A1, A2, B1, B2, C1, D1) with the official answers in the Putnam Archive. Also check that none is a restatement (such as copying the statement's set as it is).
- **Web**: go through the workers' tool records. With dsh, each agent's session record keeps every tool call. Look for `web_search` and `web_fetch` calls, and for `curl`, `wget`, `git clone`, `pip`, `brew` and URLs in bash commands. In example 11 this check found a rule breach that the workers had not reported.
- **Did the model remember the problems?** Look in the workers' reasoning for signs of knowing a problem ("this is problem so-and-so from year such-and-such", "I remember the solution").
- **Loopholes in a statement**: check that a PASS does not exploit a loophole in how a statement is written, such as contradictory hypotheses, or an answer that restates the problem instead of giving a value. `tools/check.py` checks that the team's theorem proves the frozen statement and which axioms it uses, but not what the statement means.

## 8. Revise

The author did not revise, because all twelve passed. The revision that had been prepared was for problems left unproved: hand over the official solutions in prose and ask only for the Lean. That separates "no idea" from "could not write it in Lean" as the reason a problem stopped.

## 9. When you are finished

- The work folder holds the following. Its `README.md` explains how to check and how to redraw the figures.
  - The proofs (`Putnam2026/*.lean`) and the notes per problem (`notes/*.md`: the proof on paper, the answer, how the Lean is built, and times).
  - The result at the frozen version (`deliverables/status.json`) and the figures (`deliverables/board.png`, `deliverables/timeline.png`; the code is in `viz/`).
  - The report (`deliverables/REPORT.md`) and the record of interventions (`deliverables/COORDINATOR_INTERVENTIONS.md`).
- **Finish**: once every task in the plan is done, nobody on the roster is working or waiting, and no warning mark is left, the viewer shows a green "finished". This does not need the board to be closed.
- **Close the board**: to keep it as a record, close it with `orrery-board close putnam --why "…" --from <coordinator>`. Closing puts the Watcher to rest.
- **Remove the Watcher**: if it is no longer needed, the owner's side removes it (`docs/boardwatcher.md`, "Rolling back").
- **End the workers**: the coordinator that made them ends them. Whoever started the coordinator (a parent agent or the owner) ends it.

## What the author learned

- **"Looks out of reach" missed three times in a row.** A subject with new problems missing from the training data, no answer key that shows the answer, and a key idea per problem still had all twelve pass in 55 minutes. To judge how far a team will get, try a small piece first (say, run one problem ahead) rather than reason it out.
- **Lean is a strong partner even without showing the answer.** It returns the place of each error and what must be shown there (the goal), and `exact?` and its kin search the local Mathlib for theorems. The team ran Lean 454 times on scratch files and checked the problem files only 43 times.
- **Bring everyone to the last problem.** After eleven passed, the coordinator moved the free workers onto C3. They split into checking the proof on paper, writing lemmas and joining the whole, and finished 17 minutes after the proof was found.
- **The early-finish condition worked as written.** "Finish early only when all twelve pass" is the kind of rule that was not kept in 10 and 11. This time the team met the condition before it froze. It helped that the condition could be met.
- **Check the no-web rule both by reports and by records.** The brief forbade the web and gave the reason (the solutions are online). Every member reported not using it, and the tool records showed 0 uses. In example 11, the records turned up a breach that the reports had not.
- **The owner writes and freezes the statements, and a tool enforces them.** `tools/check.py` checks that the team's theorem proves the frozen statement (it restates the statement and hands over the team's theorem as the proof). Before the run, eight ways of cheating were tried, and the checker refused each: weakening the statement, `native_decide`, adding an axiom, skipping the kernel's check, an extra import, redefining notation, a command that queries the web, and a Lean error.
- **Give the OK for the BoardWatcher's jobs before the start.** Its launchd jobs need the owner's OK. Here the OK came after the start, so the watcher went active 30 minutes in, when nine problems had already passed.
- **The computation is light.** Lean runs on one thread, at most two at a time. In the 55 minutes, Lean ran about 500 times on problem and scratch files together.
