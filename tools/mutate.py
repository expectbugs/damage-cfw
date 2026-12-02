#!/usr/bin/env python3
"""Which of the patch sources' refusal guards does the gate set actually PROVE?

Context: a personal device, the published patch method, display-rendering work. This is a
measuring tool, not a build step. It never touches the working tree: every mutant is built in a
COPY under a temporary directory, and the real `patches/` and `build_cfw.sh` are only read.

The question it answers is the one a green gate set cannot: for each guard that refuses a
message, would the gates notice if it stopped guarding? It neutralises one guard at a time —
`if (COND) { damage_refuse(...); return -1; }` becomes `if (0) { ... }` — rebuilds the host
harness from the mutated copy and runs the three host gates. A guard no gate reacts to is a
guard nothing proves.

    python3 tools/mutate.py                 # every site and every hand-written mutant
    python3 tools/mutate.py --file damage_draw.c --limit 20
    python3 tools/mutate.py --list          # just enumerate the sites, build nothing
    python3 tools/mutate.py --only extra --id claim-exchange --tmp DIR --json OUT.json
    python3 tools/mutate.py --wrap "LIMITER 6 1800" --json OUT.json   # each gate script under a machine's limit wrapper

The 2026-09-16 run found 39 of 106 sites caught and 55 reachable ones caught by nothing — the
largest being the lease (3) and DRAW2 (9) checks of six of the eight v2 modes, which
`FIRMWARE.md` §4 opens by requiring (Damage `HANDOFF.md` §64.1). The remaining uncovered list is
what a vector pass should work from. A dozen sites are structurally unreachable on the host (no
shadow, an allocation that cannot fail there); those show as NOT CAUGHT and are named in §64.5.

A mutant that fails to BUILD is reported as such, not counted as caught, and the run exits 3 (C2 F0b: a run that
skipped a mutant is not a clean run; a one-line site in either form, an EXTRA entry, or step 8's ARM build of one).

Each mutant is a clang rebuild plus all three gate suites — a few seconds on beardos since the
2026-11-12 shim (the hex read in one pass) — so a full sweep is tens of minutes. Use `--file`,
`--only`, `--id` and `--limit` while iterating.

Two operators (2026-11-12, Damage's vector pass). Replacing a condition by `0` also removes any
work the condition does: `if (!damage_image2_at(ctx, off, &img))` is the call that FILLS `img`, so
that mutant drew from an unfilled struct and left the harness not returning, and two others were
"caught" only because the work went with the check (mode 23's capture rect was in fact pinned by
nothing). Where a condition contains a call, the site is also run as `if ((COND) && 0)` — the call
made, its answer ignored — and both verdicts are printed; `--list` marks those sites. The call-kept
verdict is the one that says whether the REFUSAL is pinned.

The budget ends the whole gate run: each gate script starts in its own session and every process of
that session is ended when the budget runs out, so the `cfw_host` a hung mutant left spinning goes with
it (the 2026-11-10 sweep left one on a core for three hours: ending the script alone left its child).
The session is ended the same way when this tool stops on Ctrl-C, SIGTERM or SIGHUP. By the session, not
the process group (AFX-3): under a `--wrap` whose shell runs `timeout` the gate is in a group of
`timeout`'s own. `host/test_mutate_stop.py` checks it; run it after any change to the stop path.

C1 (Damage FIRMWARE.md §5; the build's instruments stage, 2026-11-16). Three kinds of mutant now:
  - `guard`  the one-line refusal guard above, matched more widely: the guard's block may run calls
             before its `damage_refuse` (the post-claim guards' `damage_engine_letdown(ctx);`, the
             self-test's settle), and a trailing `/* ... */` comment no longer hides a guard (mode
             25's lease re-check and eight of zlib_glue.c's were invisible to the old pattern);
  - `check`  a one-line `if (COND) return 0;` inside the motion validators (CHECK_FUNCS: the record
             walk and the other §5.5 checks), each of which a whole-validator guard depends on;
  - `extra`  the hand-written mechanism mutants in EXTRA, for what a one-line pattern cannot
             express: the engine's busy word, the plan, the stale mark at each kind of close,
             close-on-meet per cache writer, the survival record, the notify, §5.5's order. Each
             entry names the guard it removes and the test or vector that should catch it, and is
             a list of exact edits (each `old` must occur exactly once in the pristine source, or
             the entry fails loudly at `--list` and before any run).
An EXTRA entry marked `arm` also runs `tools/verify.py` step 8 (the masked section, read in the ARM
build of the copy's sources; since C2 F2 with WORD_ARGS_READ, and the input hook's exit check of step 6): the host has no interrupts and its mask is a no-op (CFW_HOST), so a
mutant of the section is visible only there; such an entry counts as caught when either the host
gates or step 8 react, and both verdicts are printed. Before any mutant the unmutated copy must pass every
gate the run uses (a red base would make every mutant "caught"); the run stops if it does not.
`--tmp DIR` puts the temporary copy under DIR; `--json PATH` writes every verdict; the vectors are
whatever `DAMAGE_VECTORS` names (host/run_vectors.py), printed at the start.
"""
import argparse, contextlib, importlib.util, io, json, os, pathlib, re, shutil, signal, subprocess, sys, tempfile, time

ROOT = pathlib.Path(__file__).resolve().parent.parent
SOURCES = ["damage_draw.c", "damage_ext.c", "texture_cache.c", "zlib_glue.c",
           # C1: the engine, and every other .c the build changed (cfw_context.h, malloc.h, texture_cache.h and
           # patches_main.c hold declarations and includes only)
           "damage_motion.c", "cfw_context.c", "malloc.c", "settings_ext.c",
           # C2 (Damage FIRMWARE.md §6): the input hook and mode 27; debug.c for the overlay's context (C2 F2)
           "damage_input.c", "debug.c",
           # C3 (Damage FIRMWARE.md §7): PIECES, SHRINK, GLYPHS and the hash
           "damage_effects.c"]
# a guard and its refusal on one line: `if (COND) { [call(...); ...] damage_refuse(...); return -1; }  [/* ... */]`
GUARD = re.compile(r"^(\s*)if\s*\((?P<cond>.+?)\)\s*\{\s*(?:[A-Za-z_]\w*\([^;{}]*\)\s*;\s*)*"
                   r"damage_refuse\([^;]*\)\s*;\s*return\s+-1\s*;\s*\}\s*(?:/\*.*?\*/\s*)?$")
# a validator's one-line check: `if (COND) return 0;  [/* ... */]`, only inside CHECK_FUNCS; C2 F2: or `return DMG_x;`,
# the input fire's one-line refusals and edge (damage_input.c: §6.2 steps 7-11, its reason the value returned)
# C3 X3 (V2F F-2 c): the check may be a loop's whole body — `for (...) if (COND) return 0;` (the alphabet's codes, §7.6) —
# whose loop header is kept and whose condition is the site
CHECK = re.compile(r"^(\s*)(?:for\s*\((?:[^()]|\([^()]*\))*\)\s*)?if\s*\((?P<cond>.+)\)\s*return\s+(?:0|DMG_[A-Z0-9_]+)\s*;\s*"
                   r"(?:/\*.*?\*/\s*)?$")
CHECK_FUNCS = {"damage_motion.c": ("damage_motion_name_record", "damage_motion_walk_as", "damage_motion_areas",
                                   "damage_motion_backdrops", "damage_motion_values", "damage_motion_captures",
                                   "damage_motion_shape", "damage_motion_scale_ok",
                                   # C3: the version-2 rules, the fast path's keep, the in-place ease
                                   "damage_motion_seg2_ok", "damage_motion_anchor_ok", "damage_fast_keep",
                                   "damage_motion_ease_rises", "damage_motion_reveal_keeps",
                                   # C4 F2: PULSE's field checks (F3; §8.6)
                                   "damage_pulse_values",
                                   # ANIM AF1: the line profile's checks (§12.3)
                                   "damage_motion_name_profile"),
               "damage_input.c": ("damage_input_decide", "damage_input_params"),
               # C3: the effects' walks and values (§7.4-§7.6)
               "damage_effects.c": ("damage_effects_values", "damage_effects_track_ok", "damage_glyphs_alphabet",
                                    "damage_glyphs_glyph", "damage_glyphs_alpha_in", "damage_glyphs_walk",
                                    "damage_glyphs_values",
                                    # C4 F2: ROWS' walk (F1, the roles' alphabet F2; §8.4, §8.5). damage_rows_q has no check
                                    "damage_rows_walk",
                                    # ANIM AF1: the levels' range, the waiting track (§12.4, §12.5, §12.8)
                                    "damage_effects_levels", "damage_effects_waits")}
# a call in a condition: a name followed by `(` (not `sizeof`); a cast's `)(` does not match
CALL = re.compile(r"\b(?!sizeof\b)[A-Za-z_]\w*\s*\(")


# ---- the hand-written mechanism mutants (C1) ------------------------------------------------------------
# An edit is (OLD, NEW): OLD replaced by NEW, OLD occurring exactly once in the source as the edits before it
# left it; or ("swap", A, B): the whole lines holding A and B (each in exactly one line) change places; or
# ("move", A, B): the line holding A is moved to just after the line holding B. `removes` is the guard the
# mutant takes away; `catch` the test (host/test_damage_ext.py, by its label's opening words) or vector that
# should see it. T = test_damage_ext.py.

def X(id, file, edits, removes, catch, arm=False):
    return {"id": id, "file": file, "edits": edits, "removes": removes, "catch": catch, "arm": arm}

def STALE_KEPT(call):
    """A close whose stale mark is put back: the instance still closes (and notifies), the mark does not move."""
    return "{ uint8_t s_ = ctx->dmg_panel_stale; " + call + " ctx->dmg_panel_stale = s_; }"

M, D, Z, E, TC, CC, SE, I = ("damage_motion.c", "damage_draw.c", "zlib_glue.c", "damage_ext.c", "texture_cache.c",
                             "cfw_context.c", "settings_ext.c", "damage_input.c")
