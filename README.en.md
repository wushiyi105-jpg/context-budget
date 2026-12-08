# Context Budget

A complete runnable slice for selecting context under an explicit token budget, with evidence for every inclusion and exclusion.

Version `0.2.2` requires a configured BYOK model for the core packing path: the model selects candidates and writes exclusion reasons, then the program validates the candidate set, token budget and reasons before writing the official record. The workbench also includes judge/explain/generate/observe capabilities, per-request confirmation, versioned SQLite migrations, recovery, tests, and CI UI evidence. Local mode only validates input and cannot produce an official pack.

See `README.md` for the current scope, commands and boundaries. This is a self-checked delivery, not an independent audit pass.

Author: Dazhao · GitHub @wushiyi105-jpg · 17382987315
