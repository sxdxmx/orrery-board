# orrery-board

[日本語](README.md)

A bulletin board add-on that runs on ORRERY (https://github.com/gyroid-eth/orrery) and ORRERY Telemetry (https://github.com/gyroid-eth/orrery-telemetry).

It borrows the "board, roster and plan" idea of Antigravity's /swarm so that a team of ORRERY agents shares one record, and a dormant project is easy to resume. It is one way of working, for the projects that choose it.

## How it relates to ORRERY

- It does not change ORRERY itself (`~/.agentstack` or its source). Only a BoardWatcher (below) that uses stickers puts its one sending credential where every agent's is (`~/.agentstack/runtime`), so that its stickers can be put away on a phone; it is removed when the watcher retires.
- It uses only the interfaces ORRERY exposes:
  - ORRERY Mail's `send_message` (topic and bcc), `fetch_inbox` and `fetch_topic`
  - the dashboard's `GET /api/agents` (live state), `POST /api/annotate` (role and group), `POST /api/exit` (exit), `POST /api/jump` (resume), `GET /api/spawn-names` (whether a model is local), `GET /api/version` (the Mail instance and the API generation), `GET /api/mail/topic` (the board's posts, from API 80), `GET /api/edge-messages` (mail outside the board), `GET /api/quotas` (usage limits, with `--quota`) and `GET /api/mail-watcher-health` (recipients the watcher cannot reach)
  - to count usage or review tool calls, it reads the conversation records the dashboard points to. It never writes them.