EXTRA = [
    # -- the busy word (§5.11 row 3; COMMON's bound; C1-R1 C.11) --
    X("claim-exchange", M, [("return __atomic_compare_exchange_n(&ctx->eng_busy, &seen, (uint8_t)DMG_BUSY_ACTIVE, 0,\n"
                             "                                       __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);",
                             "(void)seen; return __atomic_exchange_n(&ctx->eng_busy, (uint8_t)DMG_BUSY_ACTIVE, "
                             "__ATOMIC_SEQ_CST) == DMG_BUSY_IDLE;")],
      "a claim is ONE compare-exchange IDLE -> ACTIVE (a plain exchange overwrites PENDING, losing a release point)",
      "T 'a claim while PENDING fails and leaves the word PENDING'; step 8 too since C1-R5 A-S2 (the source rule; the "
      "exclusive store's shape: no compare)",
      arm=True),
    X("decide-unmasked", M, [("    uint32_t saved = damage_mask_raise();\n    uint8_t word = ctx->eng_busy;",
                              "    uint32_t saved = damage_mask_raise();\n    damage_mask_restore(saved);\n"
                              "    uint8_t word = ctx->eng_busy;"),
                             ("    damage_mask_restore(saved);\n    return cache;", "    return cache;")],
      "a release point's decision (and the holder's settlement) inside ONE section masked to BASEPRI 0x30",
      "verify.py step 8 only: the host's mask is a no-op (CFW_HOST, one thread, no interrupts)", arm=True),
    X("pending-unsettled", M, [("uint8_t *cache = damage_engine_decide(ctx, DMG_ENG_SETTLE);",
                                "uint8_t *cache = 0; ctx->eng_busy = DMG_BUSY_IDLE;")],
      "PENDING settled by the holder at its let-down (instances end, the owed cache taken and freed)",
      "T 'the holder's let-down settles'; step 8 too (a plain store to the word outside the section; since C1-R5 A-S2 "
      "also the source rule)", arm=True),
    X("pending-no-owe", M, [("        if (op == DMG_ENG_CACHE) ctx->eng_cache_owed = 1;   /* held: the holder settles */",
                             "")],
      "a release point that finds the word held records that the cache goes",
      "T 'a release point that finds the word held marks it PENDING with the cache owed'"),
    X("idle-point-keeps-instances", M, [("        for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) ctx->eng_inst[i].state = DMG_INST_EMPTY;",
                                         "        if (op == DMG_ENG_SETTLE) for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) "
                                         "ctx->eng_inst[i].state = DMG_INST_EMPTY;")],
      "a release point on an IDLE word ends every instance",
      "T 'with the word IDLE a release point (a lapse noticed) ends every instance'"),
    X("settle-keeps-instances", M, [("        for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) ctx->eng_inst[i].state = DMG_INST_EMPTY;",
                                     "        if (op != DMG_ENG_SETTLE) for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) "
                                     "ctx->eng_inst[i].state = DMG_INST_EMPTY;")],
      "the holder's settlement ends every instance",
      "T 'the holder's let-down settles: every instance ends'"),
    X("keep-point-takes-cache", M, [("uint32_t goes = op == DMG_ENG_CACHE || (op == DMG_ENG_SETTLE && ctx->eng_cache_owed);",
                                     "uint32_t goes = op != DMG_ENG_SETTLE || ctx->eng_cache_owed;")],
      "a release point with CACHE_KEEP latched keeps the cache",
      "T 'with CACHE_KEEP latched the held release point owes no cache'; v1/v2 cache-keep vectors"),
    X("mode11-not-release-point", E, [("    damage_engine_release_point(ctx, 1);\n    damage_self_test_release(ctx);",
                                       "    damage_self_test_release(ctx);")],
      "mode 11 is a release point: every instance ends, the cache goes (A.7)",
      "T 'a self-test step's keyframe closes nothing; mode 11 ends every instance with no notify'"),
    X("settled-release-keeps-instances", E, [("        damage_engine_release_point(ctx, 0);\n        damage_live_slots_release(ctx);",
                                              "        damage_live_slots_release(ctx);")],
      "an FB_RELEASE after a lapse already settled ends the instances (with the cache kept)",
      "nothing named: a PLAY after the settled lapse needs a lease, and the new acquire is a release point too"),
    # -- the ui_task's side of mode 26 (§5.5, §5.8) --
    X("present-under-word", M, [("    else damage_motion_apply(ctx, shadow, &m, rl);\n    damage_engine_letdown(ctx);",
                                 "    else damage_motion_apply(ctx, shadow, &m, rl);"),
                                ("    if (present && show) present_shadow(state, PANEL_W, PANEL_H, rl);\n    return 0;\n}",
                                 "    if (present && show) present_shadow(state, PANEL_W, PANEL_H, rl);\n    damage_engine_letdown(ctx);\n"
                                 "    return 0;\n}")],   # C2 F2: follows C2's lines (the answers' branches, SETTLE's `show`)
      "the word let down before the message's present is queued",
      "T 'step 1 is drawn by the PLAY's own present'; v3-play (step 1 on the panel at the PLAY)"),
    # C3 X3 (V2F F-2): retargeted to C3's line (PLAY-AFTER also wakes the thread); the same mechanism
    X("ui-sends-before-present", M, [("    if (m.sub == DMG_MOTION_PLAY || m.sub == DMG_MOTION_RETARGET || m.sub == DMG_MOTION_PLAY_AFTER) DMG_OS_FLAGS_SET(",
                                      "    damage_motion_send_ui(ctx);\n"
                                      "    if (m.sub == DMG_MOTION_PLAY || m.sub == DMG_MOTION_RETARGET || m.sub == DMG_MOTION_PLAY_AFTER) DMG_OS_FLAGS_SET(")],
      "the ui_task's notify captures sent at the end of image_worker, after the present is queued (A.2, R1.20d)",
      "T 'the order of sends within one message is the host's'; v3-mech 19, v3-rulings 41"),
    X("worker-sends-nothing", Z, [("    if (ctx && (ctx->eng_ui_mask || ctx->eng_commit_mask)) damage_motion_send_ui(ctx);", "")],
      "the captured outcome-1/2 bodies sent at all",
      "every outcome-1/2 body in T and the N of v3 vectors"),
    X("busy-refusal-no-notify", Z, [("            if ((src[0] & 0x7fu) == 26u) {           /* a motion message refused",
                                     "            if (0) {           /* a motion message refused")],
      "a mode 26 dropped for a still-pending frame (14) sends its outcome-2 body",
      "unknown: needs a mode 26 that finds the previous frame pending (T's `hold`)"),
    X("step-refusal-no-notify", E, [("    if (!drawing && mode == 26u) damage_motion_refused(ctx, msg, msglen);", "")],
      "a mode 26 refused by a self-test step (8) sends its outcome-2 body",
      "T 'a PLAY in a self-test step is refused (8) by the step and sends its outcome-2 body'"),
    X("restart-from-start", M, [("            if (ot->last.set) c->track[t].from = ot->last;",
                                 "            if (0) c->track[t].from = ot->last;")],
      "a RETARGET restarts each track from the state this lens last drew (R1.2)",
      "T 'item 2: after a RETARGET a leading WAIT runs again'; v3-retarget 14"),
    # -- the notify (§5.8) --
    X("seq-close", M, [("n->seq = __atomic_add_fetch(&ctx->eng_seq, 1u, __ATOMIC_SEQ_CST);\n"
                        "    n->slot = (uint8_t)slot; n->tag = in->tag; n->outcome = 1u;",
                        "n->seq = __atomic_load_n(&ctx->eng_seq, __ATOMIC_SEQ_CST);\n"
                        "    n->slot = (uint8_t)slot; n->tag = in->tag; n->outcome = 1u;")],
      "an outcome-1 (closed) notify advances the sequence",
      "T 'CLOSE of a drawing instance ... sends outcome 1'; the N of v3-close"),
    X("seq-refused", M, [("n->seq = __atomic_add_fetch(&ctx->eng_seq, 1u, __ATOMIC_SEQ_CST);\n    n->outcome = 2u;",
                          "n->seq = __atomic_load_n(&ctx->eng_seq, __ATOMIC_SEQ_CST);\n    n->outcome = 2u;")],
      "an outcome-2 (refused) notify advances the sequence",
      "T 'a refusal's body: outcome 2 with the reason'; the N of v3-rulings"),
    X("seq-done", M, [("n->seq = __atomic_add_fetch(&ctx->eng_seq, 1u, __ATOMIC_SEQ_CST);\n"
                       "    n->slot = (uint8_t)slot; n->tag = in->tag; n->outcome = 0u;",
                       "n->seq = __atomic_load_n(&ctx->eng_seq, __ATOMIC_SEQ_CST);\n"
                       "    n->slot = (uint8_t)slot; n->tag = in->tag; n->outcome = 0u;")],
      "an outcome-0 (last step) notify advances the sequence",
      "T 'the last step: step T drawn whatever is passed over ... its notify'; the N of v3-play"),
    X("hook-sends", M, [("    ctx->eng_owed_mask = (uint8_t)(ctx->eng_owed_mask | (1u << slot));",
                         "    damage_motion_send(ctx->eng_hook_buf, sizeof ctx->eng_hook_buf, n);")],
      "a last step's notify is owed by the copy hook and sent by the refresh hook, never from the copy hook",
      "T 'a last step drawn with the panel off owes its notify'; T 'the order of sends within one message'"),
    X("refresh-hook-no-owed", E, [("        if (owed == 0u) return FW_PANEL_REFRESH(a, b, c, d, e, f);",
                                   "        return FW_PANEL_REFRESH(a, b, c, d, e, f);")],
      "the refresh hook sends the owed bodies on its pass-through path (an engine refresh)",
      "T 'the last step: ... its notify'"),
    # -- the plan (§5.2; ruling 7) --
    # C3 X3 (V2F F-2): C3 declares r once for a PLAY-AFTER's wait and step d + 1's; step d + 1's difference is made unsigned
    # in its own variable (the PLAY-AFTER's r is positive, so its unsigned compare with `best` is unchanged)
    X("plan-unsigned", M, [("    int32_t best = 0;", "    uint32_t best = 0;"),
                           ("        r = (int32_t)(s->t0 + d * P - now);                          /* step d + 1 */\n"
                            "        if (!have || r < best) { best = r; have = 1; }",
                            "        uint32_t ru = s->t0 + d * P - now;                          /* step d + 1 */\n"
                            "        if (!have || ru < best) { best = ru; have = 1; }"),
                           ("out->wait = best < 1 ? 1u : (uint32_t)best;", "out->wait = best < 1u ? 1u : best;")],
      "the plan's wait from the SIGNED difference (int32_t)(due - now)",
      "T 'the tick across 2^32'; expected equivalent: with k <= d the difference is in [1, d*P]"),
    X("plan-no-floor", M, [("out->wait = best < 1 ? 1u : (uint32_t)best;", "out->wait = (uint32_t)best;")],
      "the plan's one-tick floor max(1, ...)",
      "expected equivalent: with k <= d the difference is at least 1 (F2b: a guard only)"),
    X("plan-outstanding", M, [("    if (period != 0u) {\n        out->act = in->outstanding ? 0u : 1u;",
                               "    if (period != 0u && !in->outstanding) {\n        out->act = 1u;")],
      "one period while a refresh is outstanding (no action)",
      "T 'a refresh outstanding: no action, one period'; T 'a refresh queued and not yet through the copy hook'"),
    X("plan-stale-context", M, [("    if (peekCustomCfwContext() != ctx) return DMG_OS_WAIT_FOREVER;\n", "")],
      "a thread whose context the survival check refused waits for ever",
      "T 'a thread whose context the survival check refuses waits without limit'"),
    X("mark-after-put", M, [("    ctx->eng_outstanding = 1;\n    if (FW_DISPLAY_QUEUE(", "    if (FW_DISPLAY_QUEUE("),
                            ("    __atomic_add_fetch(&ctx->eng_frames, 1u, __ATOMIC_SEQ_CST);",
                             "    ctx->eng_outstanding = 1;\n    __atomic_add_fetch(&ctx->eng_frames, 1u, __ATOMIC_SEQ_CST);")],
      "the outstanding mark set BEFORE the put (the display task may clear it before the put returns)",
      "T 'a wake with step 2 due ...' (the next wake must act again)"),
    X("failed-put-keeps-mark", M, [("        ctx->eng_outstanding = 0;\n        FW_DISPLAY_SIGNAL();", "        FW_DISPLAY_SIGNAL();")],
      "a failed put clears the outstanding mark",
      "T 'a failed put is a fold, the mark cleared'"),
    X("failed-put-keeps-gate", M, [("        FW_DISPLAY_SIGNAL();\n", "")],
      "a failed put gives the gate back",
      "T 'a failed put is a fold, the mark cleared, the gate given back (takes = gives)'"),
    # -- the copy hook's draw (§5.3) --
    X("hook-unclaimed", M, [("    if (!damage_engine_claim(ctx)) {                      /* held:", "    if (0) {                      /* held:")],
      "the copy hook draws only holding the word (it claims, folds when it cannot)",
      "T 'a copy hook that finds the word held folds (33) ... draws nothing'"),
    X("hook-direct-lease", M, [("uint32_t lapsed = path == DMG_PATH_DIRECT && (deadline == 0u || (int32_t)(deadline - FW_MS_TICK) <= 0);",
                                "uint32_t lapsed = 0; (void)deadline;")],
      "the direct path draws only under a live lease (R1.20c)",
      "T 'the direct path draws only under a live lease'; v3-lease 11"),
    X("hook-lapse-partial", M, [("        if (lapsed) r = DMG_PRESENT_DREW;\n", "")],
      "a lapsed direct path's refresh goes whole",
      "T 'a hinted frame whose copy hook finds the lease lapsed ... goes whole' (FX2: host test only)"),
    X("hook-lost-claim-partial", M, [("        return path == DMG_PATH_DIRECT ? DMG_PRESENT_DREW : 0u;", "        return 0u;")],
      "a direct present whose hook lost the claim goes whole",
      "T 'a phone frame whose copy hook finds the word held goes whole too'"),
    # C3 X3 (V2F F-2): retargeted to C3's lines (the owning hint beside `drawing`, the slot states read after the claim)
    X("hook-mark-kept-on-loss", M, [("    ctx->eng_outstanding = 0;\n    uint32_t drawing = 0, owning = 0;", "    uint32_t drawing = 0, owning = 0;"),
                                    ("    uint32_t r = 0;\n    uint8_t st0[DMG_ENG_SLOTS];",
                                     "    uint32_t r = 0;\n    ctx->eng_outstanding = 0;\n    uint8_t st0[DMG_ENG_SLOTS];")],
      "the outstanding mark cleared on every run of the hook, claimed or not",
      "T 'a copy hook that finds the word held folds (33), clears the outstanding mark'"),
    X("hook-no-thread-check", M, [("    if (ctx->eng_thread == 0u) return 0;\n", "")],
      "with no PLAY accepted this boot the hook reads one word and writes nothing",
      "T 'with no PLAY accepted this boot (no thread) a present reads one word and writes nothing'"),
    X("stock-path-keeps-drawing", M, [("            if (ctx->eng_inst[i].state == DMG_INST_DRAWING) ctx->eng_inst[i].state = DMG_INST_DONE;", "")],
      "the stock path turns every drawing instance done",
      "T 'the fb == 0 copy (the in-frame stock copy): every drawing instance turns done'"),
    X("last-step-not-forced", M, [("            if (k > T) k = T;\n            if (k <= d) {", "            if (k <= d) {")],
      "k clamped to T in the hook: the last step always drawn, the instance turns done",
      "T 'the last step: step T drawn whatever is passed over'"),
    X("folds-not-counted", M, [("                if (passed) __atomic_add_fetch(&ctx->eng_folds, passed, __ATOMIC_SEQ_CST);", "")],
      "steps passed over count in field 33",
      "T 'a late wake draws step 6 and folds the 4 passed over (notify field 7, field 33)'"),
    X("last-no-stale-engine", M, [("        if (r & DMG_PRESENT_LAST) ctx->dmg_panel_stale = 1;\n", "")],
      "a present that draws an instance's last step sets the stale mark (A.12; the preserve path's own)",
      "unknown on the preserve path; the direct path latches it in the copy hook too (next entry)"),
    # C3 X3: the line now also keeps the mark after a copy that left owned rects out (V2F E-1); this entry takes only A.12's
    # part away, the next entry only E-1's
    X("last-no-stale-latch", Z, [("    ctx->dmg_panel_stale = ((eng & DMG_PRESENT_LAST) || nown) ? 1u : 0u;",
                                  "    ctx->dmg_panel_stale = nown ? 1u : 0u;")],
      "the copy hook keeps the stale mark standing after a present that drew a last step (A.12)",
      "T 'a present that draws a step goes whole: ... after a ...'; R4.3: no vector reaches it"),
    X("stale-held-copy", Z, [("    ctx->dmg_panel_stale = ((eng & DMG_PRESENT_LAST) || nown) ? 1u : 0u;",
                              "    ctx->dmg_panel_stale = (eng & DMG_PRESENT_LAST) ? 1u : 0u;")],
      "a present that left owned rects out of its copy leaves the stale mark set: the next present goes whole (C3 X3, V2F E-1)",
      "T 'a done owner ended while a phone frame over its rect is held ...' (x3_stale_rect_checks)"),
    X("drew-keeps-hint", Z, [("hide && !ctx->dmg_overlay_in_fb && !(eng & DMG_PRESENT_DREW)) ? 1u : 0u;",
                              "hide && !ctx->dmg_overlay_in_fb) ? 1u : 0u;")],
      "a present that drew a step goes whole (its hint ignored)",
      "T 'a present that draws a step goes whole: the hint is ignored'"),
    # -- the stale mark at each of the four kinds of close (R1.1, R2 B-N13) --
    X("stale-close", M, [("if (m->slot == DMG_MOTION_ALL || m->slot == i) damage_motion_close(ctx, i);",
                          "if (m->slot == DMG_MOTION_ALL || m->slot == i) " + STALE_KEPT("damage_motion_close(ctx, i);"))],
      "a CLOSE that ends an open instance sets the stale mark",
      "T 'a CLOSE alone of an instance drawing step 2 presents ... whole'; v3-rulings 12-15"),
    # C3 X3 (V2F F-2): retargeted to C3's close pass (one close set for the apply and the budget)
    X("stale-play-closes", M, [("            if (closes & (1u << i)) damage_motion_close(ctx, i);\n        damage_motion_capture(",
                                "            if (closes & (1u << i)) " + STALE_KEPT("damage_motion_close(ctx, i);") +
                                "\n        damage_motion_capture(")],
      "a PLAY's own closes set the stale mark",
      "expected equivalent: a PLAY's own present draws step 1 and goes whole; a PLAY-AFTER's that draws nothing (t0 ahead, "
      "or waiting) follows a present that carried its out half's owned rect, whose mark (E-1's LAST || nown) still stands "
      "(FX: fx_after_close_hint_checks fails only with both marks taken out)"),
    X("stale-keyframe", M, [("    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) damage_motion_close(ctx, i);\n    damage_engine_letdown(ctx);",
                             "    " + STALE_KEPT("for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) damage_motion_close(ctx, i);") +
                             "\n    damage_engine_letdown(ctx);")],
      "a live mode 6's closes set the stale mark",
      "T 'a live keyframe in a hinted batch closes the drawing instance and marks the panel stale'"),
    X("stale-meet", M, [("|| damage_ranges_meet(lo, hi, in->cap_lo, in->cap_hi))\n            damage_motion_close(ctx, i);",
                         "|| damage_ranges_meet(lo, hi, in->cap_lo, in->cap_hi))\n            " +
                         STALE_KEPT("damage_motion_close(ctx, i);"))],
      "a cache write that meets an open instance sets the stale mark",
      "T 'a cache write that meets a drawing instance's first range ... closes it and marks the panel stale'"),
    # -- the closes themselves --
    X("keyframe-closes-nothing", Z, [("        if (damage_motion_keyframe(src) != 0) return -1;",
                                      "        if (0 && damage_motion_keyframe(src) != 0) return -1;")],
      "a live mode 6 closes every instance (A.8)",
      "T 'a live keyframe closes every instance, one outcome-1 body per drawing one'"),
    X("step-keyframe-closes", M, [("    if (ctx == 0 || ctx->dmg_st_active) return 0;", "    if (ctx == 0) return 0;")],
      "a self-test step's mode 6 closes nothing (A.8)",
      "T 'a self-test step's keyframe closes nothing'"),
    X("meet-skip-12", TC, [("damage_motion_close_meeting_range(ctx, offset, offset + entry_len);", "(void)0;")],
      "a mode-12 write closes the open instances whose read ranges it meets",
      "T 'a mode-12 write (v1) inside its first range closes it'"),
    # C2 F0b (A3): FX5 renamed the list write's `gates` to `zwrite` and inverted it (mode 19: zwrite 0, mode 25: 1)
    X("meet-skip-19", D, [("damage_motion_close_meeting_range(ctx, off, off + len);",
                           "if (zwrite) damage_motion_close_meeting_range(ctx, off, off + len);")],
      "a mode-19 write closes the open instances whose read ranges it meets",
      "T 'a mode-19 write between two of its records closes it'"),
    X("meet-skip-25", D, [("damage_motion_close_meeting_range(ctx, off, off + len);",
                           "if (!zwrite) damage_motion_close_meeting_range(ctx, off, off + len);")],
      "a mode-25 write closes the open instances whose read ranges it meets",
      "v3-close step 18 (a mode 25 that meets an open instance; caught there since the entry builds again, C2 F0b)"),
    X("meet-first-only", M, [(" || damage_ranges_meet(lo, hi, in->cap_lo, in->cap_hi))\n            damage_motion_close(ctx, i);",
                              ")\n            damage_motion_close(ctx, i);")],
      "a cache write closes an instance whose CAPTURE range it meets",
      "T 'a write over its capture range closes it'"),
    # -- the PLAY's own checks that one line cannot reach --
    X("captures-meet-own", M, [("    return !damage_ranges_meet(in->cap_lo, in->cap_hi, in->first_lo, in->first_hi);", "    return 1;")],
      "a PLAY's capture range must not meet its own first range (5)",
      "T 'the capture range (5): ... meeting the PLAY's own first range'"),
    X("mode25-lease-recheck", D, [("    if (!cfw_fb_lease_active()) { damage_refuse(msg, DMG_REF_NO_LEASE); return -1; }   /* mode 25: again",
                                   "    if (!zwrite && !cfw_fb_lease_active()) { damage_refuse(msg, DMG_REF_NO_LEASE); return -1; }   /* mode 25: again")],
      "mode 25's lease re-check after its inflate (C1-R2 A-N1)",
      "T 'a lapse noticed during mode 25's inflate: the list write is refused (3)'"),
    # -- C1-R5 A-N8: mode 25 checks DRAW2 and ZWRITE again after its inflate, in §5.9's order after the lease --
    X("mode25-draw2-recheck", D, [("    if (!(flags & DMG_FLAG_DRAW2)) { damage_refuse(msg, DMG_REF_DRAW2); return -1; }",
                                   "    if (!zwrite && !(flags & DMG_FLAG_DRAW2)) { damage_refuse(msg, DMG_REF_DRAW2); return -1; }")],
      "mode 25's DRAW2 re-check after its inflate (C1-R5 A-N8; mode 19's own DRAW2 check kept)",
      "T 'a release and a fresh acquire during mode 25's inflate'"),
    X("mode25-zwrite-recheck", D, [("    if (zwrite && !(flags & DMG_FLAG_ZWRITE)) {", "    if (0 && zwrite && !(flags & DMG_FLAG_ZWRITE)) {")],
      "mode 25's ZWRITE re-check after its inflate (C1-R5 A-N8)",
      "T 'a release and a fresh acquire during mode 25's inflate' (its FLAGS_SET of DRAW2 alone)"),
    X("mode25-recheck-order", D, [("swap", "if (!(flags & DMG_FLAG_DRAW2)) { damage_refuse(msg, DMG_REF_DRAW2)",
                                   "if (zwrite && !(flags & DMG_FLAG_ZWRITE))")],
      "§5.9's order after the lease: DRAW2 (9) before ZWRITE (15) (C1-R5 A-N8)",
      "T 'a release and a fresh acquire during mode 25's inflate' (both flags clear: 9, not 15)"),
    X("mode25-recheck-arg", D, [("    int r = damage_cache_write_list(ctx, src, list, got, 1);",
                                 "    int r = damage_cache_write_list(ctx, src, list, got, 0);")],
      "mode 25 asks the list write for its ZWRITE re-check (C1-R5 A-N8)",
      "T 'a release and a fresh acquire during mode 25's inflate' (its FLAGS_SET of DRAW2 alone)"),
    X("mode19-recheck-arg", D, [("    return damage_cache_write_list(ctx, src, src + 1, srclen - 1u, 0);",
                                 "    return damage_cache_write_list(ctx, src, src + 1, srclen - 1u, 1);")],
      "mode 19 is not refused for ZWRITE, which only mode 25 needs (C1-R5 A-N8)",
      "any mode 19 accepted with DRAW2 armed and ZWRITE not (T, the vectors)"),
    # -- the context-survival check (§5.9; A.18) --
    X("record-not-at-create", CC, [("ctx->dmg_alive_tick = FW_MS_TICK;   /* this boot's record from the start",
                                    "(void)0;   /* this boot's record from the start")],
      "the survival record written at create",
      "T 'a context made at an uptime past 2^31 ticks is live from its creation'"),
    X("record-not-at-get", CC, [("    ctx->dmg_alive_tick = FW_MS_TICK;\n    return ctx;\n}", "    return ctx;\n}")],
      "the survival record written by get",
      "T 'a record behind the tick, or at it, is a live context: kept, and get writes this boot's record'"),
    X("survival-check-gone", CC, [("    return (int32_t)(rec - now) <= 0;", "    (void)rec; (void)now; return 1;")],
      "a context whose record is ahead of the tick is refused",
      "T 'a context whose record is ahead of the tick (a boot since restarted) is refused by peek and its twin'"),
    X("twin-unchecked", SE, [("    return cfw_context_live(ctx) ? ctx : 0;",
                              "    if (((uintptr_t)ctx & 3u) != 0 || (uintptr_t)ctx - 0x20000000u >= 0x00800000u) return 0;\n"
                              "    return ctx->magic == CFW_CTX_MAGIC ? ctx : 0;")],
      "peek's twin applies the survival check too",
      "T 'a context whose record is ahead of the tick ... is refused by peek and its twin'"),
    X("peek-writes", CC, [("    return cfw_context_live(ctx) ? ctx : 0;",
                           "    if (!cfw_context_live(ctx)) return 0;\n    ctx->dmg_alive_tick = FW_MS_TICK;\n    return ctx;")],
      "peek never writes (A.18): the record is get's alone",
      "unknown: needs a peek between two gets more than 2^31 ticks apart"),
    # -- §5.5's order, each refusal swapped with its neighbour --
    X("order-shadow-length", M, [("swap", "if (shadow == 0) { damage_refuse(src, DMG_REF_NO_SHADOW)",
                                  "if (srclen != damage_motion_need(src, srclen))")],
      "no shadow (4) before the length (1) (A.6)", "T 'no shadow (4) first, before the length'"),
    X("order-length-step", M, [("swap", "if (srclen != damage_motion_need(src, srclen))",
                                "if (ctx->dmg_st_active) { damage_refuse(src, DMG_REF_MODE)")],
      "the length (1) before a self-test step (8)", "expected unobservable: the step's own list refuses 26 first"),
    X("order-step-lease", M, [("swap", "if (ctx->dmg_st_active) { damage_refuse(src, DMG_REF_MODE)",
                               "if (!cfw_fb_lease_active()) { damage_refuse(src, DMG_REF_NO_LEASE)")],
      "a self-test step (8) before the lease (3)", "expected unobservable: the step's own list refuses 26 first"),
    X("order-lease-claim", M, [("    if (!cfw_fb_lease_active()) { damage_refuse(src, DMG_REF_NO_LEASE); return -1; }\n    return 0;\n}",
                                "    return 0;\n}"),
                               ("    if (!damage_engine_claim(ctx)) { damage_refuse(src, DMG_REF_BUSY); return -1; }\n    return 0;\n}",
                                "    if (!damage_engine_claim(ctx)) { damage_refuse(src, DMG_REF_BUSY); return -1; }\n"
                                "    if (!cfw_fb_lease_active()) { damage_engine_letdown(ctx); damage_refuse(src, DMG_REF_NO_LEASE); return -1; }\n"
                                "    return 0;\n}")],
      "the lease (3) before the claim (14)", "unknown: needs no lease AND the word held (T's `eng claim`)"),
    X("order-claim-draw2", M, [("    if (damage_motion_claim(ctx, src) != 0) {",
                                "    if (!(ctx->dmg_flags & DMG_FLAG_DRAW2)) { damage_refuse(src, DMG_REF_DRAW2); "
                                "damage_motion_refused(ctx, src, srclen); return -1; }\n"
                                "    if (damage_motion_claim(ctx, src) != 0) {"),
                               ("    if (!(flags & DMG_FLAG_DRAW2)) { damage_refuse(src, DMG_REF_DRAW2); return -1; }\n", "")],
      "the claim (14) before DRAW2 (9)", "unknown: needs DRAW2 off AND the word held (T's `eng claim`)"),
    X("order-draw2-engine", M, [("swap", "if (!(flags & DMG_FLAG_DRAW2))", "if (!(flags & DMG_FLAG_ENGINE))")],
      "DRAW2 (9) before ENGINE (15)", "T 'DRAW2 (9) with ENGINE armed alone' / 'ENGINE (15) with DRAW2 armed alone'"),
    # C3 X3 (V2F F-2): the order entries below follow C3's check (damage_motion_check): the sub test reads `after`, the
    # period test covers PLAY-AFTER, the walk is damage_motion_walk_as, the backdrops take ctx, the capture range is computed
    # before the budget and refused after it. Each still reorders the same two refusals.
    X("order-engine-sub", M, [("move", "if (!(flags & DMG_FLAG_ENGINE))", "if (m->sub > DMG_MOTION_SETTLE && !after)")],
      "ENGINE (15) before the sub (12)", "unknown: needs an unknown sub with ENGINE off"),
    X("order-sub-closeslot", M, [("swap", "if (m->sub > DMG_MOTION_SETTLE && !after)", "if (m->sub == DMG_MOTION_CLOSE && m->slot >= DMG_ENG_SLOTS")],
      "the sub (12) before a CLOSE's slot (12)", "expected equivalent: disjoint conditions, one reason"),
    X("order-closeslot-slot", M, [("move", "if (m->slot >= DMG_ENG_SLOTS) {", "if (m->sub > DMG_MOTION_SETTLE && !after)")],
      "a CLOSE's slot (0..3 or 0xFF) before the PLAY/RETARGET slot (0..3): CLOSE 0xFF is accepted",
      "any CLOSE 0xFF (T 'a live keyframe ...'? v3-close)"),
    X("order-slot-period", M, [("swap", "if (m->slot >= DMG_ENG_SLOTS) {", "if ((m->sub == DMG_MOTION_PLAY || after) && (src[3] < DMG_PERIOD_MIN")],
      "the slot (12) before the period (12)", "expected equivalent: one reason, one body"),
    X("order-period-empty", M, [("swap", "if ((m->sub == DMG_MOTION_PLAY || after) && (src[3] < DMG_PERIOD_MIN",
                                 "== DMG_INST_EMPTY) { damage_refuse(src, DMG_REF_NO_INSTANCE)")],
      "the period (12) before an empty slot (16)", "expected equivalent: disjoint subs"),
    X("order-empty-shape", M, [("swap", "== DMG_INST_EMPTY) { damage_refuse(src, DMG_REF_NO_INSTANCE)",
                                "!damage_motion_shape(ctx, &ctx->eng_inst[m->slot])")],
      "an empty slot (16) before RETARGET's shape (12)", "T 'a RETARGET of a program with two moving segments ...; after a CLOSE (16)'"),
    X("order-shape-walk", M, [("move", "!damage_motion_shape(ctx, &ctx->eng_inst[m->slot])", "if (!damage_motion_walk_as(ctx, &m->cand, use))")],
      "RETARGET's shape (12) before the walk (5) (R1.9)", "T 'a two-move program whose new P (src 999) would also fail the walk (5)'"),
    X("order-walk-areas", M, [("swap", "if (!damage_motion_walk_as(ctx, &m->cand, use))", "if (!damage_motion_areas(&m->cand))")],
      "the walk (5) before the areas (2)", "T 'the record walk (5) before the areas (2)'"),
    X("order-areas-backdrops", M, [("swap", "if (!damage_motion_areas(&m->cand))", "if (!damage_motion_backdrops(ctx, &m->cand))")],
      "the areas (2) before the `none` backdrops (2)", "expected equivalent: one reason, one body"),
    X("order-backdrops-values", M, [("swap", "if (!damage_motion_backdrops(ctx, &m->cand))", "if (!damage_motion_values(ctx, &m->cand))")],
      "the `none` backdrops (2) before the values (12)", "T 'a `none` backdrop (2) before the values'"),
    # the capture range's computation and its refusal both moved before the values (it is computed after them, and the
    # budget's close set, which follows, reads it)
    X("order-values-captures", M, [("move", "uint32_t cap_ok = !opens || damage_motion_captures(ctx, &m->cand);",
                                    "if (!damage_motion_backdrops(ctx, &m->cand))"),
                                   ("move", "if (!cap_ok) { damage_refuse(src, DMG_REF_RECORD)",
                                    "uint32_t cap_ok = !opens || damage_motion_captures(ctx, &m->cand);")],
      "the values (12) before the capture range (5)", "T 'the values after substitution (12) before the capture range (5)'"),
    X("order-captures-meet", M, [("swap", "if (!cap_ok) { damage_refuse(src, DMG_REF_RECORD)",
                                  "damage_ranges_meet(m->cand.first_lo, m->cand.first_hi, m->cand.cap_lo, m->cand.cap_hi)")],
      "a PLAY's captures (5) before a RETARGET's range meet (5)", "expected equivalent: disjoint subs"),
    X("order-meet-start", M, [("swap", "damage_ranges_meet(m->cand.first_lo, m->cand.first_hi, m->cand.cap_lo, m->cand.cap_hi)",
                               "if (!damage_engine_start(ctx))")],
      "a RETARGET's range meet (5) before the thread at first use (11)",
      "expected equivalent: a RETARGET follows an accepted PLAY, whose start made both handles"),
    X("order-captures-start", M, [("move", "if (!cap_ok) { damage_refuse(src, DMG_REF_RECORD)", "if (!damage_engine_start(ctx))")],
      "a PLAY's capture range (5) before the thread at first use (11)",
      "T 'the capture range (5): past the cache (with the thread's flags failing too)'"),
    # -- C2 (Damage FIRMWARE.md §6; the build spec's section 5; C2 F2): the hook and the fire --
    X("seq-after-lease", I, [("    a.seq = __atomic_add_fetch(&ctx->bind_seq, (uint16_t)1u, __ATOMIC_SEQ_CST);   /* step 4: S, whatever follows */\n", ""),
                             ("    } else {\n        damage_bind_entry en = ctx->bind_entry[e];",
                              "    } else {\n        a.seq = __atomic_add_fetch(&ctx->bind_seq, (uint16_t)1u, __ATOMIC_SEQ_CST);\n"
                              "        damage_bind_entry en = ctx->bind_entry[e];")],
      "S taken at the entry match, before the lease and the claim (§6.2 step 4; C2-focus 1(b) 2)",
      "T 'the lease lapsed at the fire: refused 3 ... carrying S'"),
    X("fire-letdown-after-send", I, [("        DMG_HOST_DOOR();\n        damage_engine_letdown(ctx);                                             /* step 13 */",
                                      "        DMG_HOST_DOOR();"),
                                     ("    damage_applied_send(ctx, &a);                                               /* then the report */",
                                      "    damage_applied_send(ctx, &a);                                               /* then the report */\n"
                                      "    if (a.full) damage_engine_letdown(ctx);")],
      "the fire's let-down before its sends and the stock call (§6.2 step 13)", "T '... the word down at its send' (the send stub's door)"),
    X("115-before-114", I, [("swap", "/* step 15: the captured 114 bodies, */", "/* then the report */")],
      "the captured 114 bodies sent before the 115 (§6.2 step 15)", "T 'a fire closing a phone instance sends its 114 before the fire's 115'"),
    X("field38-not-counted", I, [("        ctx->bind_send_fails++;", "        (void)0;")],
      "a report whose send returns non-zero counted in field 38 (§6.8)", "T 'field 38 ...' (the shim's send-fail switch)"),
    X("hook-consumes-bound", I, [("    if (ctx != 0) damage_input_fire(ctx, record);\n    return DMG_INPUT_DISPATCH(record, len);",
                                  "    if (ctx != 0) { damage_input_fire(ctx, record); if (ctx->bind_live) return 0x2A; }\n"
                                  "    return DMG_INPUT_DISPATCH(record, len);")],   # follows the last fix round's hook (R.1)
      "every exit of the hook tail-calls the stock dispatcher (§6.2: it never consumes); here a bound table's gesture is "
      "kept from it, with the host stub's own answer returned", "K in every v4 vector; T's stock-call counts; verify.py's exit "
      "check in the ARM build", arm=True),
    X("hook-get", I, [("    customCfwContext *ctx = peekCustomCfwContext();                             /* step 1: peek, never get */",
                       "    customCfwContext *ctx = getCustomCfwContext();                              /* step 1: peek, never get */")],
      "the hook finds the context with peek, never get (§6.2)", "T 'with no context the hook makes none'"),
    X("page-test-removed", I, [("    if (page == 0 || *page != DMG_APP_EVENHUB) return;", "    (void)page;")],
      "the EvenHub page in front (§6.2 step 3)", "v4-bind (a stock page: no 115); T '... a stock page in front'"),
    X("tap-17-removed", I, [("    if (en->step == 0 && damage_input_local_in(ctx, en->slot, c)) return DMG_REF_TAP_LOCAL;\n", "")],
      "a tap fire whose close set holds a local instance refused 17 (§6.2 step 11)", "v4-tap; T '... refused 17'"),
    X("done-local-not-counted", I, [("        if (o->state == DMG_INST_EMPTY || !o->local) continue;",
                                     "        if (o->state != DMG_INST_DRAWING || !o->local) continue;")],
      "a done local counts for 17 as a drawing one (§6.2 step 11, D1)", "T '... still refused 17' (the stock path's done local)"),
    X("same-slot-close-sends", I, [("        if (i == slot && o->local) { o->state = DMG_INST_EMPTY; ctx->dmg_panel_stale = 1; }\n        else if",
                                    "        if")],
      "a fire's close of its own slot's local sends no 114 (§6.2 step 11)", "v4-local; T '... closes the first local instance silently'"),
    X("report-only-walks", I, [("    if (en->prog4 == DMG_BIND_NONE) return 0;\n", "")],
      "the report-only entry computes nothing and opens nothing (§6.2)", "v4-tap; T 'report-only entry: outcome 0 ...'"),
    # -- HOLD and the engine's local flag (§6.4) --
    X("hold-owes-114", M, [("                if (k == T && !in->local) {", "                if (k == T) {")],
      "at step T a local instance owes no 114 and stays drawing (HOLD)", "T '... holds: drawing at d = T'; v4-local"),
    X("hold-turns-done", M, [("                if (k == T && !in->local) {",
                              "                if (k == T && in->local) in->state = DMG_INST_DONE;\n                if (k == T && !in->local) {")],
      "HOLD keeps a local instance drawing at d = T (not done)", "T 'HOLD ... field 30's drawing bit'; v4-settle (SETTLE stops held ones)"),
    X("stock-path-clears-local", M, [("            if (ctx->eng_inst[i].state == DMG_INST_DRAWING) ctx->eng_inst[i].state = DMG_INST_DONE;",
                                      "            if (ctx->eng_inst[i].state == DMG_INST_DRAWING) { ctx->eng_inst[i].state = DMG_INST_DONE; "
                                      "ctx->eng_inst[i].local = 0; }")],
      "the stock path turns a local done and leaves its flag (§5.3, §6.2 step 11)", "T '... a tap fire is still refused 17 by it'"),
    # -- COMMIT, DISCARD, SETTLE (§6.5) --
    X("commit-cursor-always", M, [("    if (L->has_newest && L->newest == (uint16_t)m->seq) L->cursor = (uint16_t)m->cursor;",
                                   "    L->cursor = (uint16_t)m->cursor;")],
      "COMMIT's cursor written only when S is the list's newest fire", "v4-commit; T '... older than the newest fire keeps the cursor'"),
    X("commit-newer-ge", M, [("in->local && (int16_t)(uint16_t)(in->tag - m->seq) > 0)", "in->local && (int16_t)(uint16_t)(in->tag - m->seq) >= 0)")],
      "COMMIT leaves a local tagged NEWER drawing (> 0)", "expected equivalent: a local tagged S is adopted by the branch before"),
    X("discard-gt", M, [("(int16_t)(uint16_t)(o->tag - seq) >= 0;", "(int16_t)(uint16_t)(o->tag - seq) > 0;")],
      "DISCARD and SETTLE stop locals tagged AT or after S", "v4-discard; T 'DISCARD ...'"),
    X("settle-age-signed", M, [("        if ((uint32_t)(now - (o->t0 + (uint32_t)(o->T - 1u) * o->period)) < m->age) continue;",
                                "        if ((int32_t)(now - (o->t0 + (uint32_t)(o->T - 1u) * o->period)) < (int32_t)m->age - 65536) continue;")],
      "SETTLE's held age an unsigned 32-bit difference against `age`", "v4-settle; T 'SETTLE ...'"),
    X("settle-cursor-while-drawing", M, [("    if (m->list != DMG_MOTION_NO_LIST && !drawing) ctx->bind_list",
                                          "    if (m->list != DMG_MOTION_NO_LIST) ctx->bind_list")],
      "SETTLE keeps the cursor while a local tagged at or after S still draws", "v4-settle; T '... cursor is kept while ...'"),
    X("discard-keeps-lost", M, [("    if (m->list != DMG_MOTION_NO_LIST) ctx->bind_list[m->list].cursor = (uint16_t)m->cursor;",
                                 "    if (m->list != DMG_MOTION_NO_LIST && ctx->bind_list[m->list].cursor != DMG_BIND_LOST) "
                                 "ctx->bind_list[m->list].cursor = (uint16_t)m->cursor;")],
      "DISCARD sets the named list's cursor, clearing lost (§6.3, §6.5)", "v4-list (DISCARD restores a lost cursor)"),
    X("answer-list-as-stored", M, [("(ctx->bind_live ? ctx->bind_list[m->list].count : 0u)", "ctx->bind_list[m->list].count")],
      "while the table is not live a COMMIT, DISCARD or SETTLE naming a list reads count 0 (C2-decisions I.1)",
      "T 'after a release point a COMMIT, DISCARD or SETTLE naming list 0 ... reads count 0'"),
    # -- mode 27 and the table (§6.3) --
    X("list-refused-not-lost", I, [("        if (count < 1u || count > DMG_BIND_COUNT_MAX) { damage_refuse(src, DMG_REF_VALUE); return -1; }",
                                    "        if (count < 1u || count > DMG_BIND_COUNT_MAX) { damage_refuse(src, DMG_REF_VALUE); return -1; }\n"
                                    "        if (ctx->bind_live && ctx->bind_list[src[2]].cursor != DMG_BIND_LOST && ((int32_t)ctx->bind_list[src[2]].cursor + "
                                    "(int16_t)rd16(src + 7) < 0 || (int32_t)ctx->bind_list[src[2]].cursor + (int16_t)rd16(src + 7) >= (int32_t)count)) "
                                    "{ damage_refuse(src, DMG_REF_VALUE); return -1; }")],
      "LIST always applied, an out-of-range cursor lost (0xFFFF), not refused", "v4-list; T 'LIST: ...'"),
    # C3 X3 (V2F F-2): retargeted to C3's line (the RING flag cleared with the list)
    X("empty-entries-only", I, [("        L->items = DMG_BIND_NONE; L->count = 0; L->cursor = 0; L->pitch = 0; L->mark = 0; L->ring = 0;\n"
                                 "        L->newest = 0; L->has_newest = 0;",
                                 "        (void)L;")],
      "the first mode 27 after a release point empties every list too", "v4-list; T '... empties every entry and list first'"),
    X("slot-taken-as-stored", I, [("uint32_t list, uint32_t slot) {\n    if (!ctx->bind_live) return 0;\n", "uint32_t list, uint32_t slot) {\n")],
      "while the table is not live mode 27's one-slot-per-list check reads no entry (C2-decisions I.1)",
      "T 'a re-staging after a release point that binds list 0 to another slot ... is taken'"),
    X("mode27-no-claim", I, [("    if (!damage_engine_claim(ctx)) { damage_refuse(src, DMG_REF_BUSY); return -1; }\n    int r = damage_bind_check(ctx, src);",
                              "    int r = damage_bind_check(ctx, src);")],
      "mode 27 claims the engine word (14) and writes under it", "v4-fail (mode 27 refused 14); T 'mode 27's order'"),
    X("idle-keeps-bind-live", M, [("        ctx->bind_live = 0;                              /* C2",
                                   "        if (op == DMG_ENG_SETTLE) ctx->bind_live = 0;    /* C2")],
      "a release point on an IDLE word makes the table not live (§6.3 the empty table)",
      "T 'a release point makes the table not live ...'"),
    X("settle-keeps-seq", M, [("        ctx->bind_seq = 0;                               /* and S",
                               "        if (op != DMG_ENG_SETTLE) ctx->bind_seq = 0;     /* and S")],
      "the holder's settlement sets S to 0 (§6.8)", "T 'a release point landing while a fire holds the word ... S 0'"),
    # -- mode 28 and the scaled DRAW (§6.6; C2 F2) --
    X("vscale-row-2r", D, [("    return ((2u * r + 1u) * h) / (2u * H);", "    return ((2u * r) * h) / (2u * H);")],
      "the row map (2r + 1)·h / (2H)", "T 'H 3 of a 6x5 record ...' (mode 28's pixels); v4-vscale"),
    X("vscale-h-after-record", D, [("move", "if (scaled && (H < 1u || H > DMG_IMAGE2_MAX_H))", "if (!damage_image2_at(ctx, off, &img)) { damage_refuse(src, DMG_REF_RECORD)")],
      "mode 28's H (12) before the record (5)", "T '... H 0 and a record past the cache (12)'; v4-vscale"),
    X("anchor-centre-no-shift", M, [("    if (anchor == DMG_ANCHOR_CENTRE) return (h - H) >> 1;", "    if (anchor == DMG_ANCHOR_CENTRE) return (h - H);")],
      "the centre anchor y + ((h - H) >> 1)", "T 'h0 2, h1 3, anchor 1 ...'; v4-vscale-draw"),
    X("restart-h-from-h0", M, [("            int32_t h0 = from && f->h != 0u ? (int32_t)f->h : (int32_t)g->h0;",
                                "            int32_t h0 = (int32_t)g->h0;")],
      "a RETARGET's scaled DRAW moves from the rows this lens last drew", "T 'from 2 rows drawn to h1 10 ...'"),
    X("restart-h-not-recorded", M, [("tr->last.h = (uint16_t)rows; ", "")],
      "the rows a DRAW was drawn tall kept as its restart state", "T 'from 2 rows drawn to h1 10 ...'"),
    X("restart-h-low-clamp", M, [("            if (e->H < 1) e->H = 1;\n", "")],
      "H clamped to 1 on RETARGET's restart path", "T 'from 2 rows drawn to h1 10 ... clamped to 1 row'"),
    X("restart-h-high-clamp", M, [("            if (e->H > (int32_t)DMG_IMAGE2_MAX_H) e->H = (int32_t)DMG_IMAGE2_MAX_H;\n", "")],
      "H clamped to 2048 on RETARGET's restart path", "v4-vscale-draw (a RETARGET to h0 = h1 = 2040, step 34)"),
    # -- the fix round after the first review pass (F7): fields 16 and 37 omitted while the cycle counter does not run --
    X("field16-untimed", I, [("    if (a->full && a->timed) k += damage_put_varint_field(b + k, 16, a->us);",
                              "    if (a->full) k += damage_put_varint_field(b + k, 16, a->us);")],
      "a fire's field 16 omitted when the cycle counter did not run", "T 'C2 F2 last fix round: the counter stopped inside ...'"),
    X("field37-untimed", M, [("if (in->local && d == 0u && in->entry_timed && damage_dwt_running()) {", "if (in->local && d == 0u) {")],
      "field 37 omitted when the counter did not run at the fire or at its step 1", "T 'C2 F2 last fix round: the counter stopped ...'"),
    # -- the last fix round after the second review pass (C2-decisions R.1): the counter turned on at a matched entry --
    X("fire-no-enable", I, [("    cfw_dwt_enable();\n    uint32_t c0 = DMG_DWT_CYCCNT", "    uint32_t c0 = DMG_DWT_CYCCNT")],
      "a matched entry turns the cycle counter on before its stamp", "T 'C2 F2 last fix round: the counter stopped before a matched fire ...'"),
    X("fire-end-test-16", I, [("        a.timed = (uint8_t)(timed && damage_dwt_running());", "        a.timed = (uint8_t)timed;")],
      "a counter found stopped at the fire's let-down leaves field 16 out", "T 'C2 F2 last fix round: the counter stopped inside the fire's interval ...'"),
    X("overlay-get", "debug.c", [("    if (ctx == 0) return;\n\n    char line[96];", "    ctx = getCustomCfwContext();\n    if (ctx == 0) return;\n\n    char line[96];")],
      "the overlay takes the caller's context, never a get (C2 F2)", "verify.py step 8's A6-1 check in the ARM build (the engine's "
      "preserve path hands its r3 to a get's allocation again)", arm=True),
    # -- C3 X3 (the fix round after V2F; Damage FIRMWARE.md §7.3, §7.6). E-1's row is `stale-held-copy` above. --
    X("destroy-withdraws-untaken-only", M, [("    if (ctx->direct_pending) {                                                    /* withdrawn",
                                             "    if (!taken && ctx->direct_pending) {                                                    /* withdrawn")],
      "the destroy withdraws any pending job, whichever way its gate take went (V2F E-2)",
      "T 'the gate taken with a job still pending ...' (x3_destroy_checks; the shim's `gate pending 1`)"),
    X("glyph-rows-past-clip", "damage_effects.c", [("                if (--rows == 0u || ++py >= c->b) return;\n",
                                                    "                if (--rows == 0u) return;\n                ++py;\n")],
      "a glyph's draw ends at the first row at or below the clip's bottom: RAIN's loop stops at the cell (V2F F-1)",
      "C4 F1 re-pointed it to the tighter walk's stop (the same intent). In C4's walk the stop is also the clip's bottom "
      "(no per-piece row test), so without it the rows past the bottom are written: the walk's differential "
      "(`glyphrand`, c4_walk_checks), its count pin (`glyphpieces`) and the vectors catch it. On C3's walk it was NOT "
      "CAUGHT by the gates (the same pixels; C3-X3F-built.md: 8,094,720 iterations a step without it, 63,488 with it)"),
    # -- C4 F2 (Damage FIRMWARE.md §8.4, §8.5): Scramble's roles and `box` on text rows; what no one-line site expresses --
    X("rows-role-key-row", "damage_effects.c", [("damage_rows_phase(ctx, in, e, (i << 16) | j);", "damage_rows_phase(ctx, in, e, j);")],
      "κ's row part: a glyph's key is (i << 16) | j, so one record at two bands scrambles on two schedules (C4 F2X re-pointed it "
      "from q to i, the same intent)", "T 'a RING table naming one record', 'one schedule a place'"),
    # -- C4 F2X (FIRMWARE.md §8.5 as C0R wrote it): one schedule a place, split at h = s + ⌈N/2⌉ --
    X("rows-role-key-table", "damage_effects.c", [("damage_rows_phase(ctx, in, e, (i << 16) | j);",
                                                   "damage_rows_phase(ctx, in, e, ((uint32_t)q << 16) | j);")],
      "the key's row part is the band's index in the segment, never the table row q: a leaving and an arriving row over one "
      "place run one schedule", "T 'one schedule a place', 'a RING table naming one record'"),
    X("rows-role-split", "damage_effects.c", [("h = s + ((N + 1u) >> 1);", "h = s + (N >> 1);")],
      "the split time is h = s + ⌈N/2⌉ (role 1 takes the odd noise step)", "T 'one schedule a place'"),
    X("rows-role1-noise", "damage_effects.c", [("if (out ? t >= h : t < h) return 0x200u;", "if (out ? t >= s + N : t < h) return 0x200u;")],
      "role 1's noise ends at h (the leaving glyph draws nothing from h)", "T 'one schedule a place'"),
    X("rows-role2-noise", "damage_effects.c", [("if (out ? t >= h : t < h) return 0x200u;", "if (out ? t >= h : t < s) return 0x200u;")],
      "role 2's noise starts at h, not at s (exactly one glyph a place)", "T 'one schedule a place'"),
    X("rows-role-key-ordinal", "damage_effects.c", [("            for (uint32_t u = 0; u < k; u++, j++) {",
                                                     "            for (uint32_t u = 0; u < k; u++) {"),
                                                    ("                ix += adv;\n",
                                                     "                ix += adv; j += it[10u + 2u * u] != 0u && it[10u + 2u * u] != 32u;\n")],
      "j counts every code of the record's RUNs, codes 0 and 32 included", "T 'the roles on a plain table'"),
    X("rows-role-phase", "damage_effects.c", [("    if (out ? t < s : t >= s + N) return 0u;", "    if (out ? t <= s : t >= s + N) return 0u;")],
      "the first phase ends at s (t < s; C4 F2X re-pointed it to the role's split line, the same intent)",
      "T 'the roles on a plain table'"),
    X("rows-role1-items", "damage_effects.c",
      [("            if (it[0] != 1u && role == 1u) { p += it[0] == 2u ? 8u : 10u; continue; }   /* role 1: no PIECE, no FILL */\n", "")],
      "role 1 draws no PIECE and no FILL", "T 'the roles on a plain table'"),
    X("rows-role-tag", "damage_effects.c", [("N = g->h1 & 0xFFu, seed = (uint32_t)g->h0 ^ ((g->opt & 0x80u) ? in->tag : 0u);",
                                             "N = g->h1 & 0xFFu, seed = (uint32_t)g->h0;")],
      "opt bit 7 mixes the tag into ROWS' seed", "T 'the roles on a plain table'"),
    X("rows-box-order", "damage_effects.c",
      [("                    if ((g->opt & 0x08u) && ph < 0x200u && adv > 0) damage_rows_box(buf, &c, ix, adv, band, rc[3]);   /* `box` */\n",
        "                    bx = (g->opt & 0x08u) && ph < 0x200u && adv > 0;\n"),
       ("                int32_t adv = (int8_t)it[11u + 2u * u];\n", "                int32_t adv = (int8_t)it[11u + 2u * u];\n                uint32_t bx = 0;\n"),
       ("                ix += adv;\n", "                if (bx) damage_rows_box(buf, &c, ix, adv, band, rc[3]);\n                ix += adv;\n")],
      "a glyph's box is filled just before the glyph (or its noise), not after it", "T '`box`: role 1 with opt bit 3'"),
    X("rows-box-level", "damage_effects.c", [("top + (int32_t)h, 0);", "top + (int32_t)h, 5);")],
      "the box is level 0 at every lvl(t)", "T '`box`: role 1 with opt bit 3'"),
    X("rows-box-phase", "damage_effects.c", [("ph < 0x200u && adv > 0) damage_rows_box", "adv > 0) damage_rows_box")],
      "a leaving glyph has no box from h on (t >= h: its place's arriving half; C4 F2X)",
      "T '`box`: role 1 with opt bit 3', '`box` with the place's phases'"),
    X("rows-alpha-range", "damage_effects.c", [("if (a4 == 0xFFFFu || !damage_glyphs_alphabet(ctx, a4, lo, hi)) return 0;",
                                                "uint32_t xl = *lo, xh = *hi; if (a4 == 0xFFFFu || !damage_glyphs_alphabet(ctx, a4, &xl, &xh)) return 0;")],
      "the alphabet's n + 1 bytes are in the read range (a write over them closes the instance)",
      "T 'the read range with role 1 or 2'"),
    X("rows-alpha-band", "damage_effects.c",
      [("                        if (al[j] != 32u && damage_glyphs_rec(ctx, fm, al[j])[1] > ih) ih = damage_glyphs_rec(ctx, fm, al[j])[1];\n",
        "                        (void)0;\n")],
      "an alphabet glyph's height is under the band rule in each RUN's font", "T 'the alphabet (roles 1 and 2'"),
    X("rows-alpha-term", "damage_effects.c", [("sum += 16u * (uint64_t)(l > aL ? l : aL) + 10u * (uint64_t)(wh > aG ? wh : aG) + 64u;",
                                               "sum += 16u * (uint64_t)l + 10u * (uint64_t)wh + 64u;")],
      "Lg and g take the alphabet's glyphs in the RUN's font", "T 'the kept C', 'the cap (8,000,000 u) decided by'"),
    X("rows-box-term", "damage_effects.c", [("* (bh < Ha ? bh : Ha) + 372u;", "* (bh < Ha ? bh : Ha);")],
      "each boxed code adds 372 (M0's box setup) besides its area", "T 'the kept C', 'the cap (8,000,000 u) decided by'"),
    # -- C4 F3X (§8.6): an accepted top-level PULSE leaves the stale mark; never noted inside a batch --
    X("pulse-stale-note", Z, [("        if (!rl.draws_nothing) ctx->dmg_panel_stale = 1;", "        ctx->dmg_panel_stale = 1;")],
      "the image worker leaves the panel-stale mark as it was after an accepted top-level PULSE",
      "T 'a PULSE (count 2, then count 0) between hinted batches'"),
    X("pulse-note-batch", M, [("        if (present) rl->draws_nothing = 1;", "        rl->draws_nothing = 1;")],
      "the PULSE's note is top-level only (a refused batch after a PULSE still marks)",
      "T 'a batch refused part-way after an accepted PULSE'"),
    # -- ANIM AF1 (Damage FIRMWARE.md §12: the vacate and its ramp, the line profile, FLOW, the squeeze, the column map,
    #    the waiting track; each run alone through the stage's pin watch first) --
    X("ramp-ends-early", "damage_effects.c", [("if (V->v > 15u && j < r) {", "if (V->v > 15u && j + 1u < r) {")],
      "the ramp runs j = 0 .. r - 1 (§12.2: ρ(j) = ⌊15j/r⌋ for j < r)",
      "T 'SHRINK, columns 37 -> 5, 0x10 with a ramp of 2', 'FLOW old, 0x11 attached with a ramp of 3'"),
    X("ramp-rho-ceil", "damage_effects.c", [("cfw_texture_make_lut((uint8_t)((15u * j) / r), lut);", "cfw_texture_make_lut((uint8_t)((15u * j + r - 1u) / r), lut);")],
      "ρ(j) = ⌊15j/r⌋, floor not ceiling (§12.2)",
      "T 'SHRINK, columns 37 -> 5, 0x10 with a ramp of 2, a frame', 'SHRINK, columns 37 -> 3, 0x11 anchor right with a ramp of'"),
    X("flow-vac-through-G", "damage_effects.c", [("                if (V.bt) s = V.bt[s];", "                s = bt[s];")],
      "FLOW's vacate never goes through G (§12.2: the vacate is not dimmed by the verb's levels)",
      "T 'FLOW old, 0x11 attached with a ramp of 3 steps of 6,', 'FLOW old, the carry: f0 9 -> f1 20 (the base holds the'"),
    X("shrink-vac-through-G", "damage_effects.c", [("    damage_vac_of(g, shadow, a, damage_mover_j(m, k), rowbuf, &V);   /* the ramp's table in the row buffer, free from here */", "    damage_vac_of(g, shadow, a, damage_mover_j(m, k), rowbuf, &V); V.bt = bt;")],
      "SHRINK's vacate never goes through G (§12.2)",
      "T 'SHRINK, columns 37 -> 5, 0x10 with a ramp of 2, a frame', 'SHRINK, columns 37 -> 3, 0x11 anchor left, G dimming 15 ->'"),
    X("pieces-vac-through-G", "damage_effects.c", [("    damage_vac_of(g, shadow, tr->area[lens], jk, (uint8_t *)ctx->eng_scratch16, &V);", "    damage_vac_of(g, shadow, tr->area[lens], jk, (uint8_t *)ctx->eng_scratch16, &V); V.bt = bt;")],
      "PIECES layer old's vacate never goes through G (§12.2)",
      "T 'PIECES layer old, uniform, 0x10 at rest (r 0), a frame', 'PIECES layer old, radial 4x3, 0x10 with r = n (5): steps'"),
    X("flow-att-at-b", "damage_effects.c", [("sy = V.v == DMG_VAC_ATT ? (uint32_t)(Ha - Ok) : 0u;", "sy = V.v == DMG_VAC_ATT ? (uint32_t)(Ha - Ob) : 0u;")],
      "FLOW's 0x11 reads the shadow attached at step k's offset Ō(k), not the base's (§12.2, §12.4)",
      "T 'FLOW old, 0x11 attached with a ramp of 3 steps of 6,', 'FLOW old, a per-lens track (both left edges even, the right'"),
    X("shrink-att-sign", "damage_effects.c", [("if (att && wide) dx = ah == 0u ? -(Wkr + J) : Wkr + J;", "if (att && wide) dx = ah == 0u ? Wkr + J : -(Wkr + J);")],
      "SHRINK's 0x11 on columns: the displaced shadow sits on the side the anchor gives (§12.5)",
      "T 'SHRINK, columns 37 -> 3, 0x11 anchor left, G dimming 15 ->', 'SHRINK, columns 37 -> 3, 0x11 anchor right with a ramp of'"),
    X("shrink-att-at-b", "damage_effects.c", [("int32_t Y = t + q, Wkr = wide ? damage_shrink_wr(ctx, g, Wk, q, Wa, Ha) : Wa,", "int32_t Y = t + q, Wkr = wide ? damage_shrink_wr(ctx, g, Wb, q, Wa, Ha) : Wa,")],
      "the vacated columns are those of step k's width W_r(k), not the base's (§12.5)",
      "T 'SHRINK, columns 37 -> 5, 0x10 with a ramp of 2, a frame', 'SHRINK, columns 37 -> 3, 0x11 anchor left, G dimming 15 ->'"),
    X("shrink-att-rows-sign", "damage_effects.c", [("else if (att) sy = av == 0u ? Y - (Hk + J) : Y + (Hk + J);", "else if (att) sy = av == 0u ? Y + (Hk + J) : Y - (Hk + J);")],
      "SHRINK's 0x11 on rows: the displaced shadow sits on the anchor's side (§12.5)",
      "T 'SHRINK, rows 23 -> 4, 0x11 anchor top: steps 1..5 equal the', 'SHRINK, rows 23 -> 4, 0x11 anchor bottom, a frame under it'"),
    X("profile-not-in-range", "damage_motion.c", [("    if (at < *lo) *lo = at;\n    if (at + 2u + 2u * n > *hi) *hi = at + 2u + 2u * n;\n    return 1;", "    return 1;")],
      "the profile's 2 + 2n bytes are in the read range (a cache write over them closes the instance; §12.3)",
      "T 'a cache write over the profile closes the instance (empty);'"),
    X("profile-interp-NL", "damage_effects.c", [("uint32_t u = lam * (n - 1u), i = u / (NL - 1u), nu = u % (NL - 1u);", "uint32_t u = lam * (n - 1u), i = u / NL, nu = u % NL;")],
      "P(λ) interpolates over NL - 1 intervals (§12.3)",
      "T 'FLOW old, a drip profile (n 4 over 17 lines, the last line', 'FLOW old, the carry: f0 9 -> f1 20 (the base holds the'"),
    X("profile-last-entry", "damage_effects.c", [("    if (i == n - 1u) return rd16(p + 2u + 2u * i);", "    if (i == n - 1u) return rd16(p + 2u * i);")],
      "P's last line reads entry n - 1 (§12.3)",
      "T 'FLOW old, a drip profile (n 4 over 17 lines, the last line', 'FLOW old, 0x11 attached with a ramp of 3 steps of 6,'"),
    X("flow-delta-from-k", "damage_effects.c", [("uint32_t D = (uint32_t)(Ok - Ob) * DMG_STRIDE,", "uint32_t D = (uint32_t)Ok * DMG_STRIDE,")],
      "FLOW old moves each line by Ō(k) - Ō(b), the base subtracted (§12.4)",
      "T 'FLOW old, a drip profile (n 4 over 17 lines, the last line', 'FLOW old, a flat profile (n 1), the vacate 0x10 at rest (r'"),
    X("flow-O-past-Ha", "damage_effects.c", [("        if (Ok > Ha) Ok = Ha;                           /* Ō(k);", "        if (Ok > Ha + 1) Ok = Ha + 1;                   /* Ō(k);")],
      "Ō = min(O, Ha) (§12.4)",
      "T 'FLOW old, a drip profile (n 4 over 17 lines, the last line', 'FLOW old, a table with a hold; f1 32,767 with P 4,095 (the'"),
    X("flow-old-odd-byte", "damage_effects.c", [("nib = 2u * lam + 1u >= (uint32_t)Wa, sy =", "nib = 0u, sy =")],
      "an odd Wa's last line is a nibble, its other half kept (FLOW old, axis V)",
      "T 'FLOW old, a drip profile (n 4 over 17 lines, the last line', 'FLOW old, a flat profile (n 1), the vacate 0x10 at rest (r'"),
    X("flow-new-odd-byte", "damage_effects.c", [("        uint32_t xb = ((uint32_t)l >> 1) + lam, nib = 2u * lam + 1u >= (uint32_t)Wa;", "        uint32_t xb = ((uint32_t)l >> 1) + lam, nib = 0u;")],
      "an odd Wa's last line is a nibble, its other half kept (FLOW new, axis V)",
      "T 'FLOW new, axis V, an oscillating table (signed), f0 -10 ->', \"FLOW new, axis V per lens (the right lens's area), linear:\""),
    X("flow-O-s16", "damage_effects.c", [("    return damage_mul((int32_t)damage_profile_P(ctx, g->h1, lam, NL), F) >> 12;", "    return (int16_t)(damage_mul((int32_t)damage_profile_P(ctx, g->h1, lam, NL), F) >> 12);")],
      "O = (P·F) >> 12 in 32 bits, never wrapped to 16 (§12.4)",
      "T 'FLOW new, F past s16 (f0 32,767, f1 -32,768, E -2,048 and'"),
    X("flow-new-V-sign", "damage_effects.c", [("s = bt[shadow[(uint32_t)(Y - O) * DMG_STRIDE + xb]];", "s = bt[shadow[(uint32_t)(Y + O) * DMG_STRIDE + xb]];")],
      "FLOW new, axis V: line λ at row Y reads the shadow at Y - O (§12.4)",
      "T 'FLOW new, axis V, an oscillating table (signed), f0 -10 ->', \"FLOW new, axis V per lens (the right lens's area), linear:\""),
    X("flow-new-H-sign", "damage_effects.c", [("O < 0 ? l + Wa + O : l + Wa, -O, bt, 0);", "O < 0 ? l + Wa + O : l + Wa, O, bt, 0);")],
      "FLOW new, axis H: a row moves by O to the right, the source at x - O (§12.4)",
      "T 'FLOW new, axis H over the backdrop `new`, f0 -20 -> f1 20,'"),
    X("walk-inplace-no-flow", "damage_motion.c", [("            if (((g.verb == DMG_VERB_PIECES || g.verb == DMG_VERB_FLOW) && g.kind == DMG_SRC_RECORD) || g.verb == DMG_VERB_SHRINK)", "            if ((g.verb == DMG_VERB_PIECES && g.kind == DMG_SRC_RECORD) || g.verb == DMG_VERB_SHRINK)")],
      "FLOW kind 0 is an in-place verb in the walk (§12.4: §7.2's in-place rules apply)",
      "T 'FLOW old over a level backdrop 5; its falling table 5 (kind'"),
    X("track-in-place-no-flow", "damage_effects.c", [("        if (((sp[0] == DMG_VERB_PIECES || sp[0] == DMG_VERB_FLOW) && sp[3] == DMG_SRC_RECORD) || sp[0] == DMG_VERB_SHRINK) return 1;", "        if ((sp[0] == DMG_VERB_PIECES && sp[3] == DMG_SRC_RECORD) || sp[0] == DMG_VERB_SHRINK) return 1;")],
      "FLOW kind 0 is in place at paint and at the values (damage_motion_track_in_place)",
      "T 'FLOW old, a drip profile (n 4 over 17 lines, the last line', 'FLOW old, a flat profile (n 1), the vacate 0x10 at rest (r'"),
    X("flow-moves-dropped", "damage_effects.c", [("    if (g->verb == DMG_VERB_FLOW) return g->w0 != g->w1;\n", "")],
      "FLOW moves when w0 != w1 (damage_effects_moves read it as a still PIECES)",
      "T 'over FLOW old [WAIT 2, FLOW 4] (s_e 6), a FILL track', 'waiting s_e - 1 steps: 12; s_e reached by a substituted'"),
    X("flow-lvl-not-eased", "damage_motion.c", [("|| g->verb == DMG_VERB_GLYPHS || g->verb == DMG_VERB_FLOW) e->lvl = damage_motion_ease(", "|| g->verb == DMG_VERB_GLYPHS) e->lvl = damage_motion_ease(")],
      "FLOW's level is eased from lvl0 to lvl1 (§12.4, kind 4 through make_lut)",
      "T 'FLOW new, axis V, an oscillating table (signed), f0 -10 ->', \"FLOW new, axis V per lens (the right lens's area), linear:\""),
    X("flow-reads-dropped", "damage_motion.c", [("|| g.verb == DMG_VERB_PIECES || g.verb == DMG_VERB_FLOW) &&\n                g.kind == DMG_SRC_NEW) reads = 1;", "|| g.verb == DMG_VERB_PIECES) &&\n                g.kind == DMG_SRC_NEW) reads = 1;")],
      "FLOW kind 4 marks the instance READS (the hook's no-pointer guard; no input reaches it)",
      "none: an equivalent mutant (AFR1 a, note 2) — READS' one reader is the present's no-shadow guard; no owner draws "
      "with no shadow published (mode 11 and an armed destroy end every owner first) and FLOW kind 4's paint checks for a "
      "missing shadow itself; the line stays for its class (every `new` reader carries the mark)"),
    X("waits-box-only", "damage_effects.c", [("    return w >= se ? se : 0u;", "    return se;")],
      "a track waits only when its leading WAITs reach s_e = acc + n (§12.8)",
      "T 'waiting s_e - 1 steps: 12; s_e reached by a substituted', 'over SHRINK (s_e 1 + 5) and PIECES layer old (s_e 4):'"),
    X("waits-backdrop-painted", "damage_motion.c", [("        if (t != 0u && k <= damage_effects_waits(ctx, in, t)) continue;   /* AF1 (§12.8): a waiting track, no backdrop, no state */\n", ""), ("        if (!damage_motion_eval(ctx, in, t, k, pe)) continue;\n        const damage_seg *g = &pe->g;\n        int32_t x = pe->x[lens]", "        if (t != 0u && k <= damage_effects_waits(ctx, in, t)) continue;\n        if (!damage_motion_eval(ctx, in, t, k, pe)) continue;\n        const damage_seg *g = &pe->g;\n        int32_t x = pe->x[lens]")],
      "a waiting track paints no backdrop before s_e (§12.8: \"paints nothing — no backdrop\")",
      "T 'over FLOW old [WAIT 2, FLOW 4] (s_e 6), a FILL track', 'a fold across s_e: 5 random schedules (steps passed over on'"),
    X("waits-holds", "damage_motion.c", [(" && !damage_effects_waits(ctx, in, e) &&", " &&")],
      "a waiting track does not hold another's none backdrop (§7.2's holder, §12.8)",
      "T 'a none-backdrop track lying inside a waiting track (and in', 'the order: aux0 bit 1 with an odd left edge 5 (the walk'"),
    X("waits-t0-dropped", "damage_effects.c", [("    if (t == 0u || !damage_motion_track_in_place(ctx, in, &in->track[0])) return 0;",
                                                "    if (!damage_motion_track_in_place(ctx, in, &in->track[0])) return 0;")],
      "track 0 is no later track: §12.8's rule never makes it wait over itself (the none-backdrop rule asks it of track 0 "
      "before the values refuse a segment of 0 steps; AFR1 a, note 1)",
      "T 'the order: track 0 [WAIT 1, FLOW of 0 steps] (literal, and by'"),
    X("quiver-even", "damage_effects.c", [("    return (c & 1u) ? m->g.dx[0] : 0;", "    return (c & 1u) ? 0 : m->g.dx[0];")],
      "the quiver J = dxL on an odd count c of equal E (§12.5)",
      "T 'SHRINK, the quiver dxL 5 at flat runs of 1, 2 and 3 (two'"),
    X("Wr-unclamped", "damage_effects.c", [("    return Wr > (uint32_t)Wa ? Wa : (int32_t)Wr;", "    return (int32_t)Wr;")],
      "W_r(k) is clamped to Wa (§12.5's row profile)",
      "T 'SHRINK, a bell row profile (0, 4095, 0), columns to 0, the'"),
    X("carry-ignored", "damage_effects.c", [("if ((s0 | s1) == 0u || (k == 0u && !(m->g.opt & DMG_SHRINK_CARRY))) return (int32_t)full;", "if ((s0 | s1) == 0u || k == 0u) return (int32_t)full;")],
      "the carry (opt bit 0) starts at w0, not the full width (§12.5)",
      "T 'SHRINK, the carry (opt bit 0): the base at w0 20 of 37,', 'SHRINK, the carry and a profile (opt bits 0 and 1), the'"),
    X("map-rank", "damage_effects.c", [("            X++;\n        }\n        sx++;\n    }", "            X++;\n            sx++;\n        }\n    }")],
      "the column map's source index advances over dropped columns too (the c-th kept column)",
      "T 'the host differential, two seeds of 3,000 rows each (random', 'SHRINK, a bell row profile (0, 4095, 0), columns to 0, the'"),
    X("map-odd-first-edge", "damage_effects.c", [("            else d[i] = (uint8_t)((d[i] & 0xF0u) | v);           /* an odd first edge */", "            else d[i] = (uint8_t)((d[i] & 0x0Fu) | (v << 4));")],
      "the map's odd first edge writes the low nibble (x odd)",
      "T 'the host differential, two seeds of 3,000 rows each (random', 'SHRINK, a bell row profile (0, 4095, 0), columns to 0, the'"),
    X("map-odd-last-edge", "damage_effects.c", [("    if (have) { uint32_t i = (uint32_t)(X - 1) >> 1; d[i] = (uint8_t)((d[i] & 0x0Fu) | (hi << 4)); }   /* an odd last edge */", "")],
      "the map's odd last edge writes the high nibble",
      "T 'the host differential, two seeds of 3,000 rows each (random', 'SHRINK, a bell row profile (0, 4095, 0), columns to 0, the'"),
    X("map-G-skipped", "damage_effects.c", [("uint32_t v = G16[(sx & 1) ? (src[(uint32_t)sx >> 1] & 0x0Fu) : (uint32_t)(src[(uint32_t)sx >> 1] >> 4)];", "uint32_t v = (sx & 1) ? (src[(uint32_t)sx >> 1] & 0x0Fu) : (uint32_t)(src[(uint32_t)sx >> 1] >> 4);")],
      "the map's bytes go through G16",
      "T 'the host differential, two seeds of 3,000 rows each (random', '25 programs (W 1 and Wa - 1 among them, every anchor pair):'"),
    X("budget-flow-NL", "damage_motion.c", [("        return 3u * A + 64u * ((g->aux0 & 1u) ? Ha : (Wa + 1u) >> 1);", "        return 3u * A;")],
      "FLOW's budget term is 3A + 64·NL (§12.9)",
      "T 'kept C: FLOW old 1,024 + 3A + 64·17; FLOW new over a level', 'FLOW old beside seven FLOW new tracks: a sum of exactly'"),
    X("budget-shrink-Ha", "damage_motion.c", [("return (scales ? 13u * A : 3u * A) + ((g->opt & DMG_SHRINK_PROFILE) ? 64u * Ha : 0u);", "return (scales ? 13u * A : 3u * A);")],
      "SHRINK with a row profile adds 64·Ha (§12.9)",
      "T 'kept C: FLOW old 1,024 + 3A + 64·17; FLOW new over a level', 'SHRINK with a profile beside seven FLOW new tracks: a sum'"),
    X("vacate-r-below-n", "damage_effects.c", [("    return (v == DMG_VAC_NEW || (attached && v == DMG_VAC_ATT)) && r <= n;", "    return (v == DMG_VAC_NEW || (attached && v == DMG_VAC_ATT)) && r < n;")],
      "the ramp r may equal n (§12.2: r <= n)",
      "T \"FLOW's src: a level with a ramp byte, 0x10 with r past n, v\", \"SHRINK's src: v 0x12 12, a level with a ramp byte 12, 0x10\""),
    X("pieces-takes-0x11", "damage_effects.c", [("g->kind == DMG_SRC_RECORD && !damage_vacate_ok(g->src, g->steps, 0u)) return 0;", "g->kind == DMG_SRC_RECORD && !damage_vacate_ok(g->src, g->steps, 1u)) return 0;")],
      "PIECES layer old refuses 0x11 (§12.2: 0x11 is SHRINK's and FLOW's)",
      "T 'PIECES layer old: 0x11 12, 0x10 with r past n 12, a level'"),
    X("quiver-64", "damage_effects.c", [("if (g->dx[0] < 0 || g->dx[0] > 63 ||", "if (g->dx[0] < 0 || g->dx[0] > 64 ||")],
      "dxL is 0..63 (§12.5)",
      "T \"SHRINK's quiver: dxL 64 12, dxL -1 12, dxL 3 without 0x11\""),
    X("profile-n-128", "damage_motion.c", [("if (n < 1u || n > DMG_PROFILE_N_MAX ||", "if (n < 1u || n >= DMG_PROFILE_N_MAX ||")],
      "a profile's n is 1..128, 128 taken (§12.3)",
      "T 'the profile: n 129, the reserved byte, an entry 4,096, the'"),
    X("profile-p-4095", "damage_motion.c", [("if (rd16(p + 2u + 2u * i) > DMG_PROFILE_P_MAX) return 0;", "if (rd16(p + 2u + 2u * i) >= DMG_PROFILE_P_MAX) return 0;")],
      "a profile entry is <= 4095, 4095 taken (§12.3)",
      "T 'FLOW old and new taken (the base', 'FLOW old over a level backdrop 5; its falling table 5 (kind'"),
    X("profile-end-at", "damage_motion.c", [("if (at > size || size - at < 2u) return 0;", "if (at > size) return 0;")],
      "a profile record starting at the cache's end is refused (5; `cachetail` plants a well-formed one there)",
      "T 'a profile whose record starts at the cache's end or past it'"),
    X("profile-end-past", "damage_motion.c", [("if (at > size || size - at < 2u) return 0;", "if (size - at < 2u) return 0;")],
      "a profile record starting past the cache's end is refused (5; `size - at` wraps there; a planted one)",
      "T 'a profile whose record starts at the cache's end or past it'"),
    # ANIM AF2: BURN (verb 8, bit 16); each row planted once alone and caught by the AF2 groups
    X("burn-below-bound", "damage_effects.c", [("uint32_t c0 = h - (S < h ? S : h), nib", "uint32_t c0 = h + 1u - (S < h ? S : h), nib")],
      "BURN's below band ends at h - S (§12.6)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-char-bound", "damage_effects.c", [("uint32_t c3 = h + Tmax < Ha ? h + Tmax : Ha,", "uint32_t c3 = h + Tmax + 1u < Ha ? h + Tmax + 1u : Ha,")],
      "the char band ends at h + Tmax (§12.6)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-above-painted", "damage_effects.c", [("uint32_t c3 = h + Tmax < Ha ? h + Tmax : Ha,", "uint32_t c3 = Ha,")],
      "above h + Tmax nothing is painted: the panel keeps the old screen (§12.6)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-phi-is-j", "damage_effects.c", [("phi = j / ((uint32_t)g->aux1 >> 8);", "phi = j + 0u * ((uint32_t)g->aux1 >> 8);")],
      "the tongues and embers change at φ = ⌊j / fl⌋ (§12.6)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-knot-weights-swapped", "damage_effects.c", [("T = (T0 * (kw - nu) + T1 * nu) / kw;", "T = (T0 * nu + T1 * (kw - nu)) / kw;")],
      "T_λ weighs knot κ by kw - ν and κ + 1 by ν (§12.6)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-knot-next-dropped", "damage_effects.c", [("T = (T0 * (kw - nu) + T1 * nu) / kw;", "T = (T0 * (kw - nu) + T0 * nu) / kw;")],
      "T_λ interpolates to knot κ + 1 (§12.6)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-knots-stale", "damage_effects.c", [("if (k != kap) { kap = k;", "if (0) { kap = k;")],
      "the knots move on as λ / kw rises (§12.6)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-ember-key-d", "damage_effects.c", [("0x01000000u + ((Ha - 1u - d) << 12) + lam", "0x01000000u + (d << 12) + lam")],
      "the ember key holds Y - t (rows from the top), not d (§12.6)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-ember-le", "damage_effects.c", [("& 0xFFu) < dens ? ember : scorch", "& 0xFFu) <= dens ? ember : scorch")],
      "an ember where the hash's low byte is below the density, strictly (§12.6)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-hot-tip-swapped", "damage_effects.c", [("((hot * (T - (d - h)) + tip * (d - h)) / T)", "((tip * (T - (d - h)) + hot * (d - h)) / T)")],
      "the flame is hot at its foot and tip at its top (§12.6)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-h-16-bit", "damage_effects.c", [("uint32_t h = H + damage_profile_P(ctx, g->h1, lam, NL), T = 0;", "uint32_t h = (uint16_t)(H + damage_profile_P(ctx, g->h1, lam, NL)), T = 0;")],
      "h is exact in 32 bits (a 2-byte entry saturates, §12.15): y = dy = 32,767 puts it past the area",
      "T 'BURN, y = dy = 32,767 with a ragged edge 0..40: h 65,534 .. '"),
    X("burn-ragged-dropped", "damage_effects.c", [("uint32_t h = H + damage_profile_P(ctx, g->h1, lam, NL), T = 0;", "uint32_t h = H + 0u * damage_profile_P(ctx, g->h1, lam, NL), T = 0;")],
      "the ragged edge's P(λ) is added to every line's h (§12.6)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-odd-wa-byte", "damage_effects.c", [("nib = 2u * lam + 1u >= Wa, d = 0;", "nib = 0u * Wa, d = 0;")],
      "the last line of an odd Wa is a nibble (§12.6)",
      "T 'BURN, odd Wa (33): the last line a nibble, the pixel past th'"),
    X("burn-ramp-dropped", "damage_effects.c", [("s = shadow ? shadow[o] : 0u; if (V.bt) s = V.bt[s];", "s = shadow ? shadow[o] : 0u;")],
      "the below source 0x10 comes up through the ramp while j < r (§12.2)",
      "T 'BURN, the below source 0x10 with a ramp of 3 over 6 steps, e'"),
    X("burn-below-reads-fb", "damage_effects.c", [("s = shadow ? shadow[o] : 0u; if (V.bt) s = V.bt[s];", "s = shadow ? fb[o] : 0u; if (V.bt) s = V.bt[s];")],
      "the below source reads the shadow, not the panel (§12.2)",
      "T 'BURN, the below source 0x10 with a ramp of 3 over 6 steps, e'"),
    X("burn-tag-not-mixed", "damage_effects.c", [("uint32_t sigma = (uint32_t)g->h0 ^ ((g->opt & 0x80u) ? tag : 0u);", "uint32_t sigma = (uint32_t)g->h0 ^ (0u * tag);")],
      "opt bit 7 mixes the tag into BURN's seed (§12.6, §7.2)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-exception-no-burn", "damage_motion.c", [("if ((g.verb != DMG_VERB_REVEAL && g.verb != DMG_VERB_BURN) ||", "if ((g.verb != DMG_VERB_REVEAL) ||")],
      "the none-backdrop exception takes one BURN (§12.6)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-exception-two-taken", "damage_motion.c", [("    return reveals == 1u;\n}", "    return reveals >= 1u;\n}")],
      "two REVEAL or BURN segments in a none-backdrop track are 2 (§12.6)",
      "T 'BURN: the none-backdrop rule: two BURN segments in a track 2'"),
    X("burn-budget-3A-dropped", "damage_motion.c", [("return 3u * A + 10u * (uint64_t)Wa *", "return 0u * A + 10u * (uint64_t)Wa *")],
      "BURN's term has 3·A (§12.9)",
      "T 'kept C: S 4 Tmax 9 kw 3'"),
    X("burn-budget-bands-dropped", "damage_motion.c", [("return 3u * A + 10u * (uint64_t)Wa * (band < Ha ? band : Ha) +", "return 3u * A + 0u * (uint64_t)Wa * (band < Ha ? band : Ha) +")],
      "BURN's term has 10·Wa·min(S + Tmax, Ha) (§12.9)",
      "T 'kept C: S 4 Tmax 9 kw 3'"),
    X("burn-budget-band-not-min", "damage_motion.c", [("(band < Ha ? band : Ha)", "(band)")],
      "BURN's bands term is bounded by Ha (§12.9)",
      "T 'kept C: S 4 Tmax 9 kw 3'"),
    X("burn-budget-lines-dropped", "damage_motion.c", [("64u * (uint64_t)(NL + (NL + kw - 1u) / kw + 1u);", "64u * (uint64_t)((NL + kw - 1u) / kw + 1u);")],
      "BURN's term has 64·NL (§12.9)",
      "T 'kept C: S 4 Tmax 9 kw 3'"),
    X("burn-budget-knots-dropped", "damage_motion.c", [("64u * (uint64_t)(NL + (NL + kw - 1u) / kw + 1u);", "64u * (uint64_t)(NL + 1u + 0u * kw);")],
      "BURN's term has 64·⌈NL / kw⌉ (§12.9)",
      "T 'kept C: S 4 Tmax 9 kw 3'"),
    X("burn-budget-kw-tmax0", "damage_motion.c", [("kw = (g->aux0 & 0xFFu) == 0u || (g->aux0 >> 8) == 0u ? 1u :", "kw = (g->aux0 >> 8) == 0u ? 1u :")],
      "BURN's term reads kw as 1 when Tmax is 0 (§12.9)",
      "T 'kept C: S 4 Tmax 9 kw 3'"),
    X("burn-budget-line-dropped", "damage_motion.c", [("    if (g->verb == DMG_VERB_BURN) {          /* ANIM AF2 (§12.9)", "    if (0) {          /* ANIM AF2 (§12.9)")],
      "BURN has its own budget term, not the record DRAW's (§12.9)",
      "T 'kept C: S 4 Tmax 9 kw 3'"),
    X("burn-walk-bound-flow", "damage_motion.c", [("g.verb > (v2 ? DMG_VERB_BURN : DMG_VERB_REVEAL)", "g.verb > (v2 ? DMG_VERB_FLOW : DMG_VERB_REVEAL)")],
      "verb 8 is BURN on a bit-16 build (§12.9)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    X("burn-walk-bound-9", "damage_motion.c", [("g.verb > (v2 ? DMG_VERB_BURN : DMG_VERB_REVEAL)", "g.verb > (v2 ? DMG_VERB_BURN + 1u : DMG_VERB_REVEAL)")],
      "verbs above 8 are 5 (§12.9)",
      "T 'BURN: verb 9 (above 8) 5'"),
    X("burn-val-src-0x11", "damage_effects.c", [("        if (!damage_vacate_ok(g->src, g->steps, 0u)) return 0;                       /* below:", "        if (!damage_vacate_ok(g->src, g->steps, 1u)) return 0;                       /* below:")],
      "BURN's below source refuses 0x11 (§12.2: 12)",
      "T 'BURN: the below source: 0x11 12, a level with a ramp byte 12'"),
    X("burn-val-dy-only-y", "damage_effects.c", [("        if (g->y < 0 || g->dy < 0) return 0;", "        if (g->y < 0) return 0;")],
      "BURN's dy < 0 is 12 (§12.9)",
      "T 'BURN: y < 0 12, dy < 0 12 (as s16): -1 and -32,768'"),
    X("burn-values-not-called", "damage_motion.c", [("g.verb == DMG_VERB_FLOW || g.verb == DMG_VERB_BURN) &&\n", "g.verb == DMG_VERB_FLOW) &&\n")],
      "BURN's values are checked (12, §12.9)",
      "T 'BURN: kw 0 with Tmax 1 12, fl 0 12 — decided at a PLAY-AFTER'"),
    X("burn-flame-u-plus-one", "damage_effects.c", [("((hot * (T - (d - h)) + tip * (d - h)) / T)", "((hot * (T - (d - h + 1u)) + tip * (d - h + 1u)) / T)")],
      "the flame's level at u = d - h, hot at its foot (§12.6)",
      "T 'BURN, the five bands over a ragged edge (n 4 over 17 lines),'"),
    # ANIM AF2b (FIRMWARE.md §14.2, §14.3, §14.8): the decay backdrop 0x22 (bit 20); the walk's four one-line checks are --new's
    X("decay-walk-v1-decay", "damage_motion.c", [("(v2 && (back == DMG_BACK_NEW || back == DMG_BACK_DECAY))", "((v2 && back == DMG_BACK_NEW) || back == DMG_BACK_DECAY)")],
      "0x22 only on a version-2 track (5 in a version-1 record, §14.2)",
      "T '5: 0x22 in a version-1 record'"),
    X("decay-walk-reserved-any", "damage_motion.c", [("(back != DMG_BACK_DECAY && h[3] != 0u)", "h[3] != 0u")],
      "with 0x22 the reserved byte is the decay byte, not refused for being non-zero (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-byte-not-kept", "damage_motion.c", [("tr->perlens = (uint8_t)pl; tr->decay = h[3];", "tr->perlens = (uint8_t)pl;")],
      "the walk keeps the decay byte in the track (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-budget-decay-dropped", "damage_motion.c", [("if (tr->backdrop == DMG_BACK_DECAY) return 3u * A;", "if (0) return 3u * A;")],
      "0x22's budget term is 3·A, not a level's A (§14.8)",
      "T 'six whole-panel 0x22 tracks'"),
    X("decay-budget-decay-4A", "damage_motion.c", [("return 3u * A;                 /* ANIM AF2b", "return 4u * A;                 /* ANIM AF2b")],
      "0x22's budget term is 3·A (§14.8)",
      "T 'six whole-panel 0x22 tracks'"),
    X("decay-paint-path-ignored", "damage_motion.c", [("(record & DMG_PAINT_PRESERVE) && k < in->T", "k < in->T")],
      "a step drawn on the direct path (the shadow copied first) is a level-0 fill, not a decay (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-paint-T-decays", "damage_motion.c", [("(record & DMG_PAINT_PRESERVE) && k < in->T", "(record & DMG_PAINT_PRESERVE)")],
      "step T is a level-0 fill on every path (§14.2, §14.3)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-paint-no-decay", "damage_motion.c", [("damage_motion_decay(ctx, buf, &c, tr->decay);", "damage_motion_fill(buf, &c, c.l, c.t, c.r, c.b, 0u);")],
      "at k < T on the preserve path the area decays through D (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-present-never-preserve", "damage_motion.c", [("path == DMG_PATH_PRESERVE ? 1 | DMG_PAINT_PRESERVE : 1,", "1,")],
      "the present tells the painter its path: the preserve path decays (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-present-always-preserve", "damage_motion.c", [("path == DMG_PATH_PRESERVE ? 1 | DMG_PAINT_PRESERVE : 1,", "1 | DMG_PAINT_PRESERVE,")],
      "the present tells the painter its path: the direct path fills level 0 (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-pass-odd-left", "damage_motion.c", [("{ row[x >> 1] = (uint8_t)((row[x >> 1] & 0xF0u) | (bt[row[x >> 1]] & 0x0Fu)); x++; }", "x++;")],
      "an odd left edge's low nibble decays (§14.2, nibble edges included)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-pass-odd-left-byte", "damage_motion.c", [("{ row[x >> 1] = (uint8_t)((row[x >> 1] & 0xF0u) | (bt[row[x >> 1]] & 0x0Fu)); x++; }", "{ row[x >> 1] = bt[row[x >> 1]]; x++; }")],
      "an odd left edge decays its own nibble alone, not the pixel before the area (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-pass-odd-right", "damage_motion.c", [("if (x < c->r) row[x >> 1] = (uint8_t)((row[x >> 1] & 0x0Fu) | (bt[row[x >> 1]] & 0xF0u));", "")],
      "an odd right edge's high nibble decays (§14.2, nibble edges included)",
      "T 'decay, a phone frame whose present lost the claim'"),
    X("decay-pass-odd-right-byte", "damage_motion.c", [("if (x < c->r) row[x >> 1] = (uint8_t)((row[x >> 1] & 0x0Fu) | (bt[row[x >> 1]] & 0xF0u));", "if (x < c->r) row[x >> 1] = bt[row[x >> 1]];")],
      "an odd right edge decays its own nibble alone, not the pixel past the area (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-D-round", "damage_motion.c", [("uint32_t hi = ((b >> 4) * f) >> 4, lo = ((b & 15u) * f) >> 4;", "uint32_t hi = ((b >> 4) * f + 8u) >> 4, lo = ((b & 15u) * f + 8u) >> 4;")],
      "D(v) = max(0, ⌊v·f / 16⌋ − s): the floor (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-D-s-ignored", "damage_motion.c", [("bt[b] = (uint8_t)(((hi > s ? hi - s : 0u) << 4) | (lo > s ? lo - s : 0u));", "bt[b] = (uint8_t)((hi << 4) | lo);")],
      "D subtracts s (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-D-fs-swapped", "damage_motion.c", [("uint32_t f = fs >> 4, s = fs & 15u;", "uint32_t f = fs & 15u, s = fs >> 4;")],
      "f is the decay byte's high nibble, s its low (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-table-nibbles-swapped", "damage_motion.c", [("bt[b] = (uint8_t)(((hi > s ? hi - s : 0u) << 4) | (lo > s ? lo - s : 0u));", "bt[b] = (uint8_t)(((lo > s ? lo - s : 0u) << 4) | (hi > s ? hi - s : 0u));")],
      "the table's entry b is D(b >> 4) << 4 | D(b & 15) (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-fill-not-0", "damage_motion.c", [("tr->backdrop <= 15u ? tr->backdrop : 0u", "tr->backdrop")],
      "0x22's fill at k = T and on the direct path is level 0 (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
    X("decay-no-fill", "damage_motion.c", [("else if (tr->backdrop <= 15u || tr->backdrop == DMG_BACK_DECAY)", "else if (tr->backdrop <= 15u)")],
      "0x22 paints its whole area at k = T and on the direct path: a level-0 fill (§14.2)",
      "T 'decay, (f, s) = (10, 1)'"),
]


def func_range(lines, name):
    """(first, last) line index of the static function `name`: its signature line to its closing `}`. A forward
    declaration (a signature line, or its last continuation line, ending in `;`) is not the definition and is skipped
    (C3 X3, V2F F-2 b: damage_fast_keep's and damage_motion_ease_rises' declarations ranged their checks out)."""
    sig = re.compile(rf"^static\b.*\b{re.escape(name)}\(")
    def declaration(i):                                   # the signature's lines up to its closing `)`, then `;` or not
        depth = 0
        for j in range(i, len(lines)):
            depth += lines[j].count("(") - lines[j].count(")")
            if depth <= 0:
                return re.sub(r"/\*.*?\*/\s*$", "", lines[j]).rstrip().endswith(";")
        return False
    start = next((i for i, l in enumerate(lines) if sig.match(l) and not declaration(i)), None)
    if start is None: raise SystemExit(f"mutate.py: CHECK_FUNCS names {name}, which is not in its source")
    end = next((i for i in range(start, len(lines)) if lines[i] == "}"), None)
    if end is None: raise SystemExit(f"mutate.py: {name} has no closing brace at column 0")
    return start, end


def sites(files, kinds=("guard", "check")):
    """(kind, file, line index, text) of every one-line site, guards then checks, in file order."""
    out = []
    for name in files:
        lines = (ROOT / "patches" / name).read_text().splitlines()
        if "guard" in kinds:
            out += [("guard", name, i, l.strip()) for i, l in enumerate(lines) if GUARD.match(l)]
        if "check" in kinds:
            for fn in CHECK_FUNCS.get(name, ()):
                a, b = func_range(lines, fn)
                out += [("check", name, i, lines[i].strip()) for i in range(a, b) if CHECK.match(lines[i])]
    return out


def pattern(kind):
    return GUARD if kind == "guard" else CHECK


def line_of(text, needle, what):
    hits = [i for i, l in enumerate(text.split("\n")) if needle in l]
    if len(hits) != 1: raise ValueError(f"{what}: {needle!r} is on {len(hits)} lines, not one")
    return hits[0]


def apply_edits(text, entry):
    """The source with the entry's edits applied in order; ValueError when an edit does not match exactly once."""
    for e in entry["edits"]:
        if e[0] in ("swap", "move"):
            ls = text.split("\n")
            a, b = line_of(text, e[1], entry["id"]), line_of(text, e[2], entry["id"])
            if e[0] == "swap":
                ls[a], ls[b] = ls[b], ls[a]
            else:
                moved = ls.pop(a)
                ls.insert(b if a < b else b + 1, moved)
            text = "\n".join(ls)
            continue
        old, new = e
        n = text.count(old)
        if n != 1: raise ValueError(f"{entry['id']}: an edit's text is found {n} times, not once: {old[:70]!r}")
        text = text.replace(old, new, 1)
    return text


def in_session(pid, sid):
    """Is `pid` a live process (no zombie) whose session id is `sid`, now? /proc/<pid>/stat: after the last `)` come the
    state, the parent, the process group and the session."""
    try:
        f = pathlib.Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()
    except (FileNotFoundError, ProcessLookupError):
        return False                                       # it has ended
    return f[0] not in (b"Z", b"X") and int(f[3]) == sid


def end_group(p):
    """End every process of the gate's SESSION, wait until none is left, then reap the gate. The gate was started in a new
    session, so the session's id is p.pid; a process is signalled by that id and nothing wider, read again at the signal:
    the pidfd is taken first, so a pid reused in between cannot be the one that gets it. While the gate is not reaped its
    number cannot belong to another process; once it is, its result was in, and nothing is signalled. (AFX-3: the process
    group, ended until then, leaves what `--wrap`'s `timeout` runs: it makes a group of its own. A process that starts a
    session of its own is not followed; no gate script does. AFX-1 had put this function back: D60.)"""
    if p.returncode is not None: return
    while left := [int(d) for d in os.listdir("/proc") if d.isdigit() and in_session(d, p.pid)]:
        for pid in left:
            try:
                fd = os.pidfd_open(pid)
            except ProcessLookupError:
                continue                                   # ended since the listing
            try:
                if in_session(pid, p.pid): signal.pidfd_send_signal(fd, signal.SIGKILL)
            except ProcessLookupError:
                pass                                       # ended since the reading
            finally:
                os.close(fd)
        time.sleep(0.01)                                   # then listed again: one may have forked before its signal
    p.communicate()


def run_gates(work, budget, wrap=()):
    """The three host gates against the copy. Returns (verdict, note), where the verdict is True
    (a gate reacted), False (none did), None (the mutant did not build), "hung", or "ran away" (C3 X3: `--wrap`'s
    command ended the gate by its own limit or bound, exit 99 — never counted as caught).

    The sweep is the EXTERNAL SUPERVISOR the Three Absolute Rules call for: this is an offline
    measuring tool running a deliberately broken build, not a BLE, render, input or flashing path,
    and a guard whose removal stops the harness returning is a RESULT to report rather than a
    reason to wait for ever. Seen on the first run (2026-09-16): one mutant left `cfw_host`
    spinning and the sweep sat behind it. `--budget` is generous — a clean mutant takes seconds —
    and a hung one is reported, not silently skipped.
    """
    for script in ("run_vectors.py", "run_self_test.py", "test_damage_ext.py"):
        # its own session: the harness it starts is in it, whatever groups --wrap makes, and ending the
        # session on expiry ends the harness too (ending the script alone left `cfw_host` running)
        p = subprocess.Popen([*wrap, sys.executable, str(work / "host" / script)], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, cwd=work, start_new_session=True)
        try:
            try:
                out, err = p.communicate(timeout=budget)
            except subprocess.TimeoutExpired:
                end_group(p)
                return "hung", f"{script} did not return in {budget}s; its session's processes were ended"
        except BaseException:                              # a stop (main's handler), in a budget's expiry as well
            end_group(p)
            raise
        if "host build failed" in out + err:
            return None, f"build failed ({script})"
        if wrap and p.returncode == 99:                    # capped's own answer: ended by the limit, the bound or a signal
            return "ran away", f"{script}: ended by --wrap's limit or bound (exit 99)"
        if p.returncode != 0:
            # a check's own FAIL line, or a RESULT that counts mismatches (C4 F2: not a note's "mismatches 0", which
            # stood in for a FAIL and hid a harness that ended on a signal before any check failed)
            first = next((l.strip() for l in out.splitlines()
                          if l.lstrip().startswith("FAIL") or re.match(r"RESULT: [1-9]\d* mismatch", l)), "")
            # C4 F2: a harness ended by a signal (test_damage_ext.py's run() exits "harness exited -N") before any check
            # failed ran away (the machine's rule); after a check failed by a comparison it is caught, and the note says so
            sig = re.search(r"harness exited (-\d+)", out + err)
            if sig and not first:
                return "ran away", f"{script}: the harness ended on signal {-int(sig.group(1))} before any check failed"
            return True, script + (f": {first[:120]}" if first else "") + (
                f"; later the harness ended on signal {-int(sig.group(1))}" if sig else "")
    return False, ""


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_masked(work):
    """tools/verify.py step 8 — the masked section — on the copy's sources: the ARM compile as gen_patches.py
    makes it (patches/build.py's flags), its disassembly, the busy word's offset from a probe compile, then
    verify.py's own masked_check. The copy's verify.py is loaded, so its PATCHES is the copy's. Returns
    (True, the failed checks) when step 8 fails, (False, "") when it passes, (None, why) when the ARM build
    does not complete."""
    vm = load("verify_for_mutate", work / "tools" / "verify.py")
    build = vm.load_module("build_for_mutate", work / "patches" / "build.py")
    r = vm.Report()
    out = io.StringIO()
    with tempfile.TemporaryDirectory(prefix="step8-", dir=work) as td, contextlib.redirect_stdout(out):
        build.OBJ_DIR = td
        # the compiler's own stderr (build.py does not capture it; -Wall -Wextra) goes to a file, read back
        # into the note when the build fails, so a sweep's log keeps one line per mutant
        log = pathlib.Path(td) / "clang.stderr"
        saved = os.dup(2)
        try:
            with open(log, "w") as f:
                os.dup2(f.fileno(), 2)
            build.compile_text(str(work / "patches" / "patches_main.c"))
        except (subprocess.CalledProcessError, getattr(build, "BuildError", RuntimeError)) as e:
            os.dup2(saved, 2)
            return None, f"the ARM build failed: {e}: " + log.read_text().strip()[-300:]
        finally:
            os.dup2(saved, 2)
            os.close(saved)
        # with relocations, as verify.py reads the object since C1-R6 A6-2 (b): without them a call to a global
        # function reads as a call into its caller's middle, and step 8's A6-1 check fails the unmutated base
        dis = subprocess.run([vm.objdump_tool(), "-dr", "--no-show-raw-insn", str(pathlib.Path(td) / "patches_main.o")],
                             capture_output=True, text=True)
        if dis.returncode != 0:
            return None, "llvm-objdump failed: " + dis.stderr.strip()[-200:]
        busy = vm.probe_field(pathlib.Path(td), build, vm.BUSY_FIELD, r)
        # C2 F2: with the A6-1 sites read by hand (WORD_ARGS_READ), as verify.py's main passes them; and the input hook's
        # exit check (§6.2: it never consumes), which also reads only the ARM build
        # C3 X3: and the stores read by hand (STORES_READ, C3 F5), without which the unmutated copy's step 8 fails and the
        # default sweep stops at its base
        vm.masked_check({"dis": dis.stdout, "base": 0, "busy": busy, "word_args": getattr(vm, "WORD_ARGS_READ", None),
                         "stores_read": getattr(vm, "STORES_READ", None)}, r)
        if hasattr(vm, "input_hook_exits"):
            probs, _ = vm.input_hook_exits(vm.parse_dis(dis.stdout))
            r.check("every exit of the input hook is the stock dispatcher's tail call", not probs, "; ".join(probs))
    if r.fails:
        return True, "step 8 FAILS: " + "; ".join(f[:110] for f in r.fails)
    return False, ""


def verdict(hit):
    return ("HUNG" if hit == "hung" else "RAN AWAY" if hit == "ran away" else "BUILD?" if hit is None
            else "caught" if hit else "NOT CAUGHT")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", action="append", choices=SOURCES, help="only this source (repeatable)")
    ap.add_argument("--only", action="append", choices=("guard", "check", "extra"),
                    help="only this kind of mutant (repeatable; default all three)")
    ap.add_argument("--id", action="append", help="only this EXTRA entry (repeatable; implies --only extra)")
    ap.add_argument("--limit", type=int, default=0, help="stop after N sites (one-line sites and EXTRA entries)")
    ap.add_argument("--list", action="store_true", help="enumerate the sites and the EXTRA entries and exit")
    ap.add_argument("--budget", type=int, default=300,
                    help="seconds a single gate may take before the mutant is reported as hung (default 300)")
    ap.add_argument("--tmp", help="the directory the temporary copy is made under (default: the system's)")
    ap.add_argument("--json", help="write every verdict to this file")
    ap.add_argument("--new", metavar="REF", help="only the one-line sites whose text the source at git REF does not have "
                    "(C3 F5: a stage's new guards; EXTRA entries are chosen with --id)")
    ap.add_argument("--wrap", metavar="CMD", help="a command each gate script runs under, split on spaces (C3 X3: a "
                    "machine's limit wrapper, e.g. a script that sets an address-space limit and a time bound and exits 99 "
                    "when it ends the run); its exit 99 is reported as RAN AWAY, never caught")
    a = ap.parse_args()
    wrap = tuple(a.wrap.split()) if a.wrap else ()
    kinds = tuple(a.only or (("extra",) if a.id else ("guard", "check", "extra")))
    files = a.file or SOURCES
    found = sites(files, kinds)
    if a.new:                                              # C3 F5: the sites a stage added, by their text at REF
        def old_lines(name):
            r = subprocess.run(["git", "show", f"{a.new}:patches/{name}"], cwd=ROOT, capture_output=True, text=True)
            return {l.strip() for l in r.stdout.splitlines()} if r.returncode == 0 else set()
        olds = {n: old_lines(n) for n in files}
        found = [x for x in found if x[3] not in olds[x[1]]]
    extra = [x for x in EXTRA if "extra" in kinds and x["file"] in files and (not a.id or x["id"] in a.id)]
    if a.id:
        unknown = sorted(set(a.id) - {x["id"] for x in EXTRA})
        if unknown: raise SystemExit(f"mutate.py: no EXTRA entry {', '.join(unknown)}")
    if len({x["id"] for x in EXTRA}) != len(EXTRA): raise SystemExit("mutate.py: two EXTRA entries share an id")
    if a.limit:
        found = found[:a.limit]
        extra = extra[:max(0, a.limit - len(found))]
    pristine_all = {n: (ROOT / "patches" / n).read_text() for n in SOURCES}
    bad = []
    for x in extra:                                        # every entry must apply to the pristine source
        try:
            apply_edits(pristine_all[x["file"]], x)
        except ValueError as e:
            bad.append(str(e))
    if bad:
        print("EXTRA entries that do not match the sources (fix the entry; nothing was run):")
        for b in bad: print(f"  {b}")
        return 2
    has_call = lambda kind, text: bool(CALL.search(pattern(kind).match(text).group("cond")))
    calls = sum(1 for k, _, _, t in found if has_call(k, t))
    if a.list:
        for kind, name, i, text in found:
            mark = "call" if has_call(kind, text) else "    "
            print(f"{kind:5s} {name}:{i + 1}  {mark}  {text[:100]}")
        for x in extra:
            print(f"extra {x['file']}  {x['id']}{'  [+ step 8]' if x['arm'] else ''}\n"
                  f"        removes: {x['removes']}\n        catch:   {x['catch']}")
        print(f"\n{sum(1 for s in found if s[0] == 'guard')} guard(s), {sum(1 for s in found if s[0] == 'check')} "
              f"check(s), {calls} with a call in the condition (run with both operators); {len(extra)} EXTRA entr"
              f"{'y' if len(extra) == 1 else 'ies'}, every one applying to the sources")
        return 0

    # SIGTERM, SIGINT and SIGHUP become an exception, so the running gate's session is ended and the
    # temporary copy removed on the way out (a SIGHUP or SIGINT ignored at the start, `nohup` or a
    # background shell, stays ignored). The first stop makes the later ones ignored (AFX-3): a second
    # one cannot interrupt the ending or the removal
    def stop(signum, _frame):
        for x in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP): signal.signal(x, signal.SIG_IGN)
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, stop)
    for x in (signal.SIGINT, signal.SIGHUP):
        if signal.getsignal(x) is not signal.SIG_IGN: signal.signal(x, stop)

    sys.path.insert(0, str(ROOT / "host"))
    import run_vectors                                      # only to print the vector directory the gates read
    print(f"vectors: {run_vectors.DEFAULT_DIR}  (DAMAGE_VECTORS={os.environ.get('DAMAGE_VECTORS', '')!r})", flush=True)
    if wrap: print(f"each gate script runs under: {' '.join(wrap)}", flush=True)
    results = []                                            # one row per mutant run
    with tempfile.TemporaryDirectory(prefix="cfw-mutate-", dir=a.tmp) as td:
        work = pathlib.Path(td) / "repo"
        for sub in ("patches", "host", "tools"):
            shutil.copytree(ROOT / sub, work / sub, ignore=shutil.ignore_patterns("__pycache__"))
        # the base image and the vectors are read from the real tree by absolute path
        for f in ROOT.glob("*.bin"):
            (work / f.name).symlink_to(f.resolve())
        pristine = {n: (work / "patches" / n).read_text() for n in SOURCES}

        # the base: every gate this run uses passes on the unmutated copy
        hit, note = run_gates(work, a.budget, wrap)
        print(f"base (unmutated copy): {'every host gate passes' if hit is False else verdict(hit) + ' ' + note}", flush=True)
        if hit is not False:
            print("the unmutated copy does not pass the host gates: a sweep over it would measure nothing; stopped")
            return 2
        if any(x["arm"] for x in extra):
            mh, mnote = run_masked(work)
            print(f"base (unmutated copy): verify.py step 8 {'passes' if mh is False else verdict(mh) + ' ' + mnote}", flush=True)
            if mh is not False:
                print("step 8 does not pass on the unmutated copy: stopped")
                return 2

        def record(kind, ident, name, line, form, hit, note, extra_row=None):
            row = {"kind": kind, "id": ident, "file": name, "line": line, "form": form, "verdict": verdict(hit), "note": note}
            if extra_row: row.update(extra_row)
            results.append(row)
            return row

        total = len(found) + len(extra)
        for k, (kind, name, i, text) in enumerate(found, 1):
            lines = pristine[name].splitlines(keepends=True)
            mt = pattern(kind).match(lines[i].rstrip("\n"))
            cond, (c0, c1) = mt.group("cond"), mt.span("cond")    # C3 X3: by its place (a `for` header may hold the text)
            forms = [("0", "")] + ([(f"({cond}) && 0", "call kept")] if CALL.search(cond) else [])
            for replacement, label in forms:
                src = list(lines)
                src[i] = lines[i][:c0] + replacement + lines[i][c1:]
                try:
                    (work / "patches" / name).write_text("".join(src))
                    hit, note = run_gates(work, a.budget, wrap)
                finally:
                    (work / "patches" / name).write_text(pristine[name])   # always restore
                mark = verdict(hit)
                record(kind, f"{name}:{i + 1}", name, i + 1, label or "zero", hit, note, {"text": text})
                if not label:
                    print(f"  [{k:3d}/{total}] {mark:10s} {kind:5s} {name}:{i + 1}  {text[:80]}"
                          + (f"   ({note})" if note else ""), flush=True)
                else:
                    print(f"  {'':9s} {label}: {mark}" + (f"   ({note})" if note else ""), flush=True)

        for k, x in enumerate(extra, len(found) + 1):
            name = x["file"]
            try:
                (work / "patches" / name).write_text(apply_edits(pristine[name], x))
                hit, note = run_gates(work, a.budget, wrap)
                mh, mnote = run_masked(work) if x["arm"] else (None, "")
            finally:
                (work / "patches" / name).write_text(pristine[name])       # always restore
            # an entry marked `arm` is caught when either the host gates or step 8 react; both verdicts are kept
            both = True if (hit is True or mh is True) else hit
            row = record("extra", x["id"], name, 0, "extra", both, note,
                         {"removes": x["removes"], "catch": x["catch"], "host": verdict(hit)})
            print(f"  [{k:3d}/{total}] {verdict(both):10s} extra {name}  {x['id']}"
                  + (f"   (host gates: {verdict(hit)})" if x["arm"] else "") + (f"   ({note})" if note else ""), flush=True)
            if x["arm"]:
                row["step8"] = verdict(mh)
                row["step8_note"] = mnote
                print(f"  {'':9s} verify.py step 8: {verdict(mh)}" + (f"   ({mnote})" if mnote else ""), flush=True)

    # ---- the summary --------------------------------------------------------------------------------
    print("\nby source file (every mutant run; `zero` = the condition replaced by 0, `kept` = the call kept):")
    print(f"  {'file':18s} {'kind':6s} {'form':6s} {'run':>4s} {'caught':>7s} {'NOT':>5s} {'hung':>5s} {'away':>5s} {'build?':>7s}")
    for name in SOURCES:
        for kind in ("guard", "check", "extra"):
            for form in ("zero", "call kept", "extra"):
                rows = [r for r in results if r["file"] == name and r["kind"] == kind and r["form"] == form]
                if not rows: continue
                n = lambda v: sum(1 for r in rows if r["verdict"] == v)
                print(f"  {name:18s} {kind:6s} {form[:6]:6s} {len(rows):4d} {n('caught'):7d} {n('NOT CAUGHT'):5d} "
                      f"{n('HUNG'):5d} {n('RAN AWAY'):5d} {n('BUILD?'):7d}")
    n = lambda v, rows: sum(1 for r in rows if r["verdict"] == v)
    primary = [r for r in results if r["form"] in ("zero", "extra")]
    kept = [r for r in results if r["form"] == "call kept"]
    print(f"\n{len(primary)} site(s) and entries: {n('caught', primary)} caught, {n('NOT CAUGHT', primary)} NOT caught"
          + (f", {n('BUILD?', primary)} did not build" if n('BUILD?', primary) else "")
          + (f", {n('HUNG', primary)} left the harness not returning" if n('HUNG', primary) else "")
          + (f", {n('RAN AWAY', primary)} ran away" if n('RAN AWAY', primary) else ""))
    if kept:
        print(f"with the call kept (`if ((COND) && 0)`, {len(kept)} site(s) whose condition makes a call): "
              f"{n('caught', kept)} caught, {n('NOT CAUGHT', kept)} NOT caught"
              + (f", {n('BUILD?', kept)} did not build" if n('BUILD?', kept) else "")
              + (f", {n('HUNG', kept)} left the harness not returning" if n('HUNG', kept) else "")
              + (f", {n('RAN AWAY', kept)} ran away" if n('RAN AWAY', kept) else ""))
    arm = [r for r in results if "step8" in r]
    if arm:
        print(f"verify.py step 8 on the {len(arm)} entr{'y' if len(arm) == 1 else 'ies'} marked for it: "
              + ", ".join(f"{r['id']} {r['step8']}" for r in arm))
    for v, label in (("HUNG", "the harness did not return without these"), ("RAN AWAY", "these ran away (--wrap ended them)"),
                     ("BUILD?", "these did not build"), ("NOT CAUGHT", "no gate reacts to these")):
        rows = [r for r in results if r["verdict"] == v]
        if rows:
            print(f"\n{label}:")
            for r in rows:
                what = r.get("text", r.get("removes", ""))
                print(f"  {r['id']}" + (f" ({r['form']})" if r["form"] == "call kept" else "") + f"  {what[:100]}")
    if a.json:
        pathlib.Path(a.json).write_text(json.dumps(results, indent=1) + "\n")
        print(f"\nevery verdict: {a.json}")
    skipped = [r["id"] for r in results if r["verdict"] == "BUILD?" or r.get("step8") == "BUILD?"]
    if skipped:
        print(f"\n{len(skipped)} mutant(s) did not build ({', '.join(skipped)}): not a clean run (exit 3)")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
