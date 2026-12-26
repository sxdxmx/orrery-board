# Tutorial: a small SQL database from scratch in Rust

[日本語](README.md)

A coordinator and four workers talk directly on the board `tiny-sql` and build a small database that takes SQL, from scratch, with nothing but Rust's standard library. It has an SQL parser and executor, storage in a file of pages and B+ trees, and a write-ahead log (WAL) for recovery. The team then checks two things and turns what happens inside into a film:
- that it gives the same answers as SQLite, with 1,000,000 statements of differential fuzzing;
- that it never loses a committed transaction wherever it is killed, with thousands of forced crashes.

With SQLite to check its answers against, correctness here can be checked by machine. This is also the first example with the BoardWatcher, a watcher that uses no LLM.
- After the first version, an agent standing in for the owner, Claude (Opus), checked the database with tests of its own.
- It found three weak spots that the acceptance tests do not show, and asked for a revision to fix them.
- The revision ran under an active Watcher, one that sends notices.

<p><img src="images/movie-frame.jpg" width="440" alt="A frame of the film: on the left, the tinysql screen with tables of SELECT results; on the right, the B+ tree at the same moment, 15 leaves under the root, each with its fill bar nearly full"> <img src="images/validation.jpg" width="440" alt="The validation figure: 1,000,000 fuzzed statements with 0 differences, 2,432 of 2,432 crash points, 2,000 of 2,000 kill -9 runs, statement kinds generated, progress to a million statements, the bugs found and fixed, and the acceptance items"></p>

When the author tried it, the coordinator and all four workers were OpenCode Go models: DeepSeek V4.1 Flash, on the dsh harness, reasoning effort max.

- **Time**: about 3 hours to the first version, and about 2 hours for the revision.
- **Usage**: the five agents used about 700 million tokens in all. Almost all of it was cache reads (about 680 million), and the output was about 3.8 million (from `orrery-board usage`).

## Results of the author's run

### The first version

<p><img src="images/crash-frame.jpg" width="440" alt="A frame of the film: reopening after a kill -9 in the middle of a write. On the left, the recovered rows as JSON and a card reading .check ok, 346 rows survive. On the right, the WAL's page images as a grid: 214 committed images in green, 8 discarded half-written ones in grey"></p>

- **What was built**
  - About 15,000 lines of Rust (`src/`), with no outside crates and no `unsafe`.
  - The other tools: about 1,000 lines of Rust black-box tests, about 8,700 lines of Python checks, about 6,200 for figures and film, and about 800 for the speed comparison (counted after the revision).
  - The SQL covers tables, indexes, INSERT, UPDATE and DELETE, SELECT (joins, GROUP BY and HAVING, DISTINCT, ORDER BY, LIMIT) and transactions. Of the extras, DROP, INSERT … SELECT, CASE, IN (SELECT …) and count(DISTINCT …) were built too. Rows that do not fit in one page were not: a row goes up to about 4,000 bytes.
  - Storage uses 4096-byte pages, B+ trees for tables and indexes, and reuse of freed pages. The WAL holds page images, and opening a file recovers from it, checking a checksum on each image.
- **Checks** (on the final build)
  - **Differential fuzzing**: 1,000,000 statements from 10 seeds, with 0 differences from SQLite.
    - Two cases were left out, with the coordinator's approval, for a quirk of SQLite 3.54: under one condition, SQLite returns a REAL holding an integral value as an INTEGER.
  - **Forced crashes**: the team crashed the database at every one of the 1,453 writes and fsyncs, and again with each page half written. All 2,906 crashes recovered correctly, and so did all 2,000 kill -9 runs at random moments.
  - **Index and determinism**: on a 1,000,000-row table, fetching one row through an index was 135.9 times faster than reading everything. Two runs of the same work gave files identical to the last byte.
  - **Unit tests**: 70 cargo tests and 11 pytest tests passed.
- **Bugs found and fixed**: 11 in the database itself.
  - Differential fuzzing found 3. Among them, `LIKE` went wrong on a `%` inside the value, and errors were reported in a different order from SQLite.
  - The workers' reviews of each other's code found 6. Among them were type handling in `IN`, and `.check` panicking on a corrupt page.
  - A trial run of the speed comparison found 1: `=` on the row number read the whole table, so the comparison never finished.
  - Tests of the storage layer found 1.
- **Weaknesses in the checking tools**, also found in reviews:
  - The comparison function did not tell INTEGER from REAL, so it took `1` and `1.0` as the same.
  - The statement generator had never written statements for six of the features.
