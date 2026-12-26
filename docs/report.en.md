# Reports

[日本語](report.md)

A report puts what a board found, how it stands, or what you are to decide on one page that can be read without the posts. The coordinator makes one only when the owner asks.

## Ask for one

Ask the coordinator in your own words. What you ask for gives the page its form.

| For example | What you get |
| --- | --- |
| "Sum up what we have so far" | **Overview**: what was made and found, what went well, what did not |
| "Make a research report of it" | **Research report**: abstract, findings and how sure they are, figures and plots, checks against theory or an experiment, limits, method, references |
| "How far did we get this week?" | **Progress**: whether it is on track, what is done, under way and waiting, what comes next |
| "I have to decide on X: compare the options" | **Decision**: what speaks for and against each option, the recommended one, answers to copy |
| "Look back: what went wrong?" | **Look back**: what happened, why, and what will change |

- A report can cover a period ("the last 3 days", "since 12/23") or one theme of the plan. Change the period in the words to copy before you send them.
- Ask for as many as you like: each answers one question.
- "Reports" on a board in the viewer holds the words to ask with. A click copies them; paste them to the coordinator.

## Read one

- "Reports" on a board, beside "Plan" and "Runs" (on a phone, a tab at the bottom), lists all of its reports, and one that is being written. A click opens one.
- One you have not read also stands first in that board's "For you". The page of boards shows none.
- A post's number in the report (`#123`) leads back to that post until the board moves to another Mail.

What you have read is kept in that browser only, and a report counts as new for a week at most.

## Who writes what

- **The coordinator** writes what happened, in short sentences.
- **The Board** adds the period, tasks, runs, posts and tokens, the chart of the work, how far compared numbers are apart and whether that is allowed, and plots from CSV files. A number the coordinator typed is marked "typed".

A page that names a post that does not exist, quotes one wrongly, or lacks what its kind is read for (for research: what the numbers were held against, and the limits) is not drawn. The Board tells the coordinator about numbers that are not in the posts and files they are said to be from, words that only the team knows, and too much text.

After `rebind` moves a board to another Mail, earlier pages keep their text and their post numbers stop opening links. If a draft from before the move cites a post with `post=`, start a fresh draft with `--new` and check each citation on the new Mail.

## Files

They are in `<project>/.orrery-board/<board>/reports/<date>/`:

- `index.html`: the finished page. It stands on its own (no outside file, no network). Before you pass it on, look at the names and the posts' words in it.
- `report.md`: what the coordinator wrote; it can be changed and drawn again.
- `material.md`: what the Board gathered for it. If the Board could not check for new posts, a note at the top says it used saved posts only.

`report.md` may go into git. The page, the material and the card's picture (`.orrery-card.*`) are left out because they can be made again. Older `card.*` files may be originals. The Board leaves them in place and removes its old ignore rule. Check those files before adding them to git.

## Commands (coordinator)

```sh
orrery-board report <board> --new --kind research --from <coordinator>   # begin (--since 3d, 36h or 2026-12-23: a period; --theme <ID>: one theme)
orrery-board report --guide research                                     # how to write one, and the blocks (in Japanese)
orrery-board report <board> --build --from <coordinator>                 # draw the page
orrery-board report <board>                                              # the board's reports
orrery-board report <board> --drop <ID> --from <coordinator>             # take one off the list (kept in reports/.dropped/)
```

The kinds are `overview`, `research`, `progress`, `decision` and `lookback`.

## Safety

The viewer shows a report in a closed frame: the page reaches neither the network nor the viewer's data. Only pictures and data from the project's folder go into it.
