# damage-cfw — the Damage build of the G2 custom firmware

A fork of [g2flash](https://github.com/jimrandomh/g2flash) at `a5d1c31` (stock base 2.2.6.10),
GPL-3.0 like its upstream. It is built the same way: the stock image is fetched from Even's CDN at
build time, a reviewed patch list (`patches/cfw_patches.json`) is applied locally, and the result's
hash is pinned. No vendor bytes are redistributed.

This fork serves one consumer, Damage (`~/damagewm`), Adam's window manager for his own glasses.
The plan is `~/damagewm/FORK.md`; the contract both sides implement is `~/damagewm/FIRMWARE.md`;
the conformance vectors live in `~/damagewm/firmware/vectors/`. Damage itself stays clean-room:
it holds no code from this repo, only the contract.

Rules carried over from Damage's `CLAUDE.md`: never flash without Adam's in-the-moment go; the
dry-run staircase first, every time; read every patch source before it is flashed; no new site on a
path that runs before the first radio message; keep the wording plain in every file, comment and
commit.

## Local changes on branch `damage`

- `g2flash.py`: `recover_session()` resets the sequence before authenticating (Damage
  `HANDOFF.md` §10), carried over from the pinned reference clone.
- **The patch set is pinned to this machine's toolchain (2026-09-13).** clang 22.1.8 builds the
  unchanged a5d1c31 sources into output `1920dda6…` (upstream's pin, from a different clang, is
  `d4054ab1…`, the image installed on Adam's glasses since 2026-08-30 and archived in Damage's
  `fws/2.2.6.10-cfw-d4054ab1/`). Same sources, different code layout: every redirected call moves
  with the function offsets. `build_cfw.sh` and `patches/cfw_patches.json` carry the new pin.
- `tools/verify.py`: the offline check before any flashing conversation — stock hash, the pinned
  output, reproducibility with the local clang, openCFW's Thumb-bit audit, the flasher's own size
  guard, the header's checksums and sizes recomputed (the preamble CRC-32 among them; since
  2026-11-19), every patch classed by its file offset, and the list of every changed site with its
  run address and containing function (since C1:
  compared with the installed build's, the display task's and the engine thread's stacks and the masked
  section — below).
- `host/`: the patch sources compiled for 32-bit x86 with the firmware's addresses mapped, the
  conformance-vector runner, the self-test runner and the contract tests (`host/README.md`). The
  two ARM-assembly entry shims sit under `#ifndef CFW_HOST`; the glasses build is byte-identical
  with or without that guard.
