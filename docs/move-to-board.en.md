# Moving an ORRERY project onto the board (and back, if it does not suit)

[日本語](move-to-board.md)

These are the steps for moving a project already under way in ORRERY, where an orchestrator agent makes children and runs the work, onto the board's way of working, part-way through. If it does not suit, you can go back to the old way. The board is an add-on to ORRERY, so moving onto it or back leaves ORRERY's own workings (`/delegate` parents and children, inboxes, the dashboard) as they are. No agent is stopped or remade.

The example is nlfem (a nonlinear finite-element code, working folder `~/nlfem`), where the orchestrator GentleVesalius works with its children LushGoodall and RainyPasteur.

## What changes

| | Until now (ORRERY alone) | On the board |
| --- | --- | --- |
| Messages | The orchestrator and its children mail each other directly over ORRERY Mail | Posts to the board (topic `board-nlfem`). Only those named are woken; the other members get a copy (bcc) |
| Between children | Often through the orchestrator | They talk it over directly on the board |
| Where things stand | In the orchestrator's head, and in inboxes | The roster, plan, decisions and runs are kept in `~/nlfem/.orrery-board/nlfem/`, and the viewer shows them |
| Looking round | When the orchestrator happens to notice | The coordinator goes round at a set interval and picks up finished runs, members who have not answered and the like |

## Before moving

- Install orrery-board (README, "Install", with `orrery-board mail-wake on` once). Claude, Codex and Antigravity agents get it as a skill. DeepSeek and Strata agents, which have no skills, read the rules with `orrery-board skill`.
- Decide:
  - The board's name (here `nlfem`) and the working folder.
  - The coordinator: usually the orchestrator you have now. An agent that can run scheduled jobs (cron) suits it best (Claude Code's CronCreate, Antigravity's scheduled runs, dsh's schedule tools and so on). Codex takes its rounds from macOS's launchd through `codex queue` (the steps: `orrery-board skill --coordinator`). With none of these, it looks round only when it is woken.
  - The members: which of the children running now join the board.
- The messages so far stay in each inbox. Mail from before the board started is not counted as mail outside the board.

## Moving

The easy way is to give the orchestrator this text and leave it to it (fill in the `<…>`):

```text
We are moving this project onto the board (orrery-board). You are its coordinator.
First read `orrery-board skill --coordinator` and follow its rules.

1. Start the board: orrery-board init nlfem --dir ~/nlfem --goal "<the goal in one line>" --coordinator <your name>
2. Put every child running now on the roster: orrery-board add nlfem <child> --role <role> --owns <files it owns…> --task "<its task in one line>"
   (if the first task text you gave it is still at hand, add it with --brief-file)
3. Put the work in hand into the plan: to add it in one go, plan nlfem apply <file> --why "work in hand when we moved onto the board" --from <your name> (--dry-run first)
4. Tell the children on the board that we have moved (members nlfem --to all --no-reply). Put these two lines in the body:
   - "You are a member of board nlfem. Read the board's rules with `orrery-board skill` and follow them."
   - "Every time you send to the board, replies included, run `orrery-board members nlfem --from <you> --to <them> --subject "…" --body-file <body>` and use the JSON it prints, unchanged, as send_message's arguments."
5. Start the rounds: put the text that orrery-board rounds nlfem --every 30m --from <your name> prints into a scheduled job.

When done, check the roster and the plan with orrery-board status nlfem and tell the owner (members nlfem --to owner).
```

These are roughly the commands the coordinator will run:

```sh
orrery-board init nlfem --dir ~/nlfem --goal "finish the nonlinear finite-element code" --coordinator GentleVesalius
orrery-board add nlfem LushGoodall --role solver --owns fem/solver.py --task "the nonlinear solver"
orrery-board add nlfem RainyPasteur --role verify --owns tests/ --task "verification problems and tests"
orrery-board plan nlfem apply plan.json --why "work in hand when we moved onto the board" --from GentleVesalius --dry-run
orrery-board members nlfem --from GentleVesalius --to all --subject "Moving onto the board" --body-file move.md --no-reply
orrery-board rounds nlfem --every 30m --from GentleVesalius
```

- The children learn of the move when they are next woken. Nothing stops them mid-work or restarts them.
- Add `--no-reply` for a simple announcement such as the move. For a broadcast that needs an answer, include each person who should reply in `to` or `cc` and write `@Name` in the subject or body. With only one or two members besides the sender, use `@all` in the subject to mark a broadcast explicitly.
- The plan can come later too. README, "Plan changes and history", shows how to add work.
- To keep the plan files (plan.json and the rest) in the project's git, take `.orrery-board/` out of the project's `.gitignore` (the board folder's own `.gitignore` keeps the roster and the like out).

## After the move

- Look at the roster, the plan and the warning marks with `orrery-board status nlfem`, or in the viewer (`orrery-board serve`).
- If `rules_changed` appears after a local update to `SKILL.md` or `coordinator.md`, the coordinator reads `orrery-board skill --coordinator` to the end again and starts the next post with `窓口役の決まりを読みました`.
- When children mail each other directly, outside the board, a mark says so. The coordinator copies the mail onto the board with `adopt`, or, if it need not be copied, marks it seen with `outside --ack`. ORRERY's own automatic notices and the task mail sent when a child is made are not counted.
- When you make a new child, put the two lines above in its task, and `add` it once it is made.

## If it does not suit

Think about going back when, for example:

- There are only one or two children, and posting costs more than it brings.
- There are many members, and reading the copies that reach everyone uses too much context or quota.
- Children keep mailing directly instead of using the JSON from `members`, and the marks for mail outside the board do not go away.
- The coordinator cannot use scheduled jobs, and the rounds do not happen.

## Going back

Give the orchestrator (the coordinator) this text:

```text
We are stopping using board nlfem and going back to mailing each other directly.
1. Send the last post that orrery-board close nlfem --why "<reason>" --from <your name> prints (--to all to tell everyone at once).
2. Delete the scheduled job for the rounds.
3. From now on, mail the children directly over ORRERY Mail.
```

After `close`:

- The last post reaches every member, and the board becomes a record. The commands for posting or changing it refuse, saying the board is closed and to "send mail to the person directly, without the board topic", so the children go back to mailing directly too.
- No agent stops. The `/delegate` parents and children and the inboxes stay as they are.
- The roster, plan, decisions, posts and the record of runs can still be read (`status`, `posts`, `plan nlfem history`, the closed board in the viewer). Direct mail between members after the board is closed is not counted as mail outside the board.
- The board folder (`~/nlfem/.orrery-board/nlfem/`) stays. There is no need to delete it.

### To use it again

Send the post that `orrery-board reopen nlfem --why "<reason>" --from GentleVesalius` prints. If the rounds are to run, run `orrery-board rounds nlfem --start` and put the scheduled job back. The record of the time it was closed stays.

### To stop using orrery-board altogether

`./install.sh --uninstall` takes away the links it made. The board folders and their records stay.

A viewer started at login (`serve --autostart`) and a BoardWatcher run without the links, so this does not stop them (`--uninstall` says so if any is left). First take the BoardWatcher away (steps 1 to 3 and 5 of "Rolling back" in [docs/boardwatcher.en.md](boardwatcher.en.md)), then the viewer and its copy (`orrery-board serve --no-autostart`), and then run `--uninstall`.
