# host/ — the patch sources on the PC

**Context for the reader.** This repo builds the Damage version of the G2 custom firmware for
Adam's own glasses (`../DAMAGE.md`): the published g2flash method, a small appended code block
and a short list of redirected call sites. This directory compiles those same C sources for the
PC (32-bit x86) so their drawing behaviour can be checked without the glasses. Nothing here is
flashed or sent to a device. It is display-rendering test tooling.

## What it does

- `cfw_host_patches.c` includes `../patches/patches_main.c` unchanged, built with `-DCFW_HOST`.
  The only source difference from the glasses build: the two entry shims written in ARM assembly
  (`snapshot_side`, `faceclaw_evenai_display_entry`) sit under `#ifndef CFW_HOST`; the glasses
  build is byte-identical (checked with `tools/verify.py` step 3).
- `cfw_host_shim.c` maps the firmware's code and RAM address ranges at their exact values and
  writes a small x86 jump at each firmware function address the sources call, to a host function
  with the same prototype. inflate is the host's zlib; the display task's refresh runs
  synchronously (copy hook, the gate given back, then the refresh call through
  `damage_refresh_hook`, whose modeled panel transfer advances the cycle counter by 1,234 µs);
  timers, sound, radio and sensors do nothing. The stock senders' lens rule is modeled: a
  message the code sends from the LEFT lens is refused (return 8) and printed by nothing, as
  `FUN_00475b14` does on the glasses; the `dmg` command reads the Damage extension's state from
  the context instead. `panel 0|1` models the display task's panel-on word (a refresh is skipped
  while it is 0) and `refresh` one stock type-3 refresh with no Damage job pending; the `crc`
  line also counts calls into the stock BMP loader, which the host refuses. A command's hex is
  read in one pass (2026-11-12; it was one `sscanf` per byte, ~15 s for a 154 KB message such as
  Damage's `v1-batchmax`, now under a second); anything but hex digits is an `error … hex` line.
- `run_vectors.py` builds the harness and runs the conformance vectors, one process per lens.
- `test_damage_ext.py` checks `patches/damage_ext.c` (Damage `FIRMWARE.md` §0/§3: DamageCaps, the control
  ops, the telemetry record, flags cleared with the lease, the F1.3 transfer stamp and presented notify,
  F1.5 cache-keep with its generation and CRC, the mode-16 self-test) byte for byte against expectations
  written from the contract text. The harness answers `settings HEX`, `respond HEX` and `dmg` for it and
  prints every message the patch code sends from the right lens.
- C1 (Damage `FIRMWARE.md` §5): `test_damage_ext.py` also checks the riders (op 5 to 256 KiB, fields
  27–29 over arenas the shim plants with `arena`, field 11 bit 5 through `toolong`), the engine's busy
  word and its release points (`eng claim`, `eng letdown`, `eng plant`, `eng`, and `heap` for the
  heap-13 frees) and the context-survival check (`alive REC` plants a record and asks peek, its twin and
  get). The shim's header lists each command.
- C1 F2a: mode 26 — the check order reason by reason, the notify-114 bodies, END in the shadow (`px X Y W H`
  reads the shadow's pixels), the captures (`cachehex OFF LEN` reads the cache), the instances (`inst N`),
  close-on-meet, RETARGET. The engine's RTOS entry points are modeled: creation answers a handle, or a null
  one under `engnull N`; `engos` reports the calls and the thread's attribute block; the thread never runs
  here (its wait is an error). `shadow 0` takes the container's display allocation away (reason 4).
- C1 F2b: the engine's clock — the plan as a pure function (`plan` over slots planted with `engslot` and `engout`),
  one iteration of the engine thread (`wake`: the plan, the gate try, the queue put, the plan again; the thread's
  own wait never runs here), the gate try `FUN_00441C44` modeled with `gate busy` and `gate null` (the handle word
  `0x200746BC`, named by the literal at `0x0047390C`, is planted at start), a failing put (`qfail`), the copy hook's
  draw on its three paths (`fpx` / `ppx` read the framebuffer and the panel), the owed notifies the refresh hook
  sends, telemetry 30–34, `engstat` / `cnt` for the counters, `ctxslot` (the no-context path) and `stalewake` (a
  thread whose context the survival check refuses). A successful try counts as a gate take, so a vector's gate
  stays balanced.
- `run_self_test.py` runs the drawing vectors through the self-test path (mode 16) and checks that every
  step's scratch CRC and return code equal the normal path's expectations, on both lenses, with the live
  shadow untouched and nothing presented. AFX-1: a vector whose `"features"` key does not name the build is not
  run and FAILS the run unless `self_test_skips.json` names it with its reason (today `v5-pieces-old`, `v5-shrink`,
  the two `v7-*-c4` files and `v7-order-c5a`); the closing line counts the vectors run, those skipped by that list and those
  skipped otherwise. AFX-2: `run_vectors.py` reads the same list (one list, both tools): a vector it names is
  listed as not run by design and does not fail the run; any other NOT RUN fails as before; its closing line
  counts the vectors run, those not run by design and those not run otherwise.
- C1 F3, the runners (Damage `FIRMWARE.md` §5.10; the build's decisions A.1, A.3): `run_vectors.py` takes the
  `{"wake": true}` op (the shim's `wake`) and a vector's `"features"` key — such a vector runs only on a build
  whose DamageCaps feature bits (the shim's `features`) are the key's, else it is listed as NOT RUN and the
  exit is non-zero — and every step of a vector with the key gains `N` (RIGHT's notify-114 bodies in send
  order, fields 9 and 11 dropped), `W` (each lens's planned wait after the step from the pure plan: ticks,
  -1 for ever, 0 when a step is due now with no refresh outstanding) and `G` (each lens's field 17).
  `run_self_test.py` skips, by rule and with a count, every vector carrying a wake or a mode-26 message
  (alone or in a batch) — they have no self-test form — and sends mode 25 live, as 12 and 19 are. The shim
  adds `threadfail 0|1` (osThreadNew answers null; the spec's name for `engnull`'s bit 1).

- C1 FX3 (the lead's rulings on review pass 1): `inflatelapse N` makes the next inflate call set the tick to N
  and run the lease check first (another task noticing a lapse during mode 25's inflate); `cachepoke OFF HEX`
  writes cache bytes with no close and no generation bump, a planted state no cache write can make, which is
  the only way the host reaches the extent's lower clamp on a RETARGET's restart path.
- C1 instruments (the mutation sweep, `tools/mutate.py`): `allocfail N` makes the Nth heap-13 allocation from now
  answer null once, as heap 13 does when it is exhausted (no other command can make an allocation fail: the host's
  heap is libc's); every heap-13 block now carries 4 KiB of zeroed slack past its end that nobody owns, and
  `cachetail OFF HEX` plants bytes there past the cache's end, so a read past the cache (what the record walk's
  bound guards stop) reads the same bytes on every run. `test_damage_ext.py`'s `inst_checks` pins the guards the
  sweep found unpinned: no shadow (4) in every shadow mode, §5.5's order where two neighbours both fail, a live
  keyframe that cannot claim the word, a mode 26 dropped for a pending frame, peek writing nothing, the
  allocation refusals (11) and the walk's bounds at the cache's end.
- C1 FX5 (the lead's rulings on review pass 2, C1-R5 A-N8): `inflatelapse N HEX…` also hands each HEX (at most 4,
  a whole sid-0x09 request as `settings` takes it) to `settings_decode_wrapper` after the lease check, as the settings
  task handling it during mode 25's inflate. `test_damage_ext.py` uses it for a release and a fresh acquire, and for a
  FLAGS_SET of DRAW2 alone, during the inflate: mode 25's list write is then refused 9 and 15, and writes nothing.

- C2 F1 (Damage `FIRMWARE.md` §6, local input): the stock input dispatcher `FUN_00442D86` (0x00442D87) is a counting
  stub answering 0x2A that checks it was handed the `input` command's record pointer (0x2034DC30), length and bytes
  unchanged, and reads the engine's busy word at each call; `FW_MODE` answers a variable `page 0|1` sets (1 the
  EvenHub page, the default). Commands: `input DEV ID VALUE` (one record through `damage_input_hook` on this
  process's lens; answers `input RV`, the hook's return), `page 0|1`, `kcount` (the dispatcher's calls since the last
  ask, how many found the word held, how many were handed another record), `sendfail 0|1` (every send's put fails,
  -1; the attempt prints as `unsent …`), `sendword` (sends since the last ask, how many found the word held), `bind`
  (table live, S, fields 35, 38, 39, 37 and whether it is sent), `blist N`, `bentry N`, `loc N` (slot N's state,
  local flag, d, T, tag), `ctxany` (the context's slot word holds a block), `bindseq N` (S planted, to reach the
  16-bit wrap), `door HEX` and `doorword` (a whole sid-0x09 request run once at the host-only door a holder of the
  word passes just before its let-down — mode 27 and the fire — and the word as the door saw it). The door is the
  `DMG_HOST_DOOR()` macro in `damage_input.c`, empty on the glasses (the build is byte-identical without it).
  `test_damage_ext.py` gains mode 27's checks, the fire's, HOLD's, COMMIT · DISCARD · SETTLE's and the release
  points'. `run_vectors.py`: a vector's `features` may be a list; the ops `{"input": [devType, eventId, value]}`
  (`"only": "L"` for LEFT alone) and `{"page": true|false}`; `N` carries RIGHT's notify-115 bodies too (fields 15 and
  16 dropped); a vector written for bit-10 builds only gains `K` (`{L, R}`: the dispatcher's calls in the step); a
  vector with the key fails the run if the dispatcher or a send ran with the word held. `run_self_test.py` skips a
  vector with an `input` or `page` op or a mode-27 message (no self-test form).

## The vectors

They live in Damage (`~/damagewm/firmware/vectors/`, format `FIRMWARE.md` §9). Damage writes their
inputs from the documented message formats (`firmware/make_vectors.py`, clean-room); this harness
fills the expectations (`--write`) and checks them; Damage's `ConformanceVectorTest` runs the same
files through its Kotlin simulator. For v1 (the installed firmware) the C is the reference.

`DAMAGE_VECTORS=DIR` in the environment names another vector directory for all three scripts (a build
that runs beside work in Damage's tree reads a frozen copy; `--dir` still wins for `run_vectors.py`).

```
python3 host/run_vectors.py --write     # after Damage's make_vectors.py changes the inputs
python3 host/run_vectors.py             # check
python3 host/run_self_test.py           # the same vectors through the self-test path
python3 host/test_damage_ext.py         # the settings extension against the contract
python3 host/test_mutate_stop.py        # tools/mutate.py's stop path only (--wrap "LIMITER 6 120"): after a change to it
```

Needs clang, a 32-bit libc and a 32-bit zlib (Gentoo multilib: present on beardos).

## Known limits

- zlib: the firmware carries 1.1.4; the host zlib gives the same output for a valid stream, and
  may report a damaged stream differently. The vectors use valid streams.
- The snapshot FIFO runs, but one message at a time: the reassembly race it exists for needs two
  radios and is not modeled here.
- Mode 15 (the firmware's own font) and the BMP path draw nothing here; Damage never sends them.
- The diagnostic overlay stays hidden: its text carries timings and heap figures that vary.
- Timing: the DWT cycle counter advances only in the modeled panel transfer, so the copy and
  worker stamps read 0 unless a present happened inside their region — on the host the worker's
  does (the refresh runs synchronously inside the dispatch), on the glasses it does not.