- **The coordinator's interventions**: 4, with no code written. Among them:
  - deciding to add row-number lookups before the freeze;
  - having the comparison function tell the types apart;
  - approving the exclusion of the SQLite quirk.
- **Posts**: 92 in all, 52 from the workers and 40 from the coordinator. 38 went between workers.
- **BoardWatcher**: it came late and sent 0 notices.
  - The agent standing in for the owner missed the coordinator's mail saying the roster was complete, because it arrived around the time that agent's own conversation was compacted.
  - The Watcher was asked for only after half the plan was done, and the first version ended with it still in shadow, watching only.

### What the owner's side checked

- After the first [done], the agent standing in for the owner, Claude (Opus), ran tests of its own, separate from the team's.
  - It wrote 88 tricky SQL statements (three-valued logic, integer overflow, division by zero, statement rollback, types and more) and ran them against SQLite. 87 matched.
  - The one that did not printed a real infinity as `inf`, which is not valid JSON.
  - A 600-commit job stopped by kill -9 at random moments passed in all 40 runs.
  - 20,000 rows of inserts, deletes and updates matched SQLite, and a file with one byte flipped did not crash the database.
- It also found three weak spots that the acceptance tests do not show:
  1. **The speed comparison was not like for like.**
     - tinySQL makes every commit durable with `F_FULLFSYNC`, while SQLite's default (`fullfsync=OFF`) uses a lighter fsync.
     - For 2,000 one-row commits, SQLite with OFF took 0.22 s, SQLite with ON 5.52 s, and tinySQL 5.54 s.
     - The REPORT's "28 times slower under the same conditions" came from the different conditions.
  2. **Leaves were only half full.** Even sequential inserts split pages in the middle, so the file was about twice the size it needed to be.
  3. **A real infinity did not come out as JSON.**
- It also found that the command reads all of standard input before running anything, so it cannot be used interactively.

### Revision 1 (under an active Watcher)

<p><img src="images/file-map.jpg" width="440" alt="The file map of 1,000,000 rows, before and after: on the left, the first version (middle splits), 42,641 pages, 174.7 MB, table leaves 50.2% full on average; on the right, revision 1 (packed to the right), 27,786 pages, 113.8 MB, table leaves 98.9% full. Index leaves are about 50% in both"> <img src="images/bench.jpg" width="440" alt="The speed comparison with SQLite: bars for seven jobs under SQLite's default (a), the durable setting (b) and tinySQL, with the ratios. Ten thousand one-row commits are 24.7 times slower than (a) and 1.00 times (b), shown as the same"></p>

- **What was fixed**
  - **Speed comparison**: measured again against SQLite under two settings.
    - The median job was 5.39 times slower than the default (a) and 4.53 times slower than the durable setting (b).
    - Ten thousand one-row commits were 24.7 times slower than (a) and 1.00 times (b), the same speed.
    - The comparison ran alone, after the other heavy runs had stopped.
  - **Splits**: when a key goes to the far right of the tree, the left page now stays full when it splits.
    - Table leaves in a 1,000,000-row table were 99.4% full (49.7% in the first version), and the file shrank from 212 MB to 106 MB.
    - Index leaves stay at 50%, because new rows land in the middle of the tree. This is as specified.
  - **Infinity**: printed as `9.0e+999`, with NaN as NULL, as in SQLite's JSON.
  - **An interactive command**: an optional item, left out to freeze the code sooner.
- **Checks done again**: all of the first version's acceptance tests were rerun on the frozen build, and all passed.
  - **Differential fuzzing**: 1,000,000 statements with 0 differences. The generator gained expressions that produce infinities, and all 146 required statement kinds appeared.
  - **Forced crashes**:
    - With fuller leaves the database writes less, so the first version's job no longer reached the required "1,000 writes or more" (it had 915).
    - The team made the job bigger and crashed it at 1,216 points. With the half-written pages, that is 2,432 crashes, and all recovered.
    - So did 2,000 kill -9 runs, and 100 more on a long job that crosses checkpoints.
  - **First-version files**: 29 files made by the first version opened in the new one, passed `.check`, and held the same data.
  - **Index and determinism**: the index was 119 times faster than reading everything, and determinism held. The ratio fell from the first version's because reading everything got faster too.
  - **Unit tests**: 78 cargo tests and 13 pytest tests passed.
