# Examples

[日本語](README.md)

Examples of a team actually using orrery-board. 01–03 are numbered from the easiest; 04 and 05 were added later: 04 is about as easy as 01, and 05 is harder than 03. Each has the request to the coordinator (`BRIEF.md`), a plan skeleton (`plan.json`), a script that prepares the work folder (`setup.sh`) and a step-by-step tutorial (`README.en.md`).

| No. | Example | What it shows | The author's run |
| --- | --- | --- | --- |
| 01 | [Gray–Scott reaction–diffusion](01-grayscott/README.en.md) | The basic flow: two workers talk directly on the board, and the coordinator only plans, settles and accepts | Antigravity (Gemini) as coordinator, two local Qwen models as workers; about 4 hours |
| 02 | [Nonlinear FEM](02-nlfem/README.en.md) | The coordinator writes no code; the owner adds rounds one by one, and the workers are handed over to new ones part-way | Claude (Sonnet) as coordinator, two local Qwen models as workers; four rounds in about 9 hours |
| 03 | [Kerr black hole](03-blackhole/README.en.md) | A hard subject: the coordinator steps in only when the workers are stuck, and records it; checked against theory, ending in a film-like movie | Antigravity (Gemini) as coordinator, two local Qwen models as workers; about 11 hours |
| 04 | [Snowflake (dendrite)](04-snowflake/README.en.md) | Three workers splitting the work, and a worker handed over part-way; acceptance written in numbers, through to checks and a movie | The coordinator and all three workers on OpenCode Go (DeepSeek V4.1 Flash); about 2 hours 20 minutes |
| 05 | [Kármán vortex street](05-karman/README.en.md) | The hardest one: a bug hidden behind passing numbers (the advection term's sign), found by the workers without being told where; also a record of a run that missed some targets | Antigravity (Gemini) as coordinator, two local Qwen models as workers; about 24 hours |

New to it? Start with 01. The workers can be any model ORRERY can start as a child (a local model, Claude, Codex and so on).