- A board is the Mail topic `board-<name>`. There is no new channel: waking agents stays the job of ORRERY's mail watcher.
- A post goes "to" the members it should wake and "bcc" to everyone else. ORRERY Mail does not wake bcc recipients, so the board stays in every inbox and only the members called by name wake up.
- ORRERY Mail from 2026-12-08 on (gyroid-eth/orrery-telemetry #888) wakes bcc recipients too unless a post says otherwise. On such a Mail run `orrery-board mail-wake on` once: every printed post then carries `"wake": "to"`, and only the members in to wake up, as before (a post to the poster alone, from one whose Mail tool refuses an empty to, carries `"wake": "none"` and wakes nobody). An older Mail refuses the argument, so it is off by default (`orrery-board mail-wake` shows the setting).
- The roster, the plan and each member's first brief (`briefs/`) live in `<work folder>/.orrery-board/<name>/`, and only this command writes them. The list of boards is `~/.config/orrery-board/boards.json`.

## Environment

- macOS: the author's environment, where it is built and tested.
- Other systems, such as Linux, are not officially supported: it may work there, but it is not tested.
- ORRERY (the cockpit) and ORRERY Telemetry (the dashboard and ORRERY Mail), installed and running. The command talks to the dashboard at `http://127.0.0.1:<AGENTSTACK_PORT>` (usually 8770); `ORRERY_BOARD_DASHBOARD` changes that.
- The ORRERY it was tested with (the author's Mac, as of 0.3.0; later versions should work, but are not checked):
  - ORRERY Telemetry: master at e6122dcf (2026-12-21, after release 2026.12.21; the dashboard's `/api/version` reports 2026.12.20.1, API 85). The author's copy carries six local fixes, none of them to the interfaces the board uses. The same code is the public fork's tag [pin/2026.12.21](https://github.com/sxdxmx/orrery-telemetry/tree/pin/2026.12.21).
  - ORRERY (the cockpit): master at da56310 (2026-12-21, after release 2026.12.21); the public fork's tag [pin/2026.12.21](https://github.com/sxdxmx/orrery/tree/pin/2026.12.21) is the same commit.
  - Mail in instance scope (`scope_mode=instance`), on the author's Mac since 2026-12-20. Project scope (`scope_mode=project`, the project-key way so far) was tested up to 0.2.0. In instance scope, a board records its Mail instance (`/api/version`'s `mail_instance_id`) in `board.json` the first time it meets one, and stops when pointed at a dashboard that serves another instance (its names and post numbers would mean other agents and other posts). A board moved to another Mail on purpose is told so with `orrery-board rebind <name>`. The dashboard's `/api/version` shows your `scope_mode`.
  - `rebind` archives the previous Mail’s posts, acknowledgements, activity and rounds record in `.mail-history/` in the board folder. The Board’s `.gitignore` excludes this folder. After an interruption, opening the board again keeps the old records in place if the switch was pending and finishes archiving them if it had already happened. The Board keeps these archives until you remove them. Briefs and plan history leave old or unidentified post numbers unlinked.
- ORRERY's new Mail server (global; not used by default yet) is not supported: it wakes bcc recipients too, so "wake only those in to" no longer holds.
- Python 3.9 or later (macOS's `/usr/bin/python3` works). Only the standard library is used.
- The viewer is for recent browsers (Safari, Firefox, Chrome), Safari on iPhone included.

## Install

```sh
./install.sh --dry-run   # see what it would do
./install.sh             # link the command in ~/.local/bin and the skill in the Claude Code and Codex skill folders
export PATH="$HOME/.local/bin:$PATH"  # if ~/.local/bin is missing from PATH
"$HOME/.local/bin/orrery-board" mail-wake on # keep bcc recipients asleep (once on this Mac)
```

If you needed the `export` command, add the same line to your shell startup file (`~/.zshrc` for zsh) so new terminals can find `orrery-board`.

Run `./install.sh --uninstall` to remove the links. It reports any viewer started at login or BoardWatcher that remains installed.

`mail-wake on` is for ORRERY Mail from 2026-12-08 on (why: "How it relates to ORRERY" above). With an earlier Mail, leave it off.

The installer links the Antigravity skill when `~/.gemini/config/skills` exists. If it skips the link, it prints a message. Run `./install.sh` again after setting up that folder in Antigravity.

`orrery-board --version` tells which version is installed.

## Usage

Worked examples are in [examples/](examples/README.en.md), numbered (01 Gray–Scott reaction–diffusion, 02 nonlinear FEM, 03 Kerr black hole, 04 snowflake, 05 Kármán vortex street, 06 a steel truss bridge that collapses, 07 a RISC-V emulator and mini OS, 08 a tourbillon watch, 09 a small SQL database in Rust, 10 an H.264 video decoder in Rust, 11 an H.266 (VVC) video decoder in Rust, 12 the Putnam 2026 problems proved in Lean, 13 a swarm against a single agent on a battery DFN simulator; 01–03 from the easiest, 04–13 added later). New to it? Start with the tutorial in `examples/01-grayscott/`. To move a project already under way in ORRERY onto the board part-way through (and back, if it does not suit), see [docs/move-to-board.en.md](docs/move-to-board.en.md).

### Starting a board and adding members

```sh
orrery-board init grayscott --dir ~/gray-scott --goal "Implement Gray–Scott reaction–diffusion, with a map of its patterns, a check against theory and a movie" --coordinator MerryCopernicus
orrery-board add grayscott HeartyPascal --role solver-atlas --owns gs/solver.py gs/atlas.py --task "The solver and the pattern map"
orrery-board set grayscott HeartyPascal --status working
orrery-board set grayscott HeartyPascal --status standby # done and free for the next task
orrery-board set grayscott PureGalileo --wake bcc-only  # a member with tight usage gets copies only (wake it with members --force-wake)
```

- `add --brief-file <brief>` keeps the first brief a member got in the board's folder.
- A coordinator is best an agent that can schedule recurring tasks (cron), such as Claude Code (CronCreate), Antigravity (its schedule) or dsh (its schedule tools), since it runs its rounds (`rounds`) at a set interval by itself. Codex cannot, so macOS's launchd queues each round into its own conversation with `codex queue` (the steps are in the coordinator's rules: `orrery-board skill --coordinator`). With none of these, it goes round only when something wakes it.
- `orrery-board` locks the files under `.orrery-board/` itself. Do not hold them with ORRERY's file reservations, or the other members can no longer write the roster.

### Posting

```sh
orrery-board members grayscott --from MerryCopernicus --to HeartyPascal   # a post's topic, to and bcc
orrery-board members grayscott --from MerryCopernicus --to HeartyPascal --subject "@HeartyPascal the map's grid" --body-file body.md --no-reply   # the send_message arguments as they are
orrery-board members grayscott --from MerryCopernicus --to owner --subject "Decision: the movie's length" --body-file ask.md   # for the owner ([owner] is added; nobody is woken)
orrery-board adopt grayscott 8455 --from MerryCopernicus   # copy a mail between members that went outside the board onto it
orrery-board outside grayscott --ack 8456 8457 --from MerryCopernicus   # mark outside mail that need not be copied as seen (without --ack: the list)
orrery-board posts grayscott --id 8830                # read earlier posts that are not in your inbox
```

- `{{now}}` in a post's subject or body (`--subject`, `--body-file`) becomes the time the JSON was made (such as `03:48 JST`).
- Putting someone in `--to` whom neither the subject nor the body names gives a note (to only let them know, the copy reaches them anyway).
- A member the dashboard shows as retired is left out of both to and bcc, with a note (ORRERY Mail refuses a message that names a retired agent). `set <name> <member> --desired left` takes it off the roster.
- The automatic notices ORRERY sends the coordinator in a child's name (a notice not confirmed delivered, text left in an input box, a stalled turn, a prompt waiting for a person), and the task mail the dashboard sends a child it starts, do not count as mail outside the board (`posts --id` labels them, such as `[ORRERY notice]`).
- `posts` narrows with `--since`, `--from`, `--grep`, `--oldest-first` and `--json`.
- A dashboard before API 80 returns only the newest 200 messages per pair of agents (from API 80 the board takes all of its topic's posts, page by page). The board keeps the posts it has seen once in `posts.json` in the board's folder, so older posts that a busy pair has pushed out can still be shown (those pushed out before it saw them cannot).

### Noting long runs on the roster

```sh
orrery-board launch grayscott HeartyPascal --log out/atlas.log --running "(F,k) sweep" -- python -u scan.py   # run it on this Mac and put it on the roster (it outlives the turn; its log ends with ALL_DONE exit=<code>)
orrery-board set grayscott HeartyPascal --running "(F,k) sweep" --log out/atlas.log --log-every 90m   # a long run and its log (--log-every if it writes rarely; --running "" when it is over)
orrery-board set grayscott HeartyPascal --running "(F,k) sweep" --log out/atlas.log --pid 4242   # --pid for a process on this machine (its end is flagged at once)
orrery-board set grayscott HeartyPascal --run fine --running "fine-grid sweep" --log out/fine.log --pid 4343   # from the second run on, one per name (--run fine --running "" when it is over)
orrery-board set grayscott HeartyPascal --running "(F,k) sweep" --for atlas --job 3782   # tie it to a plan task or Slurm jobs, as many as you like (kept in the history too)
orrery-board runs grayscott                           # the runs now (time so far; CPU time, share and memory for a process here) and the finished ones
orrery-board rounds grayscott --max-runs 2 --from MerryCopernicus   # allow up to two runs at once on this board
orrery-board rounds grayscott --max-runs 0 --from MerryCopernicus   # remove the cap
```

- Once a run of yours is over, the answer to your next `orrery-board` command says so: `note: your run … ended at …`. A run that ended well (`ALL_DONE exit=0`, or a job queue's `[queue] <job> end <time> exit=0` in the log named after that job) leaves your line once a round or your next command sees your `members … --subject` post in Mail, or when you start the next run for the same task (`--for`). Any other stays until you clear it with `--running ""`.
- Finished runs are kept in `runs.jsonl` in the board's folder (git keeps it too).
- An entry is added when a run leaves the roster, when it moves to another process or log, and when a round notices that its process has ended. It holds when the run began and ended (the end judged from the log's last write), how long it took, its CPU time, the log's last line, its exit code, its task (`--for`) and its jobs (`--job`).
- The exit code is read off the log's last line: `ALL_DONE exit=1` as `launch` writes it, a job queue's end line such as `[queue] <job> end <time> exit=1`, and also `exit code 1`, `exit status: 1` and `exited with code 1`. 0 is a success, anything else a failure.
  - `ALL_DONE`, and a `[queue] <job> end …` line in the log named after that job (`<job>.out` or the like), end the whole run. An exit code on any other line may be a stage's, so the board waits until the log has been still for 5 minutes.
- A tool such as a job queue can put a member's run on the roster: `set <name> <member> --run <job> --running "…" --log <log> --put-by <tool>`. A run put on with `--put-by` is not the member's own doing: it answers no post, and the member's line keeps its time. The history says "put on by <tool>". The tool learns the boards' names and folders from `orrery-board list --json`.
- With `set`, a member can follow one log for several runs they register themselves. If a tool registered either run (`--put-by`), each ongoing run needs its own log. Give each `launch` its own regular file. Two names for one file still count as one log. The same member can reuse a log under the same run name once the preceding run ends. Only lines appended after the new launch count toward its result.
- The coordinator or owner can set `--max-runs`. At launch, Board counts the current members’ live processes on this Mac, including runs registered with `set --pid`. An unconfirmed process still occupies a slot. Queue jobs without a local PID use none. With or without a cap, `launch` refuses to replace a member’s run under the same name while its PID is live or its state is unknown. Choose another `--run` name for parallel work. Members can still use `set` to register work started elsewhere.
- In the viewer, "Runs" in the plan pane (on a phone, the bottom tab) shows the runs now and the finished ones. The finished ones are folded under "Finished", below a line; a click opens them, and the browser keeps them open or folded per board.
- A finished run shows ✓ for exit code 0 and ✗ for any other, and the "Finished" heading says how many failed. A run still on the roster whose log says it ended shows "ended, exit 1" or the like.

### Seeing where things stand, and rounds

```sh
orrery-board status grayscott                         # plan progress, the roster, warnings (!); more than 20 finished tasks fold away (plan still names their ids; --all shows them)
orrery-board status grayscott --quota                 # also what is left of the usage limits the members draw on (each reading makes the dashboard ask every provider, so only when asked)
orrery-board rounds grayscott --from MerryCopernicus    # the coordinator's round: only the flags that need seeing to, with what to do and the command (one line when there is nothing)
orrery-board rounds grayscott --every 1h --from MerryCopernicus   # how often rounds come (30 min by default; --start starts them again)
orrery-board rounds grayscott --stop --from MerryCopernicus       # stop them: only once every task is done and a round lists nothing (--force anyway)
orrery-board rounds grayscott --quota on --from owner  # each round also reads the usage limits and lists one with 15 % or less left (an old reading, or a limit with no value now, is shown as an earlier value, not listed; off by default; --quota off stops it)
orrery-board restart grayscott PureGalileo --when-idle --from MerryCopernicus   # stop it at the end of its turn and bring it back in the same conversation
```

`!` in `status` and in the viewer marks a warning. It shows for:

| Kind | When the mark shows |
| --- | --- |
| Screen and notices | waiting at a prompt on its screen (posts reach it as copies)<br>a notice not confirmed delivered (look at its terminal: press Enter if the notice is left in the input box, or close what else is open there; not shown while it waits at a question on its screen; it clears once that mail is read; see the dashboard's `/api/mail-watcher-health`) |
| Activity | working with no activity for 20 minutes<br>stopped without being marked paused<br>stalled at the model provider |
| Answers | idle for 30 minutes after a request, with no post, no change to its plan tasks, and no change to its own roster record or run noted for it. Reports marked [done] or [paused] and posts that say no reply is needed are exempt. A coordinator's own round counts as an answer when it read the posts. A round that could not read them says the posts are unconfirmed and does not count. |
| Long runs | a run that ended (its `--pid` process is gone, or its log's last line has read DONE, PASS, FAIL or the like, ALL_DONE included, for 5 minutes, or past its `--log-every` interval)<br>a run log whose last line has given an exit code for 5 minutes, whatever its `--log-every` (for a code other than 0, the round asks what failed)<br>(at once when its member has rested since before the end, and the process is gone or the log's last line reads like `ALL_DONE exit=0`)<br>a run log not written for 30 minutes (or its `--log-every` interval)<br>a run that ended with a code other than 0 and was taken off the roster, with no post and no new run from its member since (it goes after a day) |
| Outside the board | mail between members outside the board (copy it with `adopt`)<br>a bcc-only member woken by mail outside the board |
| Work that lies still | the whole team has been at rest for 10 minutes (nobody works, nothing runs, and there is work somebody could go on with)<br>a task of its own that could have begun 30 minutes ago<br>60 minutes at rest on a task marked working, with nothing running for it (all three only on boards whose rounds are on; not for a wait put down with `--needs`, or with an `--eta` still to come) |
| Plan and roster | a task past its ETA<br>a roster status that disagrees with the plan<br>working while all its own tasks are done (help the plan does not show: record it with `--helpers`)<br>files owned by more than one member |
| Delivery | a post since the last round that did not reach every member (a forgotten bcc; its poster hears of it as it makes its next post, and the round asks it to send the post on). One aimed at somebody with a copy for the coordinator is aimed on purpose and not counted |
| Summarized conversation | its conversation was summarized (compacted), read off its Claude Code or dsh record, and it has not used the board since (no post, no change to the plan or to its own roster line): it may have dropped the board's rules, so a round gives the command that asks it to re-read them (it clears once a round has shown it) |
| Coordinator rules | The coordinator has yet to post `窓口役の決まりを読みました` after a handover or a rules update during the board. The update time is the later local modification time of `SKILL.md` and `coordinator.md`. Board ignores `report.md` and skips the update reminder once the plan is complete. |
| Rounds | rounds missing for two intervals (rounds overdue)<br>none in the two intervals since they were set (rounds never ran)<br>neither once every task is done and nothing is left for them |

- `·` marks a note only: a run that ended a few minutes ago (its member is most likely checking the result) and a run log not made yet.
- A `[done]` post whose task is still open in the plan gets a reminder from `members`, and later from the rounds.
- Mail read marks are not used, since agents read their inbox without marking anything read.
- Board normally expects a reply from everyone in `to` or `cc`. For a broadcast it waits only for those named with `@Name` (`@Name,Name` for several) in the subject or body or with `B→Name:` at the start of the subject. Case does not matter. With no names, the post is a notice. If a heading such as `F→C:` points to an unknown role, Board keeps the usual rule for all direct recipients.
  - A post is a broadcast if the board had at least three members besides the sender when it was sent and all of them are in `to` or `cc`. Copies in `bcc` do not count. A member leaving later does not change this.
  - At any team size, `@all` or `@全員` in the subject or body also marks a broadcast, as does a subject starting with `F→all:` or `F→全員:`. Either arrow (`→` or `->`) works.

### Handing the rounds to the watcher (experimental)

The coordinator's rounds can go to a scheduled job whose looks use no LLM (BoardWatcher; a notice can wake the member or the coordinator). Each flag it finds goes to one of the member, the coordinator or the owner, by its kind; with nothing found, nothing is sent. It runs only on the boards chosen for it; on any other board nothing changes. It works with ORRERY Mail in instance scope (ORRERY's scope after its cutover), matching Mail, the dashboard and the board by the Mail instance's ID. How to use it, and how to roll back: [docs/boardwatcher.en.md](docs/boardwatcher.en.md).

```sh
orrery-board watcher preview grayscott                          # what a look would flag, without enrolling (the dashboard is needed, no direct Mail connection)
orrery-board watcher take grayscott <reference> --by MerryCopernicus   # whoever got a notice sees its matters and starts on them
orrery-board rounds grayscott --from MerryCopernicus --review   # with the watcher active: the coordinator's own look over the board
```

### Closing and reopening

```sh
orrery-board close grayscott --why "The demo is finished" --from MerryCopernicus   # the team stops using the board: a last post (by default waking nobody, a copy to everyone), and the board becomes a record
orrery-board reopen grayscott --why "A high-resolution version too" --from MerryCopernicus   # use a closed board again: a post saying its rules hold again ([reopened])
```

- On a closed board, the commands that post or change it (`members`, `set`, `add`, plan changes, `decide`, `adopt`, `brief`, `handover`, pausing and resuming) refuse, saying the board is closed and to mail directly. `status`, `posts`, the plan and its history, the decisions (`decide --list`), `usage` and `audit` still read it as a record.
- Its rounds stop; the viewer shows a lock and the reason and lists it after the open boards, and still opens it (members, plan, posts, history).
- The closing stays in `board.json` under `closings` after `reopen`. Direct mail between members while it was closed does not count as outside the board, and posts from before the closing do not wait for answers.

## Plan changes and history

```sh
# make and change
orrery-board plan grayscott thread film --title "Theory and movie" --goal "The stripe width check and the movie" --from MerryCopernicus
orrery-board plan grayscott task movie --title "Render the movie" --owner PureGalileo --thread film --from MerryCopernicus
orrery-board plan grayscott task movie --after solver --eta 18:00 --needs owner --artifact deliverables/gray_scott_journey.mp4 --from MerryCopernicus
orrery-board plan grayscott task movie --status done
orrery-board plan grayscott task interface --helpers PureGalileo --note "split in #8828" --from HeartyPascal   # whom the owner split its task with (no new version; '' clears)
orrery-board plan grayscott task mitosis --status dropped --why "The mitosis scene waits for the next version" --post 8840 --from MerryCopernicus
orrery-board plan grayscott apply plan.json --why "First version" --from MerryCopernicus --dry-run   # many changes as one version (the diff first)

# announce
orrery-board plan grayscott task review-b --title "Check the theory and the movie" --owner HeartyPascal --why "Add the cross-check" --announce --body-file ask.md   # the request and the diff in one post (it wakes the owners; --to changes that, --force-wake wakes copy-only members)
orrery-board plan grayscott link --post 8460          # tie the sent post's number to the version (wakes nobody; checks it is the [plan] v<N> post and puts its number in place of #POST in notes)
orrery-board plan grayscott link --undo --post 8459   # undo a wrong tie

# look back
orrery-board plan grayscott history              # the changes, newest first, with their reasons
orrery-board plan grayscott show --version 3     # the plan as it was at v3
orrery-board plan grayscott diff 3 5             # what changed from v3 to v5 (leave out 5: up to now)

# the owner's decisions
orrery-board decide grayscott --quote "The movie may run up to 45 seconds" --from MerryCopernicus   # post the owner's decision as a quote and keep it
orrery-board decide grayscott --print D3                 # print a decision's post again when it was not sent (--dry-run: the words only, nothing kept)
orrery-board decide grayscott --list                     # the decisions, oldest first, with notes and corrections (--limit 5: the newest five; a closed board reads too)
```

- With `--body-out <file>`, a command that prints a post (`members`, `plan ... --announce` and the like) writes the body to that file as plain text and leaves it out of the JSON: easier to copy a long body into send_message from there.
- The plan's count says how many done tasks someone has checked (`--verified-by`), such as `17/17 tasks done (5 verified)`. Version 1 is the goal `init` set, so the first `apply` makes version 2.
- `plan.json` is always the current plan, and every change is appended to `plan-history.jsonl`.
- Changing the plan itself (the goal, threads, adding a task, its title, owner or thread, dropping it) makes a new version and keeps the whole plan as it was then, such as `plan-versions/v0005.json.gz` (gzipped; an older board's plain `v0005.json` still reads). Changes by one person for one reason (`--why`) within 30 minutes join one version, so a first plan, or a review of many tasks, becomes one version.
- Status, notes, ETAs, helpers, checks and results go into the history only (with `--announce`, a post with the subject `[plan] v<N>+:` goes out and needs no `link`).
- Only the coordinator and the owner (`--from owner`) change the plan itself; without `--from`, `$AGENT_NAME` is used. Members change only their own tasks' status and propose the rest on the board.
- Changing a plan task's status or owner keeps the owner's roster status in step (a blocked task → blocked, a working one → working, all done → done). When only the roster disagrees, `status` and the viewer flag it.
- Changing the goal, dropping a task (`--status dropped`) and removing one need `--why`. A dropped task stays in the plan with its reason; `--remove` is only for mistakes.
- After a change to the plan itself, the command prints the recipients and the subject for announcing it on the board. A hand-over brief includes the last three changes, and the viewer shows the versions and the history.
- A plan from before the history began is kept as v1 before its next change.
- The board folder's `.gitignore` leaves out the roster and the like. To keep the plan and its history in the project's git, take `.orrery-board/` out of the project's `.gitignore`. In a project whose `.gitignore` lists only what it keeps (`*` first, then additions), the board folder's own `.gitignore` still brings the plan, its history, the versions and the briefs into git. `board.json`, which holds the working folder's absolute path, stays out.
- **Take care in a repository you publish.** Briefs (`briefs/`), the run history (`runs.jsonl`, with each log's last line) and decisions (`decisions.jsonl`) can hold local paths, host names and exchanges. Keep `.orrery-board/` in the project's `.gitignore` there, or choose what goes in.

## Pausing and resuming

```sh
orrery-board set grayscott HeartyPascal --desired paused --task "On resuming, finish the atlas"  # each member saves its work and marks itself
orrery-board pause grayscott --from MerryCopernicus --wait 600   # exit the marked members (the coordinator last; never the agent running the command)
orrery-board resume grayscott                         # bring back the members that are not running, coordinator first, in their own conversations
```

- `pause` waits up to `--wait` seconds for a working member's turn to end before exiting it. Without `--wait`, working members and unmarked ones are not exited but listed (exit code 1). `--dry-run` only shows what it would do.
- `resume` also works after a reboot. Members come back waiting until they are woken, so post the resumption as the coordinator (the command prints the recipients).
- ORRERY decides whether a member can come back (`resume_capability`). A child's record is kept for 30 days (`AGENTSTACK_CHILD_RESUME_RETENTION_DAYS`).
- `resume` waits a few seconds at the end and names the members waiting at a question on their screen. A resumed Codex agent may ask again whether to trust its folder and wait there: answer it in the cockpit or its terminal.
- `resume` and `status` tell when a member that writes only inside its own folder (Codex, dsh) works outside the board's folder, since it cannot write the board's files. For Codex, add that folder to `AGENTSTACK_CODEX_ADD_DIRS` in `~/.agentstack/env.sh` and start it again, or give the work to a member that works in the folder.

## Hand-over (passing work to a new agent)

```sh
orrery-board brief nlfem LushGoodall                # the text for a new agent's task (--reason says why)
# create the new agent (/delegate)
orrery-board handover nlfem LushGoodall RainyPasteur --from GentleVesalius   # move the role, the files, the plan tasks and the runs, and retire the old member
orrery-board handover nlfem LushGoodall LushLavoisier --role "material and elements" --from GentleVesalius   # to someone already on the roster: roles and files are added together (--role sets the role)
```

- The brief includes the old member's record, the plan, and the bodies of the posts its record names as `#<number>` (up to five), since the new agent's inbox does not hold them.
- It includes the decisions (`decide`) too: those the old member's record, tasks and runs name as `D<number>` (up to five) and the newest five. `decide --list` lists them all, and `status` shows how many there are and the newest.
- `handover` keeps the brief as the new member's first brief. Handing over the coordinator's role makes the new member the board's coordinator.
- The runs the old member put on the roster go on as the new member's (what runs, its log, process, start, task and job numbers stay as they were). `runs` keeps showing each of them once, and when one ends it goes into the history once. The brief lists them too.

## Usage (tokens and cost)

```sh
orrery-board usage nlfem                              # each member's tokens and an estimate of the cost
orrery-board usage nlfem --with DeftGalileo           # agents outside the roster too, counted from the board's start
orrery-board usage nlfem --since 2026-12-04T09:00 --json
```

- It reads only the usage numbers in each agent's conversation record, not the conversation.
- It counts only Claude Code agents (their subagents included) and dsh agents. Codex, Antigravity and other conversation records are not read.
- Roster members are counted over their whole conversation, `--with` agents from the board's start.
- Cost is at API list prices (2026-12, USD); local models such as Strata cost 0. On a subscription plan, the cost column shows plan usage, not a charge.
- With members whose records it cannot read (Codex, Antigravity and so on), the total carries `+?`, and a line below says how many agents it covers.
- Changed prices or missing models go in `~/.config/orrery-board/prices.json` (`{"model": [input, output, cache read, cache write 5 min, cache write 1 h]}`, USD per million tokens).

## Reviewing tool calls (owner)

```sh
orrery-board audit nlfem
orrery-board audit nlfem --since 2026-12-04T09:00+09:00 --until 2026-12-04T12:00+09:00 --json
```

`audit` lists recorded web searches and browsing, downloads such as `curl`, `git clone`, GitHub CLI calls, package installs and remote commands such as `ssh`. It groups calls by member, including those who left, and orders them by time. Run it from the owner's shell. It refuses if `AGENT_NAME` is on the roster. It writes no files or Mail.

- The interval runs from the board's creation until it closed or until now. It skips periods when the board was closed. Narrow it with `--since` (inclusive) and `--until` (exclusive). Times without an offset use local time. Calls from before a member joined or after it left are marked `not on the roster then`.
- Like `usage`, it reads Claude Code records (including subagents) and dsh records. It shows file names, lines read and counts by kind. Unsupported agents such as Codex and missing records show `unreadable` with a reason. A partial reading with matches says `incomplete`. A record that begins after its member joined, such as after a new conversation, is treated the same, because earlier calls are not in it. In JSON, `counted` is `false` whenever the count is uncertain.
- Shell commands count wherever the shell runs them: after `timeout` or `sudo`, and inside `for`, `$(...)` or `bash -c`. They show from the command's name on, up to 160 characters. `git fetch`, `git pull`, `git push` and the like are listed only when the command holds a URL, not with just a name such as `origin`. An ellipsis (`…`) hides the rest from a likely secret value or URL query onward. Review the output before sharing it, as other sensitive text may remain.
- Calls by `curl` and the like to this Mac itself (`localhost`, `127.0.0.1`, `::1`) are marked `this Mac` (`loopback` in JSON) and counted apart. A call whose address cannot be told, such as a variable, is not.
- A failed attempt also counts. The command can miss traffic inside scripts. It cannot confirm a transfer, judge compliance or block execution.

## Writing and reading reports

The coordinator or owner can turn tasks, runs and posts into a report. For a research report, start with the following commands.

```sh
orrery-board report grayscott --new --kind research --from MerryCopernicus
orrery-board report --guide research
# Review material.md in the folder shown, then write the text in report.md
orrery-board report grayscott --build --from MerryCopernicus
orrery-board report grayscott
```

Open a report in the viewer’s Reports pane. A citation takes you to the original post. On a phone, the Reports tab appears on boards with reports. Use matching units in each check and mark both percentages with %. The [report guide](docs/report.en.md) explains report types, date ranges and drafts.

## Viewer (for people)

```sh
orrery-board serve --with DeftGalileo   # open http://127.0.0.1:8797/ (--port changes it)
```

A read-only page. It refreshes every 10 seconds, and pauses while the tab is in the background. Each refresh carries only how the members are doing; the plan and the posts come when they change, a first brief when it is opened.

A viewer started by hand stays stopped after the Mac restarts. On macOS, add `--autostart` to the same options to start it now and at every login, as a LaunchAgent that restarts it if it stops. `orrery-board serve --no-autostart` removes it. If another viewer runs on the same port, stop that one first. macOS keeps a LaunchAgent from reading `~/Documents` and similar folders, so the LaunchAgent runs a copy kept in `~/Library/Application Support/orrery-board/autostart`: after updating orrery-board, run the same command again to refresh it.

```sh
orrery-board serve --with DeftGalileo --autostart   # log: ~/Library/Logs/orrery-board-viewer.log
```

- However many pages are open, an open board's posts are gathered at most once every 8 seconds (a closed board's once every 10 minutes); pairs with a retired member are asked only once every 10 minutes.
- When nothing changed, the page gets only "not modified" (304); what is sent is gzipped.
- The page loads only from its own server and cannot be framed by another site, and another site's page cannot make the browser fetch its data.

### What it shows

- It opens on a page of boards, open ones first and closed ones after. Each card shows a board's goal, members, plan progress, the tasks waiting for the owner's call, and how many members work or wait.
- The owner can hide a closed or unreadable board with `orrery-board archive NAME --from owner` and restore it with `orrery-board unarchive NAME --from owner`. Only this machine's `boards.json` stores the mark. `list` shows `[archived]` and `list --json` includes the time and actor in `archived`.
- A board archived while closed returns on `reopen`. Hiding an open board requires `--open`. It stays hidden until `unarchive`. Members, watcher rounds and stickers continue. If the viewer can read a previously unreadable board again and finds it open, the board returns unless you specified `--open`.
- Open Archive at the bottom of the home page or the end of the PROJECT menu to read these boards. Archived boards stay out of the home page cards, watcher summary and "Since last check". Their last check stays in place.
- Each open board's card counts changes since your last check in this browser. The total includes completed tasks, new requests for your decision, finished runs (success, failure or unknown outcome) and decisions. Reports count only on their own board.
- Hover over a count to see the breakdown and the time of your last check. Tap a card with one or more changes to go to "Since last check" on that board. Expand the counts there to open the original records. Cards distinguish "Not checked yet" from "No changes since last check". If the changes are unknown, hover over the message to see why.
- Tap "Mark as checked" next to "Open" to save the positions shown on screen for all visible open boards. On a board's own page the button checks just that board. The first check sets a baseline. It stays in this browser, separate from read marks for posts. Opening or refreshing a page leaves it unchanged.
- The watcher summary shows the last successful look for a stopped watcher and the expected quota reset when known. A watcher whose rounds were stopped is at rest. Boards without one say "No watcher".
- For boards without cached posts, the viewer gathers headings in the background at most once every five minutes. The home page names boards whose posts it could not check. Viewing the list leaves posts unread.
- The viewer identifies records it cannot compare, including after a move to another Mail. Boards with damaged or lost records keep their previous check. Runs without an exit code show "Outcome unknown".
- A board's page shows its goal, its plan (tasks by thread, with progress), files owned by more than one member, its members (live state, warnings, context use, role and task, files, model, first brief) and its posts (newest first). Retired members fold away at the bottom.
- Each post shows whom it woke (to), its copies (bcc, dashed) and read marks (✓, only when it was marked read in Mail). Members that a member's post did not reach show in red (a forgotten bcc).
- Tasks waiting for the owner's call (`--needs owner`) put an amber "need you" at the top and a list at the head of the plan.
- Warnings show at the top by who has to act. A red "Help!" counts the members that need you at their terminal (Enter for a notice left in an input box, an answer to a prompt, starting a stopped member again), and lights a red dot on the members tab on a phone. A quiet "coordinator" counts the members with something for the coordinator's rounds (`rounds`), such as a finished run still marked as running; nothing for you to do. Either one takes you to the first such member.
- The usage mark at the top (such as 64%) is what is left of the tightest usage limit among the providers the board's members draw on (amber at 30 % left or less, red at 15 %). A click lists what is left of each provider's limits (5 h, week, month and so on), when each resets, and the members drawing on it. It reads the dashboard (ORRERY's `/api/quotas`) once a minute; local models have no limit. Of Antigravity's limits, one per model family (Gemini; Claude and GPT), only the families its members run show.
- When every task is done (dropped ones aside), no member has a warning and nobody is working, a green "finished" shows at the top (and on the board's card in the list of boards). A click opens the last [done] post for you. The mark shows a state, so opening it does not take it off: it goes when the plan gets new tasks or someone starts working, and a closed board does not show it. A member whose roster status still says busy (working, review, waiting or blocked) after every task is done keeps it off, so the CLI says so when such a member sets that status and when the coordinator posts its [done], with the command that fixes it.
- A big board opened for the first time dims its panes with a "Loading" note until it has been gathered. In the post search, the keyboard's search key or a finger scrolling the page puts the keyboard away (the filter stays).
- The plan lists the threads with tasks still open first, open, with their done tasks folded under "N done"; threads whose tasks are all done fold together under "Finished" at the end. What you open or fold by hand stays, per board, in that browser.
- Posts for the owner (`members --to owner`, [owner] in the subject) gather on the "For you" shelf above the posts (newest five first, a green dot for unread ones; a click opens the post and takes its dot off, and the other dots go when the page loads again). The "for you" badge at the top opens the shelf and marks them read.
- The owner's decisions (`decide`) and mail between members outside the board ("outside the board") show too.
- It shows no token counts or costs, since Codex and Antigravity cannot be counted; see `orrery-board usage`.
- It follows the look of ORRERY's cockpit: its dark screen, and a warm paper light screen (following the OS; ☀/☾ at the top right switches, and the browser remembers). Type is Fraunces (names) and IBM Plex (text and figures); Japanese uses the system's face.
- Members show a scientist's portrait with the provider's mark (Claude, Codex, Gemini, DeepSeek; a hexagon for local models), and the portrait's ring turns while the member works.
- Archive, the watcher summary and "Since last check" on cards and board pages use Japanese when the browser language is Japanese, and English otherwise. Other controls use English. Goals, roles, tasks and posts appear as written.

### Using it

- Switch boards with the PROJECT menu at the top (the logo goes back to the page of boards).
- A wide screen shows three panes (members | posts | plan), a medium one members | posts or plan, and a phone switches with the tabs at the bottom.
- On a wide screen, drag a pane's border to resize it (the browser remembers; a double-click on the border restores the usual widths, and ←/→ on a focused border works too).
- On a wide screen, click a pane’s title (Members, Posts, Plan, Runs or Reports) to return to the top. An ↑ button also appears after you scroll down a screen.
- On a phone, drag sideways or flick to move between Members, Posts, Plan, Runs and Reports (when available). The destination appears at the edge and turns amber once you can release to switch panes.
- A click on a member's portrait in the members pane (on a phone, a tap or a hold) opens a card about that member. Escape, a click outside, the ✕ at its top right (it stays there while the card scrolls) or, on a phone, a swipe to either side closes it. The card brings together:
  - what it does now: its roster line, its open plan tasks and what each waits for, and its runs with their logs
  - its warnings, and what takes each off (those for you at its terminal apart from those for the coordinator's rounds)
  - its last post, the last post that woke it (and whether it posted since), and whom it talks with most
  - its model, whom it took over from, its files and its first brief
- Names (members, posts' senders and recipients, task owners, the coordinator), the work folder and the topic copy on a click. Pressable things (task links, post numbers, names) lift slightly under the pointer.
- `/` goes to the post search, and `#1234` in a body goes to that post.
- Added to a phone's home screen (on an iPhone, Safari's Share button, then Add to Home Screen), it opens with the board's own icon.

### Viewing it from your own devices (tailnet)

It opens only from this machine's browser (it listens on 127.0.0.1 and checks the Host). It has no login, so do not expose it.

To view it from your own devices on the same tailnet, publish port 8797 inside the tailnet only with `tailscale serve`, and give the viewer this machine's tailnet name and the logins that may view it. It checks the `Tailscale-User-Login` that tailscale serve adds and refuses requests from other logins. Do not use `funnel`, which puts it on the internet.

```sh
orrery-board serve --tailnet-host <this machine>.<tailnet>.ts.net --tailnet-user <login>
tailscale serve --bg --https=8797 http://127.0.0.1:8797   # to stop: tailscale serve --https=8797 off
```

### Inside

- A JSON API (`/api/boards`, `/api/board?name=` (`&part=now` gives the roster and the rounds, `&part=record` the plan, histories and reports), `/api/brief?name=&agent=` (a first request), `/api/posts?name=`, `/api/quotas` (usage limits)) and one page (`viewer/index.html`).
- `/api/board?name=grayscott&part=record` includes built pages in `reports` and unfinished reports in `drafts`. Use `/report` for the page and `/report-card` for its preview image. Both take `name` and `id`.
- From API 80 the board takes all of its topic's posts from the dashboard (`/api/mail/topic`), page by page; "Mail between two agents" (`/api/edge-messages`) is asked pair by pair only for the mail members send outside the board. A dashboard before API 80 gives the posts pair by pair too: each pair of members, and each member with each `--with` agent (name agents outside the roster in `--with` to see their posts there). Posts seen once are kept in `posts.json` (see "Posting").
- Portraits and marks (`/portrait?name=`, `/logo/<mark>.svg`) are passed on from the dashboard's `/portrait` and `/assets/` and kept for an hour.
- The fonts are in `viewer/fonts/` (SIL OFL 1.1), ORRERY's palette, logo and own glyphs (and the board's icon, drawn in that palette) in `viewer/orrery/` (PolyForm Perimeter License 1.0.1, as ORRERY), and the icons in `viewer/lucide/` (ISC), each under its own license.

## Rules for agents (skill)

Agents read the rules with `orrery-board skill` (coordinators add `--coordinator`).

- `skills/orrery-board/SKILL.md`: the rules every member reads (about 4,000 characters).
- `skills/orrery-board/coordinator.md`: the coordinator's work (read by the coordinator only).
- [`skills/orrery-board/report.md`](skills/orrery-board/report.md) explains how to write reports and gives examples of the components.
- All three guides are in Japanese. Each command’s `--help` gives the details.

## If ORRERY takes it in

- The data comes only through interfaces ORRERY exposes. If the dashboard returned the same JSON, the viewer's page could become one screen of the cockpit as it is.
- An API that returns a topic's posts with their recipients came with the dashboard's API 80 (`/api/mail/topic`), and the board uses it.

## Updates

Updated on a whim, whenever the author has time. There are no regular releases, and no promise of quick answers to issues or pull requests.

## License

orrery-board is under the MIT License (`LICENSE`), except for these, which keep their own licenses (listed in `NOTICE.md`):

- `viewer/orrery/`: ORRERY's palette, logo and the cockpit's own glyphs, under the PolyForm Perimeter License 1.0.1, as ORRERY (https://github.com/gyroid-eth/orrery) is (Copyright (c) 2026 gyroid). They are used, with the ORRERY name, by permission of ORRERY's author. The board's icon, drawn in that palette, is kept there under the same license.
- `viewer/lucide/`: Lucide icons (ISC License; those that come from Feather are also under the MIT License).
- `viewer/fonts/`: Fraunces and IBM Plex (SIL Open Font License 1.1).