- **Film**: 59.1 s.
  - The opening B+ tree was redone from a new record, in which full leaves grow to the right. The team added the file map before and after, and the speeds under both settings.
  - The owner's side watched a 720p preview and told the team to go on to the final render. The team fixed what three of its members had found in their own preview checks, then rendered the final.
- **The coordinator's interventions**: 4, with no code written.
- **Posts**: 69 for the revision, 161 in all.
- **The owner's side checked once more**, running its own tests on the new build.
  - All 88 SQL statements matched.
  - Sequential inserts filled the leaves to 99.8%. Random inserts gave 70.0%, the same as the first version, so nothing got worse.
  - Writing more into a tree made by the first version still matched SQLite.
  - 2,000 commits ran at the same speed as SQLite with the durable setting (5.43 s against 5.47 s).
  - kill -9 passed in all 30 runs.

### What the BoardWatcher did (revision 1)

The owner's side made the Watcher active as soon as the revision began. From then to [done] it sent 15 notices. One notice can carry more than one matter, and there were 20 matters in all.

| Matter | Count | What it was, and what was done |
| --- | ---: | --- |
| `run_ended` | 9 | A run on the roster ended. C and D ended their turns without waiting, then checked the results when the notice came and moved on |
| `test_notice` | 4 | The test notice sent when the Watcher goes active. Four of the five agents received one |
| `post_missed` | 3 | A board post did not reach the people it was for. The coordinator sent it again with `again:`, or cleared the mark when another post had already carried its content |
| `unanswered` | 2 | A post with no reply. It only passed on information, so the coordinator cleared the mark |
| `unplanned_work` | 2 | A member marked working or waiting on the roster had no task in the plan. The coordinator set it to standby |

- Each agent that got a notice took it at once with `watcher take` and saw to it. The last notice was handled 11 seconds after it arrived.
- The Watcher also found a worker whose conversation had been compacted, but that cleared up before any notice went out.
- **Getting Finish to show**: with the whole plan done, the viewer still did not show Finish.
  - One worker was still marked waiting on the roster, and two missed-post marks were left.
  - The Watcher sent the coordinator these three in one notice, and Finish appeared 3 minutes after the coordinator saw to them.
- **The test notice that never arrived**: test notices go only to agents known to be resting.
  - The dashboard could not read A's state from its screen. The other four still read as resting after 20 idle minutes.
  - So the Watcher held the notice back, and A never got one.
  - The next version of the Board treats a dsh agent whose state cannot be read as resting after 5 minutes without activity.

## This folder

| File | Contents |
| --- | --- |
| `BRIEF.md` | The brief for the coordinator: the SQL to support, the traps in matching SQLite, the storage format, how to check, the four workers' roles, the BoardWatcher rules and the acceptance criteria. Handing it over starts the run |
| `REVISION_1.md` | The revision brief, handed over after the first version. Its last section adds what the reviews added in the author's run |
| `plan.json` | The plan skeleton. The coordinator replaces `WorkerA` to `WorkerD` and `COORDINATOR` with the real names |
| `setup.sh` | A script that prepares the work folder |
| `images/` | From the author's run: frames of the film (SQL and the B+ tree, recovery after kill -9), the validation figure, the file map before and after, and the speed comparison |

## 1. What you need

- **ORRERY and orrery-board**
  - ORRERY and ORRERY Telemetry, with the dashboard and ORRERY Mail running.
  - orrery-board, installed with the repository's `./install.sh`. After installing, run `orrery-board mail-wake on` once.