- **`patches/damage_ext.c` (Damage FIRMWARE.md §0/§3, draft, Phase 1, not flashed):** field 110
  `DamageCaps` on every settings READ response; field 112 control ops (TELEMETRY, FLAGS_SET,
  FLAGS_CLEAR, CACHE_INFO) answered with a field-111 telemetry record; flags cleared at every
  texture-cache release point; field 4 of the record is a status register (the last recording
  op's status — TELEMETRY and CACHE_INFO record nothing; a malformed body records 1 and gets no
  reply). The boot count (field 13) is not sent: stock keeps `kvbooCount` only in the KV store
  (Damage `CLAIMS.md`, 2026-09-14). The Phase 1 candidate's features (2026-09-14 evening):
  - **F1.3, the panel-transfer stamp** — `damage_refresh_hook` replaces the display task's
    `bl FUN_004ca564` at `0x00473ce4` (**the one new patch site**, in `FUN_00473c44`, on a path
    that runs for every stock refresh from boot on: it reads only a validated context and is the
    stock call with its six arguments unchanged unless a Damage frame was just copied). The
    transfer's DWT stamp lands in telemetry fields 15/16; flag bit 0 PRESENTED sends a field-113
    notify after each transfer.
  - **F1.5, cache-keep** — flag bit 1 CACHE_KEEP, read when the flags clear at a lease lapse or
    release, is latched for the fresh acquire that follows, which keeps the texture cache; a
    generation counter (field 17), the size (18) and, on CACHE_INFO, the CRC-32 (19) let the
    phone verify what it uploaded is still there. Mode 11 frees the cache regardless.
  - **the self-test, image mode 16** — `[16][0]` begin, `[16][1][message]` step, `[16][2]` end: a
    drawing message runs through the unchanged dispatcher against a scratch shadow with presents
    suppressed and its own frame-order diagnostics; the scratch CRC-32, the step count and the
    last refusal ride telemetry fields 20–22. `host/run_self_test.py` proves the path gives the
    normal path's CRCs and return codes on every drawing vector, both lenses, nothing presented.

  **Only the RIGHT lens sends** (read at instruction level 2026-09-14): the stock senders
  `FUN_00475b14` (responses; the image acks and the settings responder use it) and `FUN_00475c1a`
  (notifies) both call `FUN_0046f258`, which is `FUN_0045a568() == 2` (left), and return 8 without
  sending. Replies and notifies are built on RIGHT only; the left lens runs every op blind, and the
  host harness's `dmg` command reads what it holds. `host/test_damage_ext.py` checks the bytes
  against the contract (44 checks). Pin with it: **`c5e4f8b7…`** (2026-09-14, night, after the
  second review below; 27 entries, the same one new site; `70e47938…` was the late evening's pin
  after the first review, `5ff9159b…` the evening's first candidate, `f9211ea2…` the morning's
  build without F1.3/F1.5/the self-test, `b88eb6b9…` the 2026-09-13 build). The no-feature
  baseline (the same sources as the installed image, our clang) is commit `6db86e2`, pin `1920dda6…`.

  **Reviewed 2026-09-14, late evening (Damage `HANDOFF.md` §52) — two defects found on the host
  harness and fixed, one ordering guard added:**
  - a self-test step carrying a mode-3 or mode-6 message shorter than its own header (alone or as
    a batch's sub-message) fell through the dispatcher to `load_bmp_fast`, which cleared the live
    `direct_active` (the next stock repaint would have overwritten the Damage frame) and handed the
    stack-built container state to the stock BMP loader. `load_bmp_fast` now refuses while a step
    runs; the step is refused and counted, the scratch and the live frame untouched.
  - a direct copy whose refresh the display task skipped (panel off, `0x00473cca`) left the F1.3
    mark set, and a later stock refresh — after a stock copy, with stock content in the
    framebuffer — was stamped and reported as that Damage frame's transfer. `display_copy_hook`
    clears the mark on its stock-copy path; the preserved-frame path keeps it (the refresh that
    follows does transfer the Damage frame).
  - the self-test's `dmg_st_shadow` / `dmg_st_active` / `dmg_st_free_pending` are volatile: a
    step marks itself active before it reads the scratch pointer and a release from another task
    checks the mark before it frees, and the compiler may not reorder either pair. The window
    between the two is the installed firmware's own for its texture cache.
  The host harness gained `panel 0|1`, `refresh` and a BMP-loader call count so both defects are
  pinned by `host/test_damage_ext.py`; Damage's simulator pins the first (`DamageMsgTest`).

  **Reviewed again 2026-09-14, night (Damage `HANDOFF.md` §53) — one contract deviation found on
  the host harness and fixed, one guard added:**
  - `damage_lease_ended` returned before clearing the flags once the lapse had been settled, so
    a FLAGS_SET the glasses took after a settled lapse (no lease held) survived the FB_RELEASE
    that followed and the next telemetry reply reported it in force. The contract has the flags
    clear at every release point; the settled marker now keeps only the latch. Damage's model
    had the same gap and one more (a lease check with no lease cleared the flags, which the C
    never did); both are fixed and pinned on both sides (three host checks, two `DamageMsgTest`
    pins). A FLAGS_SET with no lease held is taken and stays in force until the next release
    point on both sides — whether it should be refused instead is Adam's call (`FIRMWARE.md` §3).
  - a begin (`[16][0]`) allocated and zeroed the scratch with no active mark, so a release from
    another task in that time would have freed the scratch under the zeroing; it now runs under
    the same mark as a step (`damage_self_test_settle` ends both), and a begin the lease ended
    during is refused with the scratch freed. No observed failure; the window matches the step's.

- **The Phase 2 candidate (2026-09-15 evening, Damage `HANDOFF.md` §60; `FIRMWARE.md` §4), not flashed:**
  `patches/damage_draw.c` adds image-lane modes 17–24 (a per-lens image draw with u16 dimensions, a string draw
  over a 224-entry table, a cache write with 4-byte-unit offsets, a clip and a present hint inside a batch, a
  fill, a LUT over a rect, save-under slots), off until the phone arms flag bit 2; `damage_ext.c` becomes
  contract 2 (a FLAGS_SET or CACHE_SIZE without the lease is refused, status 3), gains op 5 CACHE_SIZE (up to
  160 KiB), telemetry fields 23–25 (the last image-lane refusal: mode byte, reason, copy sequence — every refusal
  on the lane records one, v1 modes included) and 26 (the last transfer's path), and routes a hinted present
  through the JBD4010 record's per-row partial entry (`+0x2C`, the same six arguments as the async entry) from
  the Phase 1 refresh hook — no new site. The three link edits ported from upstream `c63710c` to our 2.2.6.10
  sites (LE 2M in the startup feature command, both fast records at 7.5 ms, the idle slow request bound to the
  fast record) are in `patch_compress.py`. Pin **`55746389…`** after the review of 2026-09-15 night (Damage
  `HANDOFF.md` §61; 31 entries, a 53,256-byte block — clang's inlining moved with the changes — 20 Thumb branches,
  371 KB below the OTA flag; `aacdc63a…` was the candidate before it): op 5 takes 64..160 KiB and a request no longer
  shares the allocated size's field, a per-lens pair is checked whole on both lenses, mode 19 checks length → lease →
  DRAW2 → record, mode 23 inside a step picks the self-test's slots by the step's mark (no swap), mode 16 records its
  refusals, the refusal record is read under a write count, and a hinted present is sent whole after a frame the
  panel-off path never transferred or while the overlay shows, the partial entry called with (0, 0, 0, y0, 640, y1).
  **Pin `f9ddf49f…` after the second review of the same night (Damage `HANDOFF.md` §62; 31 entries, a 53,724-byte
  block, 20 Thumb branches, 370 KB below the OTA flag; the same sites):** a partial refresh is taken only while the
  panel still shows the whole previous frame — a message that held the display gate and presented nothing, stock
  content in the framebuffer and every lease release point mark it stale, and the overlay switch is read once per
  copy; the live save-under slots are marked busy on the worker so a release point on another task defers its free;
  an image dropped because the gate came free with a frame still pending records reason 14; mode 19 re-reads each
  entry's bounds inside its write loop; mode 18's second pass records its refusal; telemetry takes fields 15 and 26
  together. The host harness now models the PANEL (a full refresh transfers the frame, a partial only its rows) and
  can run a job's copy apart from its refresh (`split`), which is what proves a hint belongs to its own frame.
  The host harness models the JBD4010 and A6N-G records (`ops`), a held display job (`hold`) and the partial call's
  arguments (`partial`); `test_damage_ext.py` (75 checks), `run_vectors.py` (the `flags`/`cachesize` ops, the `ref`
  expectation) and `run_self_test.py` (a cache write sent live, the control ops before the begin, no PASS for a
  skipped vector) cover it; Damage's simulator matches the C on the 13 v2 vectors.

- **Build C1, its first piece (F1, 2026-11-15; Damage `FIRMWARE.md` §5), not flashed — on the local branch
  `c1`:** the context gains every C1 field (four motion-instance slots, the engine's busy word, its thread's
  static blocks and 2 KiB stack, the notify records and counters, the survival record; 1,140 → 5,384 B, magic
  `0xC0FFEE6D`); `patches/damage_motion.c` holds the busy word — claims by compare-exchange from IDLE, the
  holder's settlement of PENDING, the release point — in one masked section (BASEPRI 0x30) with no call;
  every lease release point and mode 11 go through it, and the cache's release is its cache branch; modes
  12/19/25 write under the word; peek and its twin refuse a context whose record is ahead of the tick (the
  survival check); op 5 takes 64..256 KiB; telemetry fields 27–29 (the largest free block per arena); the
  reply buffers hold the record's worst case and a package that does not fit sets field 11 bit 5; mode 25,
  the deflated cache write (flag bit 5 ZWRITE). DamageCaps features `0x1ff`. Mode 26 is the build's next
  pieces. Pin **`661ab494…`** (32 entries, a 57,924-byte block, 21 Thumb branches, 366 KB below the OTA
  flag; the installed image's sites, none new); `c08e8ebc…` was the same without mode 25. The host tests
  (`test_damage_ext.py`, 95 checks) cover it; against the frozen vectors only `v2-cachesize` step 2 and
  `v2-refusals` step 7 differ, the two inputs C1 changes.
- **Build C1, its second piece (F2a, 2026-11-15), not flashed — on `c1`:** mode 26 (Damage `FIRMWARE.md`
  §5.4–§5.6, §5.8): the program record's walk and validator in §5.5's order (no shadow first; the (5)/(12)
  split as the build's decisions word it), PLAY / RETARGET / CLOSE, the `self` captures into the cache at
  `cap`, END painted into the shadow and its CRC, close-on-meet (areas by pair bounding boxes; the first read
  range and the capture range against modes 12/19/25), a live keyframe's and mode 11's closes, notify field
  114 from the ui_task (one capture per slot and one refusal, sent at the end of the worker), and the engine
  thread and its flags created at the first PLAY from the context's static memory. The thread's plan and the
  copy hook's drawing are the next piece (F2b): an instance opens, holds END in the shadow and stays
  drawing. A correction of F1 rides first (`f300c30`, pin `f594103a…`): a new context gets this boot's
  record at its creation. Pin **`be849713…`** (32 entries, a 74,520-byte block, 25 Thumb branches, 350 KB
  below the OTA flag; the installed image's sites, none new). The context grows to 6,152 B (the track
  states are 32-bit). `test_damage_ext.py` 143 checks; the frozen vectors differ only in the same two steps.
- **Build C1, its third piece (F2b, 2026-11-15), not flashed — on `c1`:** the engine's clock (Damage
  `FIRMWARE.md` §5.2, §5.3, §5.8). The engine thread plans from each drawing instance's t0, P, T and d (a pure
  function: `max(1, signed due − now)`, one period while a refresh is outstanding or after a failed try or put,
  for ever with nothing drawing), tries the display gate with a wait of 0 (`FUN_00441C44`; the handle checked
  non-null first) and queues one type-3 refresh with no direct job; its wait on its own flag is the only timed
  wait, pacing. `damage_engine_present` runs on the copy hook's three paths: it draws each drawing instance's
  due step into the framebuffer (direct and preserve paths; folds what was passed over, always draws step T),
  turns every drawing instance done on the stock path (the tail call and the `fb == 0` copy), clears the
  outstanding mark on every run and folds when the engine's word is held. A present that draws goes whole; one
  that draws a last step sets the stale mark for the next. A last step's notify 114 is built into the slot's
  owed record and sent by `damage_refresh_hook` after the refresh. Telemetry 30–34. The reads it rests on
  (the stack inside the context, the gate try's result, the RTOS wrappers) are cited by address in
  `damage_motion.c`. Pin **`40315503…`** (32 entries, a 77,440-byte block, 26 Thumb branches — the gate try
  added — 347 KB below the OTA flag; the installed image's 25 sites, none new). `test_damage_ext.py` 177
  checks; the frozen vectors differ only in the same two steps.
- **Build C1, the host runner and the build checks (F3, 2026-11-15), on `c1`; no patch source changed (pin
  `40315503…` stands):** `host/run_vectors.py` runs the C1 vector format (Damage `FIRMWARE.md` §5.10: the
  `wake` op; the `features` key, a vector run only on a build reporting exactly those bits; `N`, `W`, `G` in
  every step of such a vector — `host/README.md`), `host/run_self_test.py` skips the engine vectors by rule
  with a count and sends mode 25 live, and `tools/verify.py` gains three steps: 6 compares every code site
  with the installed build's patch set (`--installed`, default `damage`) and fails on a new one; 7 is the
  display task's stack check (the sources compiled again with `-fstack-usage` in a temporary directory, equal
  to the committed block; the hook's frame against the 270 B its in-frame stock copy leaves, the worst path
  against 0x800, the stock path a tail call); 8 prints the disassembly of every function holding `msr
  basepri` and fails on a call, a return or a branch out between the raise and its restore.
- **Build C1, the fix round after the vector meeting (FX1, 2026-11-15), not flashed — on `c1`:** the
  lead's rulings on the meeting (C1-R1). An accepted CLOSE presents (alone its own present, in a batch the
  batch's), and a CLOSE that ends an open instance marks the panel stale, so the lens shows END, not a
  mid-motion step. An unknown mode-26 sub is 3 bytes (else refused 1), then refused 12, its notify body
  with no slot. RETARGET's shape ([WAIT], [one move] or [WAIT, one move]; it never allowed a trailing
  WAIT) is checked right after reason 16 from the instance's own program, before the new walk. The copy
  hook's direct path draws only under a live lease: after a lapse nothing has noticed, a v1 frame's present
  turns the drawing instances done with no notify and goes whole. `tools/verify.py` step 7 gains two
  checks: Damage's own callee chain under the hook within the stock copy's 1,512 B (§5.2's estimate; the
  spec's 1 KiB plant now fails it), and the engine thread's own stack — its Damage frames, the stock code
  it calls at a constant address walked statically in the stock image (bl followed, the sp tracked;
  register calls, calls outside the app and recursion listed), the exception frames — against its 2,048 B
  less the top's 8-B round-down. `test_damage_ext.py` gains the rulings' pins and the C's readings the
  rulings kept (a leading WAIT after a RETARGET, ease on every segment, the container's list first, the
  overshoot clamp). Pin **`a5dea0e8…`**. Against the frozen vectors exactly the steps item 1 reaches differ
  (`v3-close` 3–6, `v3-retarget` 10–19); items 8, 9 and the lease reach none, and wait for new inputs.
- **Build C1, the fix round after review pass 1 (FX3, 2026-11-15), not flashed — on `c1`:** the lead's rulings
  (C1-R2; no new mechanism in the firmware). Mode 25's list write checks the lease again after the inflate
  (refused 3), so a release point during the inflate no longer leaves a cache allocated with no lease; mode 25
  now has the window modes 12 and 19 have. `tools/verify.py` step 6 prints the symbol each branch site lands
  on in the built object and fails a site that lands anywhere but on a function's entry; step 8 requires the
  load and the store of the busy word itself (its offset from a probe compile) inside each masked section and
  lists every other store to it, failing a plain one outside the section. `test_damage_ext.py` gains the
  mode-25 lapse (the shim's `inflatelapse`), the stale mark of close-on-meet and of a live keyframe in a
  hinted batch, the extent's lower clamp (reached only through a planted table, the shim's `cachepoke`: no
  input the checks accept reaches it) and the survival check at the tick's wrap as built. Pin
  **`fa931b60…`**, a 77,368-B block.
- **Build C1, the fix round after review pass 2 (FX5, 2026-11-17), not flashed — on `c1`:** the lead's rulings
  (C1-R5 section A; no new mechanism in the firmware). Mode 25's list write checks DRAW2 and ZWRITE again after
  its inflate, after the lease, in §5.9's order (refused 9, then 15): a release and a fresh acquire during the
  inflate no longer let the old session's list into a session that armed nothing. `tools/verify.py`: step 8
  reads what a register holds along the function's control flow (every path; moves, immediate adds, writeback,
  str/strd spills), fails a store of the busy word's width at offset 0 that it cannot place, requires every
  exclusive store to the word to have a compare-exchange's shape (an ldrex of it, the value tested against IDLE
  or ACTIVE, the other value stored on the equal side), and holds a source rule (the word named only in the
  claim and the let-down as an `__atomic_compare_exchange_n`'s word, in `damage_engine_decide` and in its
  declaration); step 6 fails a branch site that does not land on the function its description names, or that is
  a BL or B.W on the installed build and is not one of the same kind, naming the same target, here; step 7 fails a
  call through a register in Damage's code under the engine thread that it cannot walk, and checks the copy
  hook's and the refresh hook's walked depths against 0x800 − 56 − 210. Comments name the cache-with-no-lease
  window (allocation and zeroing), the 2^31-tick gap's two caches in heap 13, and the held word an adopted
  context keeps (a comment-only commit: the patch set came back byte-identical). The host shim's `inflatelapse`
  carries settings requests. Pin **`0dab2154…`**; the 50 frozen vectors fill byte-identically.
- **Build C1, the tool round after the focused read (FX7, 2026-11-17), not flashed — on `c1`:** the lead's
  rulings (C1-R6 section A; the candidate's code does not change, pin **`0dab2154…`** stands). `tools/verify.py`:
  the object is read with its relocations, so a call to a global function is in every call graph and a call whose
  target is not read fails; a call register's constant, the hook's tail call, the raise's value and the saved
  register are read along every path (a conditional return writes nothing on the path that goes on); a branch or
  call from outside into a masked section fails; a call made while an argument register its callee reads holds
  the busy word's address fails, and in `damage_engine_decide` the word's address is never taken; a non-branch
  code site whose bytes differ from the installed build's fails unless it is named, with its reason, in
  `NAMED_BYTE_CHANGES` (empty); `RECORD_CALLS` binds only to the call loaded through the record's entry.
  `python3 tools/verify.py --selftest` keeps the readers' synthetic cases. Comments only in `patches/` (the
  allocation window under a release and a fresh acquire, the held word's whole reach, mode 25's second flags
  read); the regenerated patch set is byte-identical.
- **Build C2, its first stage (F0, 2026-11-18) — on `c2`, tools only:** `tools/verify.py` step 8 reads, or fails,
  the four limits C1 left in its resolver (C1-R6 D). A table branch or any other computed jump in the object fails
  (its targets have no edge; the build has `-fno-jump-tables`, so there are none). A store over the word's own
  offset through a register the walk cannot read fails, as one at offset 0 already did; a store-multiple is placed
  like any store; a store-release or vector store off sp fails. A stack slot is also written by a store through a
  copy of sp (a forward pass follows which registers and slots hold sp plus an offset), by a move of sp, and, once
  the function takes the address of an object at or below the slot, by a call; a load through a copy of sp reads
  its slot. A register written besides the first operand (umull's high half and the other two-result forms, an
  ldm or stm writeback, an svc) is written. On today's build every check passes as before (33 now) and the store
  listing is unchanged; `--selftest` keeps a hand-laid plant for each limit and a look-alike that passes. No patch
  source changed; pin **`0dab2154…`** stands.
- **Build C2, its tool stage after the focused read (F0b, 2026-11-18) — on `c2`, tools only:** the lead's rulings on
  the read (subject A). `tools/verify.py` step 8: the forward pass's sets mean "may hold a copy of sp", so a register
  that holds a copy on some paths only is no longer read as one (the one write of a slot, a load's or an ldm's one
  value), and a store that may write a slot leaves it maybe without one; where paths meet, up to 8 offsets are read
  before a value counts as an index; a copy moves with sp (a push or pop is a store or load at sp); what a store
  through a copy whose offset is not read, or a call, may reach is read from the least offset that copy, or the copies
  the call can read, may hold, no longer from the lowest offset in the text (a register added to a copy is read as an
  index, not below it); an instruction other than an entry or nop with no predecessor fails; every store form step 8
  does not decode fails, through sp too, and an svc is a call; a store over the word's offset through a base read as
  anything but the struct's is not placed. Kept as limits: a copy of sp laundered through memory or a callee (a load
  through it reads as a base pointer, and a store through it is no write of the slot it hits; reading such slots as
  possible copies fails today's tree once); the call arguments the stack reading leaves unread pass the call check,
  are listed, and step 8 fails when their number differs from `UNREAD_ARGS` (29 at this pin, read by hand).
  `tools/mutate.py`: meet-skip-19 and meet-skip-25 follow FX5's rename and build again (the vectors catch both); a run
  that skipped a mutant exits 3. On today's build every check passes (35 now) and the store listing is unchanged;
  `--selftest` 57. No patch source changed; pin **`0dab2154…`** stands.
- **Build C1 installed (2026-11-18):** the image of branch `c1`, pin
  **`0dab2154d977af39f56d988976fedd32df513af7a966f4c0e748b9ca8062fb1b`**, was flashed to both lenses on 2026-11-18,
  one lens at a time, each on Adam's go (Damage `HANDOFF.md` §88). Before it the glasses ran branch `damage`'s
  `48172b62…` (Phase 2). From here `tools/verify.py` compares a candidate's sites with `c1`'s by default
  (`DEFAULT_INSTALLED`), so on build C2 the one new site it lists is checked against the image on the glasses, not
  the one before it. No patch source changed.
- **Build C2, its first patch stage (F1, 2026-11-18; Damage `FIRMWARE.md` §6), not flashed — on `c2`:** local input.
  `patches/damage_input.c` (new): image mode 27 (SET, CLEAR, LIST of a per-lens binding table: 8 entries, 4 lists,
  checked under the engine's busy word, the empty table after every release point) and the input hook — one new
  site, `bl damage_input_hook` at `0x00443FB0`, the ui_task event loop's only call to the stock input dispatcher —
  which, when a ring or temple gesture matches a bound entry on the EvenHub page, takes a sequence number S, opens a
  **local** instance of C1's engine (drawn on the panel, never written into the shadow) and reports it in notify
  field 115; every gesture is then handed to the stock dispatcher unchanged, as a tail call. `damage_motion.c`: mode
  26 gains COMMIT, DISCARD and SETTLE (the phone's answers, keyed by S), a local instance holds at its last step and
  owes no 114, and the release points set the table not live and S to 0 inside the masked section.
  `damage_ext.c`: flag bit 4 BIND, DamageCaps bit 10 (features `0x5ff`), telemetry 35–39. The host harness models
  the dispatcher as a counting stub and gains the `input` and `page` ops and the `K` key. Candidate pin
  **`7ce82312…`** (33 patches, an 88,732-byte block, 280 KB below the OTA flag); `tools/verify.py` fails step 6 on
  the new site until build F2 names it, and step 8's A6-1 check and its unread-argument count, each read by hand in
  the stage's report.
- **Build C2, its second patch stage (F2, 2026-11-18; Damage `FIRMWARE.md` §6.6), not flashed — on `c2`:** the
  vertical-scale draw, the rulings on the points F1 found silent, and the build's checks. `patches/damage_draw.c`: image
  mode 28 (`0x9C` per lens, 10 or 12 B), mode 17's record drawn H rows tall (1..2048) — output row r takes source row
  ⌊(2r + 1)·h / (2H)⌋, columns as stored; clip, options, transparency, the gate and the batch's and self-test step's
  lists as mode 17; order no shadow 4, length 1, the lease 3, DRAW2 9, H 12, the record 5. `patches/damage_motion.c`: a
  DRAW segment's h0, h1 and anchor — H eased from h0 to h1 (both 0: as stored), anchor 0 top, 1 centre, 2 bottom; at
  every values check (PLAY, RETARGET, COMMIT, a fire) both 0, or both 1..2048 with every step's eased H inside 1..2048,
  else 12; on any other verb h0/h1 and the anchor keep C1's refusals; a RETARGET's restart moves H from the rows this
  lens last drew, clamped to 1..2048. While the binding table is not live, a COMMIT, DISCARD or SETTLE naming a list
  reads count 0 (refused 12, no cursor written). `patches/debug.c`: the diagnostic overlay takes its caller's context
  instead of a get, so the copy hook never makes a context (an allocation) on the display task. `tools/verify.py`:
  step 6 names the one new site in `NAMED_NEW_SITES` (`0x00443FB0`, the ui_task event loop's only call to the stock
  input dispatcher: an event loop, not a boot-time path) and checks that every exit of `damage_input_hook` is a tail
  call to `0x00442D87` with the frame released and r0, r1 the entry's; step 7 walks the input hook against the
  ui_task's 0xC000 stack; step 8 holds the A6-1 calls read at instruction level in `WORD_ARGS_READ`, checks that the
  masked section stores `bind_live` and S, and `UNREAD_ARGS` is 30. `tools/mutate.py`: the input hook, mode 27 and
  the overlay in `SOURCES`, the fire's one-line refusals as checks, C2's entries. Candidate pin **`d0694877…`**.
  - **A6-1, read at instruction level (`WORD_ARGS_READ`).** `damage_engine_present`'s preserve-path tail runs after
    the inlined let-down, which leaves the busy word's address in r3. (1) `bl cfw_draw_flags`: through the overlay's
    old `getCustomCfwContext()` the value reached `cfw_context_create` → `cfw_malloc` → the stock allocator
    `FUN_00474CD2` → the heap's lock `FUN_004497B6`, the heap `FUN_004D0722`, the give `FUN_0044981C` and a log
    function `FUN_004733EE` that calls through a pointer, none of which writes r3 first: a store through it could not
    be ruled out, so the source changed (the caller's context). In the candidate `cfw_draw_flags` writes r3 before
    any read and hands it to no call (step 8's argument reading; a register-following pass over the object agrees).
    (2) `blx r1` to `FUN_0047510E` (`0x0047510F`, the data cache's clean of the framebuffer), read with
    `research/fwread.py dis 0x47510e 0x4751c8`: the early exit (`0x00475118`–`0x00475122`, the cache off) writes only
    r0 and r1; the descriptor branch (`0x00475168`–`0x0047518A`) reads r0, r1 and r2 and stores only
    through r0 = the literal `0xE000EF68` (DCCMVAC); the r0 = 0 branch writes r3 (`ubfx r3, r1, #3, #10` at
    `0x0047513A`) before its one read and stores only through the literals `0xE000ED84` and `0xE000EF6C`; no call;
    `pop {r4}; bx lr` at `0x00475190`. No path reads r3 before writing it, so none stores through it: recorded.
  - **The unread call arguments, 30** (c1's 29, less three gone from `damage_op_motion`'s tail, plus F1's two and
    F2's two). F2's: `damage_motion_source`'s call of `damage_render_scaled` with r1 = its own stacked fifth argument
    `c` (a pointer to `damage_motion_paint`'s stack clip) and r2 = its sixth, `x` (a coordinate), each reloaded from
    its incoming stack slot — not the word's address (the sources name `eng_busy` only in the claim, the let-down and
    the decision). F1's: `damage_op_motion`'s calls of `damage_motion_apply` and `damage_motion_commit`, r3 = the
    stacked `rl`.
- **Build C2, the fix round after the fork's first review pass (2026-11-18), not flashed — on `c2`:** a DRAW whose
  source is `self` with h0/h1 not 0 is refused 12 (a scaled DRAW's source is a record; the scaled capture's drawing
  is gone); the input hook takes its entry stamp only once a context is found (with no context it is the peek and the
  stock call), and a fire's field 16 and field 37 are omitted when the cycle counter was not running (DEMCR's TRCENA,
  which a stock power path clears, and DWT_CTRL's CYCCNTENA, read, never written); mode 27's unreachable self-test
  re-check is removed (its mode-26 twin in `damage_motion_gate` stays: C2 does not touch that function). `verify.py`'s
  hook-exit check reads a tail call made before any push as made with no frame (clang now shrink-wraps the hook);
  the copy hook's check is unchanged. Host pins: the scaled `self` refusal, mode 27's unknown-sub guard, fields 16
  and 37 untimed; the shim's `trcena 0|1`. The A6-1 record and the 30 unread call arguments are the same sites,
  read again on the new object. Candidate pin **`37ba4955…`**.
- **Build C2, the last fix round after the second review pass (2026-11-18), not flashed — on `c2`:** a matched input entry
  turns the cycle counter on (the DWT unlock and enable, now `debug.c`'s `cfw_dwt_enable`, the same writes
  `cfw_time_start` makes at every timed present) before it takes the fire's stamp, so the first notch after stock stopped
  the counter is timed; a counter found stopped at the interval's end still leaves field 16 out and field 37 unrecorded.
  Nothing is written on a touch that matches no entry or before the peek. `verify.py`: `UNREAD_ARGS` holds its 30 sites
  (function, call target, register) and FAILS on any difference, as `WORD_ARGS_READ` does. Host: the cold first fire,
  a stop inside the interval (the shim's `doortrc`), a stop before step 1. Candidate pin **`b3f04453…`**.
- **`tools/verify.py` after the C2 flash review (2026-11-19) — on `c2`, tools only; the image unchanged (pin
  `b3f04453…`):** the review's two gaps in the tool (reader A, A4) closed. Step 5 recomputes, with the file's own code,
  every checksum and size the header stores: the main app's preamble CRC-32 over `payload[8:ps]` (the one the boot
  program tests at the next start, which the flasher does not check), each component's TOC and subheader CRC-32C,
  each TOC size against ps + 128, each payload inside the file and the main app's ending at the file's end, and the
  preamble's top byte against the stock image's. That code must first reproduce all 20 such values in the stock
  image (Even's own) or the step FAILS. Step 6 classes every patch by its file offset, never by its description, and
  lists them in file order. A patch outside the main app's code past its preamble is the append at the payload's end
  or one of the six header fields in `NAMED_OUTSIDE_CODE` (each with its reason, at its offset, 4 bytes, written
  once). Anything else FAILS. Before this change, a patch in components 0 to 4 or in the preamble's other words
  printed "metadata" and no check failed, and so did a new code site whose description held "crc" or "preamble"
  (it skipped `NAMED_NEW_SITES`). The summary gives the count of checks. `--selftest` adds 25 cases on the stock image
  and the committed set. Each case is made to FAIL by one changed byte (a preamble byte with the CRC-32Cs
  recomputed, the form the flasher accepts), by one moved, widened, doubled or removed patch, or by a wrong CRC.
- **Build C2 installed (2026-11-19):** the image of branch `c2`, pin
  **`b3f044539d62a97b37a92686ecf754359ed883b67da87f1d1aac982d61bf611d`**, was flashed to both lenses on 2026-11-19, on
  Adam's go (Damage `HANDOFF.md`). Before it the glasses ran branch `c1`'s `0dab2154…` (build C1). From here
  `tools/verify.py` compares a candidate's sites with `c2`'s by default (`DEFAULT_INSTALLED`). C2's one new site
  (`0x00443FB0`, `bl damage_input_hook`) is on the installed build now, so `NAMED_NEW_SITES` is empty: a candidate that
  adds any site FAILS step 6 until a person names it there (build C3 adds none, Damage `FIRMWARE.md` §7). The
  self-test keeps C2's site as its example and adds two cases (nothing new and nothing named passes; C2's site seen as
  new again, as with the reference left at `c1`, FAILS). No patch source changed.
- **Build C3, its first patch stage (F1, 2026-11-19; Damage `FIRMWARE.md` §7), not flashed — on `c3`:** version-2
  program records, the owning instance, the source `new`, the flag and caps. `cfw_context.h`: every part's context
  fields (per instance the record's version and flags, the owns mark, the path bit, PLAY-AFTER's recorded triple, the
  cost C; per track the drawn width; at the context's tail the byte table, the shadow the last direct copy took, the
  queued job's owned rects and the kept starts per slot and record segment — at the tail so the engine's busy word stays
  at an offset a 12-bit immediate reaches, `0xF10` of `0xFFF`; per list the RING flag), `CFW_CTX_MAGIC` `0xC0FFEE6F`,
  the telemetry and 115 bounds. `damage_ext.c`: DamageCaps bit 11 (features `0xdff`), flag bit 6 EFFECTS, telemetry 40. `damage_motion.c`:
  the version-2 walk (the 8-B header, OWN and LAND, version 2 only with EFFECTS as the message or fire read it, 40-B
  segments, pref 14-17, the per-verb field and anchor rules, DRAW and REVEAL kind 4 and the backdrop 0x21, the context
  rules, RETARGET's shape rule, the none-backdrop rule for version 2); the owning instance (an OWN PLAY writes no END,
  meets by its owned rect, draws only at k > d, LAND copies the shadow into the owned rect at step T; every close and
  the stock path end the mark); `damage_present_owners` (the job's owned rects recorded under the word before
  present_shadow publishes the job; with no owner open, no claim and C2's copy); `new` as source and backdrop, unscaled
  (byte copies; DRAW through the byte table). `zlib_glue.c`: the direct path copies the shadow everywhere but the job's
  rects, nibble-exact (C2's `copy_panel` when there are none). `damage_input.c`: refusal 19 in the fire's step 11
  before 17's test. `damage_draw.c`: every engine renderer clips its output rect to its area before it walks it.
  Stage limits, marked in the source and refused 5 until their stages: PIECES, SHRINK, GLYPHS (F3, F4), a DRAW's
  w0/w1 and source window and a scaled `new` (F5). No new site. Host: `own N`, `pfail`, `snapdoor HEX`, `visits`;
  `test_damage_ext.py --only NAME`. The image is not rebuilt in this stage (`cfw_patches.json` is C2's).
- **Build C3, its second patch stage (F2, 2026-11-19; Damage `FIRMWARE.md` §7.3, §7.12), not flashed — on `c3`:** the
  fast DRAW path and C3's one new site. **The site:** `bl damage_container_destroy` at `0x00493DAC`, evenhub_container_list_
  destroy's call of `common_image_destroy` `FUN_004DCA3C` — the only way to stock's one free of the image container's
  buffer A (Damage `private/c3-design/C3-F2-facts.md`: the display gate does not cover that free and nothing the copy hook
  reads shows it). With no context or EFFECTS clear it calls the stock function and nothing else; armed, it takes the
  display gate as `FUN_0047381E` takes it (its 1,000-tick wait, the result read: a pending job is copied first, or
  withdrawn when the gate is not had), claims the engine word, ends every owning instance as a close ends it, withdraws
  the published shadow pointer, lets the word and the gate go, sends the close bodies, then calls the stock function. It
  runs only when an EvenHub page is rebuilt or left, not on a start path (`FORK.md` §3.1); `verify.py`'s
  `NAMED_NEW_SITES` names it. `present_shadow` publishes the live shadow pointer; the preserve path reads it under the
  word. **The fast DRAW path:** the renderer is the instance's, chosen by the walk that opens it from the EFFECTS value
  the PLAY or fire read, kept through a FLAGS_SET and a RETARGET; that walk keeps, for each DRAW or REVEAL segment of a
  record, the stream position of the first source row any of its steps can show (`damage_rle_keep`, in the validating
  walk), a RETARGET recomputes them over its restart's states; a step reads only inside the kept stream from its start,
  stops after its last shown row, writes unscaled runs as whole bytes through the LUT and decodes each scaled source row
  once into a 320-B row buffer written through the byte table (`damage_fast_draw`). An instance opened with EFFECTS
  clear runs C2's renderers. Host: `fastforce`, `keepcut`, `walked`, `keep`, `fastfall`, `fastdiff` (the renderers'
  differential test), `destroy`, `create`, `ctxcrc`; `run_vectors.py --fast on|off` (the twice-run). The patch set is
  not regenerated in this stage.
- **Build C3, its third patch stage (F3, 2026-11-19; Damage `FIRMWARE.md` §7.2, §7.4, §7.5), not flashed — on `c3`:**
  PIECES and SHRINK, the in-place verbs of OWN programs. `patches/damage_effects.c` (new, included after
  `damage_motion.c`): §7.6's hash; an in-place track's one moving segment, its level L and G(b -> k) as a byte table;
  PIECES layer old in place from base step b = d (rows by grid band — up-movers ascending, down-movers descending, then
  the vacated rows — each through the 320-B row buffer and G's byte table, the vacate level not passed through G); layer
  new from the live shadow (stagger, reseed, transparency); SHRINK in place (the drop order's kept rows and columns;
  rows by the same order rule; columns a pixel at a time when the width scales), its kept-index marks in the context.
  `damage_motion.c`: F1's stage limit kept for GLYPHS only; PIECES' and SHRINK's field rules (5); in place only in an OWN
  program; an in-place track's backdrop none and every non-WAIT segment's ease rising (5); a staggered table read at
  n = steps - stagger; the values' 12s (the grid, the models, the factor's ends, stagger, the vacate level, every eased
  level, SHRINK's sizes) and the in-place track's rules (one moving segment, the first and only in-place track, no later
  track meeting it while it moves pixels); E never read past a table's own n. The destroy site keys on an owner being
  open, not on EFFECTS (C3-decisions K.2). Host: a model of §7.4/§7.5 written from the text, the fold-invariant harness,
  the refusals. The patch set is not regenerated in this stage.
- **Build C3, its fourth patch stage (F4, 2026-11-19; Damage `FIRMWARE.md` §7.6, §7.12), not flashed — on `c3`:**
  GLYPHS, and the display task's stack brought back (C3-decisions M). **The stack:** every buffer of more than about 64 B
  the engine's draws use is in the context's scratch, used only by the holder of the engine word: `eng_rowbuf` (320 B:
  PIECES layer old, SHRINK, the fast path's scaled draw), `eng_marks` (SHRINK, and PIECES layer old's done rows),
  `eng_glyph_seen` (GLYPHS' walk); the engine path under the copy hook is 996 B (F3: 1,364; C2: 572). `verify.py`'s
  EXC_FRAMES is 212 B, read on the installed image: tasks run on the PSP with PSPLIM at their stack base; an exception
  stacks 104 B there with FP state live (ASPEN set, TS clear, the image secure only) plus 4 B of alignment, and a switch
  away adds s16-s31 (64 B) and 40 B. **GLYPHS** (`damage_effects.c`): F1's stage limit is gone; the walk (under the
  word) walks the cell table, the list aux0 selects or the rain record, the alphabet, every font and every glyph record a
  cell's codes and the alphabet name, each (font, code) once a walk (a list grouped by font); codes 0 and 32 name no
  record and are never read in a font; the reserved bytes of the table, the list and the rain record are 5; rain with
  reveal 1 or 2 is in place, OWN only (5), with still offsets (12), and reveal 1 reads the live shadow. The draw reads
  no glyph again (a stream that runs out ends that glyph), clips a rain glyph to its cell and everything to the area.
  Host: `glyphcut N`, `glyphwalks`; a model of CELLS' schedule and of the rain's heads written from the text; the fold
  invariant for rain in place. Not built here: the step budget's GLYPHS terms (F5, with the budget). The patch set is
  not regenerated in this stage.
- **Build C3, its fifth patch stage and its checks (F5, 2026-11-20; Damage `FIRMWARE.md` §7.5, §7.7–§7.10, §7.12), not
  flashed — on `c3`; the candidate `cdb9c14f08d8f3a4a45bd62a1df35839584e5ecbc0250aa79504e2ef89e9ee0c` (`OUT_SHA256`).**
  The two-axis DRAW (w0/w1, the column map, the horizontal anchor), the source window (aux0/aux1, decided at the record in
  the walk), a scaled `new`; a version-2 instance always on the fast path (a COMMIT's END too, from the starts its walk
  kept); RETARGET restarts W from the width last drawn. PLAY-AFTER (mode 26 sub 8): PLAY's close pass keeping an owner in
  slot `after`, which it records; t0 after a drawing owner's last step; nothing due while t0 is ahead or the recorded owner
  draws (the plan; the copy hook on the slot states as its present began, on every path); its first step empties a done
  recorded owner silently. The ring list (mode 27 sub 4), SET's kind 3, field 18. The plan's late step (1 tick after a
  present that drew with every due slot one step late). The step budget: each instance's C from its naming walk (64-bit,
  both lenses' rects, §7.12's terms; the glyph marks keep each walked code's RLE length), the sum over the slots drawing
  after the operation's closes with f(i) = max(C_i, Σ f(waiters)), 8,000,000. Telemetry 41: the display task's own stack
  margin (its 0xA5 fill counted up from TCB->pxStack, read by the display task in the refresh hook, EFFECTS only).
  `verify.py` 44 of 44: step 6 C2's sites plus `0x00493DAC`; step 7 the engine path 908 B; step 8's records re-read
  by hand at instruction level —
  - **UNREAD_ARGS 30 -> 92.** One resolved (`damage_motion_value`'s call of `damage_motion_seg`). The 63 call sites added,
    by what the register holds at the call (followed through its stack slot to the source's argument):
    `display_copy_hook` -> `damage_engine_present` r0 the context, r2 0 or the job's shadow (`ctx->direct_shadow`);
    -> `cfw_draw_flags` r0 the context, r1 the framebuffer; `blx 0x0047510F` r2 a 16-bit field or 0.
    `damage_engine_present` -> `damage_motion_paint` r0, `cfw_draw_flags` r0, `damage_engine_decide` r0 the context;
    -> `damage_engine_note_done` r0 the context, r1 the slot. `damage_motion_paint` -> `damage_effects_paint`,
    `damage_motion_value`, `damage_motion_source`: r0 the context, r1 the instance (an entry argument) or the track
    (`&in->track[t]`, inside eng_inst[0..3] or a message's candidate on the ui_task's stack), r2 the buffer, the track
    index or the context's eval (ctx + 0x2754), r3 the shadow or the buffer. `damage_effects_paint` -> `damage_mover_of`
    r2 the track index; -> `damage_pieces_old`/`damage_shrink` r3 the lens. `damage_pieces_old`/`damage_shrink` ->
    `damage_mover_G` r1 the mover (a local of `damage_effects_paint`), r2 b, r3 k; `damage_pieces_old`/`damage_pieces_new`
    -> `damage_pieces_D` r0 the mover's segment, r2 the lens. `damage_motion_source` -> `damage_motion_fast` r3 the clip (a
    local of the paint); -> `damage_row_blit` r2 a column. `damage_motion_fast` -> `damage_row_blit` r2 a column.
    `damage_motion_value` -> `damage_motion_source_size` r2 the eval's segment, r3 the eval's width field. `damage_glyphs_walk`
    -> `damage_glyphs_alphabet`/`_alpha_in`/`_glyph` r2/r3 the walk's `lo` and `hi` (locals of `damage_motion_walk_as`).
    `damage_op_motion` -> `damage_budget_ok` r2 the slot; -> `damage_motion_closes` r2 the slot, r3 `after` or 0xFF.
    `damage_refresh_hook` -> the panel refresh `0x004CA565` r2/r3 its own arguments or 0 and the hint's first row. None
    is the busy word's address, which only the claim, the let-down and `damage_engine_decide` form (ctx + 0xF18, the
    first byte past eng_inst[3]).
  - **WORD_ARGS_READ 1 -> 3**: `damage_container_destroy`'s calls of `damage_motion_send_ui` (it writes r1 before any
    read, and with no context returns without reading it) and of the gate's give `FUN_0047386A` (pushes r2/r3, calls the
    IPSR test `FUN_00442228`, writes r1 on every path before its next call), the word's address left in r1 by the
    inlined let-down.
  - **STORES_READ (new, 3)**: the deferred empty's state byte (`eng_inst[after]`, after below 4 tested first), the
    refresh hook's `eng_owed_mask` (ctx + 0x185C, spilled), `damage_motion_seg`'s first store (its fifth argument, a
    damage_seg: a local, an eval's on a stack, or ctx->eng_eval.g).
  Step 7 watched to FAIL with a planted 1 KiB array in `damage_glyphs_paint` (the worst path 2,276 B); step 8 with a plain
  store of the word there (the source rule and the object's plain store). Host: `ring N`, `puttick N`, `cost N`,
  `stackplant USED`. `tools/mutate.py`: `damage_effects.c` and C3's validators in its lists, `--new REF` (the sites a
  stage added).

A local convenience: `g2_2.2.6.10.bin` in the repo root may be a symlink to Damage's archived stock
image (`*.bin` is ignored by git).

Remotes: `github` = this fork on GitHub (`https://github.com/expectbugs/damage-cfw`, branch
`damage` tracks it), `origin` = upstream g2flash (fetch only, never pushed to), `reference` = the
pinned local clone at `~/damagewm/reference/g2flash`.