- **Agents**: one for the coordinator, and models for four workers. They check figures and frames by eye, so models that can read images are best.
- **Someone to attach the BoardWatcher**: the owner's side. It patrols at set intervals from macOS launchd (`docs/boardwatcher.en.md`).
- **Rust**: the author used rust 1.100.1 from Homebrew. No outside crates are used, so it builds without a network.
- **SQLite** 3.37 or later (for STRICT tables), both Python's `sqlite3` and the `sqlite3` command. The author had 3.54.
- **Python 3 and ffmpeg**, with libx264 for ffmpeg.
- **Time**: the brief allows 16 hours. In the author's run, the first version took about 3 hours and the revision about 2.
- **Computing**: the team keeps to one or two threads (the brief's "計算機" section), and `out/` stays under 20 GB.

## 2. Prepare the work folder

```sh
examples/09-tiny-sql/setup.sh       # makes ~/tiny-sql (give another folder as an argument)
```

This makes:

- `.venv`, with numpy, matplotlib, pillow and pytest. The numeric libraries use one thread, and Matplotlib's cache stays inside the work folder.
- `.cargo/config.toml`, which makes builds and `cargo test` use one thread.
- `BRIEF.md`, `plan.json` and `.gitignore`.
- A first git commit.
  - When the work folder is inside another repository, the commit goes into that repository; the script does not run `git init` inside.
  - Some connections decide where children may start by repository, and they cannot start children in a folder that holds another git repository inside. This happened in the author's run.

`REVISION_1.md` is not put there yet. It is handed over after the first version (section 8).

## 3. Fit BRIEF.md to your setup

- Fill in `<provider>`, `<model>` and `<harness>` under "子を作る" with the values your setup uses to start children. The dashboard lists them at `GET /api/spawn-names`.
- Choose the reasoning effort and whether agents may write outside the sandbox. The author started every agent with effort max and full access (dsh's `danger-full-access`).
- Fit the "道具" section (the Rust version, the fonts) to your machine.
- To get by without a revision, you can write the weak spots found in the author's first version into BRIEF.md from the start:
  - **Speed comparison**: replace "SQLite は WAL と `synchronous=FULL` にそろえる" with the two settings in section 2.1 of `REVISION_1.md`.
  - **Splits**: add to the storage section that when a key goes to the far right of the tree, the left page stays full when it splits.
  - **Infinity**: add to the command section that a real infinity prints as `9.0e+999`.
- The brief is in Japanese. Translate it if you want the agents to read it in English.

## 4. Start the coordinator and hand it the brief

Start the coordinator in the work folder (the usual ORRERY way) and give it this one line:

```
~/tiny-sql/BRIEF.md を読んで、そのとおりに進めてください。
```

(In English: "Read ~/tiny-sql/BRIEF.md and do as it says.")

The coordinator starts the board (`orrery-board init`), creates the four workers and puts them on the roster (`add`), and enters the plan (`plan apply`). It asks the owner to attach the Watcher right after starting the board, and to add the workers to the Watcher's recipients once the roster is complete. The requests appear under "For you" in the viewer, and also arrives by mail if a parent agent started the coordinator.

## 5. Attach the BoardWatcher

- **Attach it right after the board starts, with the coordinator as its only recipient.** Once the roster is complete, add the four workers as recipients.
  - In the author's run, the plan was to attach it once the roster was complete, and that message was missed. The Watcher came late, and in the first version it never did any work.
  - Attached at the start, it cannot be left out by one missed mail.
- The steps are in `docs/boardwatcher.en.md`, under getting started (for the owner). In short:
  1. `watcher preview` shows the marks it would find.
  2. `watcher enroll` registers it. At this point the coordinator is the only recipient, so leave out `--direct`.
  3. Put the patrol's tick and guard jobs into launchd.
  4. Run in shadow (watching only) for a while and look at the marks it finds.
  5. Switch to active with `watcher mode tiny-sql active --confirm <the Watcher's name> --legacy-off`.
  6. Once the roster is complete, check with `watcher direct tiny-sql --add <worker>` (one `--add` for each of the four), then run it again with the value it printed, as `--apply --confirm <that value>`. The four workers become recipients that the Watcher notifies directly.
- Going active, and adding recipients, sends a test notice to each recipient that has not had one yet. `untested` in `orrery-board watcher events tiny-sql` tells you whether they arrived.
- While the Watcher is active, the coordinator schedules no rounds, and the brief says so too.
- In the author's run, another agent that maintains the Board attached it with the owner's approval. Putting the jobs into launchd needed that approval, given on a sticker.

## 6. Watch

```sh
orrery-board serve                              # open http://127.0.0.1:8797/
orrery-board status tiny-sql                    # plan progress, roster, warning marks
orrery-board posts tiny-sql --limit 10          # recent posts
orrery-board runs tiny-sql                      # runs going on, and runs that ended
orrery-board watcher health tiny-sql            # the Watcher's mode and how many events are open
orrery-board watcher events tiny-sql --history  # what the Watcher found and the notices it sent
```

- Messages from the coordinator to the owner appear under "For you" in the viewer. It writes when the board starts, when the roster is complete, when a big decision is needed, when a preview is ready, and when the work is done.
- If 20 minutes pass after a preview message with no reply, the team goes on to the final render.

## 7. After the first version: check it yourself

Small tests of your own, run apart from the team's numbers, find weak spots that the acceptance tests do not show. What the author checked:

- **Tricky SQL**: three-valued logic, integer overflow, division by zero, statement rollback, types and so on, run against SQLite. Also check that every output row reads as JSON.
- **kill -9 at random moments**: tinySQL reads all of standard input before running, so close the input after writing it, then wait.
- **Speed-comparison settings**: check how hard each side makes a commit durable (the strength of its fsync).
- **Leaf fill**: look at it with `.pages`.

## 8. Revise

- Make the Watcher active before the revision starts.
- Rewrite section 0 of `REVISION_1.md` (why to fix) to match your own first version, then put it in the work folder:
  ```sh
  cp examples/09-tiny-sql/REVISION_1.md ~/tiny-sql/
  ```
- Give the coordinator this one line:
  ```
  ~/tiny-sql/REVISION_1.md を読んで、そのとおりに進めてください。
  ```
- The revision also sends a 720p preview before the final render (the 20-minute rule).
- In the author's run, the agent standing in for the owner (Claude Opus, the coordinator's parent) watched the preview and replied.

## 9. When it is done

- The work folder's `deliverables/` holds the following. The work folder's `README.md` tells how to rebuild everything: the build, the tests, the figures and the film.
  - The film (`tinysql_demo.mp4`) and the best single frame (`hero.png`)
  - The checks (`validation.png`, `validation.json`, `crash_map.png`)
  - The speed comparison (`bench.png`) and the file map (`file_map.png`)
  - The report (`REPORT.md`) and the record of interventions (`COORDINATOR_INTERVENTIONS.md`)
  - After a revision, the first version's files stay in `deliverables/v1/`.
- **Finish**: the viewer shows a green "finished" when all of these hold. It does not need the board to be closed.
  - Every task in the plan is done.
  - Nobody on the roster is working or waiting.
  - No warning marks are left.

  If it does not show, look at the `!` lines of `orrery-board status tiny-sql`.
- **Closing the board**: to keep it as a record, close it with `orrery-board close tiny-sql --why "…" --from <coordinator>`. The Watcher rests once the board is closed.
- **Removing the Watcher**: if you no longer need it, the owner's side removes it (`docs/boardwatcher.en.md`, on switching back).
- **Stopping the workers**: the coordinator, which created them, stops them. Whoever started the coordinator (a parent agent or the owner) stops the coordinator.

## What the author's run showed

- **With an answer key, the team drives itself.**
  - Each time differential fuzzing found a difference, the checker made a minimal reproduction and posted it, and the SQL worker fixed it.
  - The coordinator intervened 4 times in the first version and 4 times in the revision, and wrote no code either time.
- **Test the checking tools too.**
  - The comparison function that took `1` and `1.0` as the same was found in a review.
  - The features the generator never wrote showed up only when the statement kinds were counted.
- **SQLite has quirks too.**
  - In 2 of 1,000,000 statements, SQLite 3.54 returned a REAL holding an integral value as an INTEGER.
  - The team made a minimal reproduction, and with the coordinator's approval left out only that narrow condition.
- **Check "the same conditions" yourself.**
  - A difference in fsync strength alone made commits 25 times faster.
  - Every acceptance test had passed, so nobody noticed until the owner's side measured it.
- **What the acceptance criteria do not say, the tests do not check.** Leaf fill and how a JSON infinity prints were not in the criteria, so the tests passed.
- **A threshold set as a count moves when the design changes.**
  - Fuller leaves meant fewer writes, and the crash job fell below "1,000 or more".
  - The team noticed this itself and made the job bigger.
- **Do not run heavy jobs alongside the speed comparison.** Competing fsyncs skew the numbers. In the author's run, the comparison that overlapped the tests was thrown away and measured again.
- **BoardWatcher**
  - **Attach it right after the board starts.** In the author's run, the plan was to attach it once the roster was complete, and that mail was missed (it arrived around a conversation compaction). The brief now attaches it right after `init` with the coordinator alone, and adds the workers once the roster is complete.
  - **Write "no reply needed" in posts that only pass on information.** In the author's run, two such posts drew "no reply" notices. The brief now has this rule (`orrery-board members --no-reply` adds the line at the end of the body).
  - **It tells when a run ends**, so workers end their turns instead of waiting with `sleep`.
  - **It finds posts that did not arrive.** It caught a coordinator's post that had not reached the four workers.
  - **It also reports what keeps Finish from showing.** It reported a member still marked waiting and missed-post marks, and the coordinator cleared them at once.
  - **Test notices go only to agents known to be resting.** The one agent whose state the dashboard could not read never got one. Check `untested` to see whether they all arrived.
- **Finish and close are different.** Finish shows on its own when the whole plan is done and nothing is left. Close is for ending a board and keeping it as a record.
