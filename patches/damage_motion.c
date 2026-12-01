#include "cfw_context.h"

/*
 * Damage motion programs — Damage FIRMWARE.md §5 (C1).
 *
 * Context: this repo is the Damage build of the G2 custom firmware for Adam's own glasses
 * (../DAMAGE.md): the published patch method, one appended code block and a short list of
 * redirected call sites. This file holds the motion engine of the contract's §5: instances of
 * short programs (in the texture cache) whose steps the display task draws into the framebuffer
 * over the copied shadow. Display-rendering work; nothing runs unless the phone arms ENGINE.
 *
 * Built so far: F1 the engine's busy word, its release points and the two hooks the cache writes
 * call; F2a mode 26 itself — the record walk and its validator (§5.5's order), PLAY / RETARGET / CLOSE,
 * the `self` captures into the cache, END written into the shadow and its CRC, close-on-meet, the
 * ui_task's notify captures and their send, a live mode 6's closes — and the paint every step uses;
 * F2b the engine's clock: the thread and its plan (a pure function), the gate try and the queue put,
 * the copy hook's draw on its three paths (damage_engine_present), the owed notifies the refresh hook
 * sends, and telemetry 30-34 (damage_ext.c).
 *
 * ---- The busy word (§5.11 row 3) ---------------------------------------------------------------
 * The display gate does not exclude the copy hook (the type-6 recovery redraw runs it with nobody
 * holding the gate, §5.2), so the hook and the ui_task claim this word before they write or read
 * what the hook reads — the instance table, the cache pointer, cache bytes an open instance reads:
 *   - a claim is ONE compare-exchange IDLE -> ACTIVE (an exchange would overwrite PENDING);
 *   - the let-down is a compare-exchange ACTIVE -> IDLE; when it fails the word reads PENDING (a
 *     release point landed while it was held) and the holder settles while it still holds the word:
 *     it ends every instance and, if a release point recorded that the cache goes, takes the cache
 *     pointer — then sets IDLE, then frees what it took (heap 13's lock is stock's unbounded wait,
 *     §5.11; never taken while the word is held);
 *   - a release point (FB_RELEASE and a fresh acquire on the settings task, a lapse noticed by
 *     cfw_fb_lease_active on whatever task calls it, mode 11 on the ui_task) decides inside ONE
 *     short section with interrupts masked to the RTOS level (BASEPRI 0x30, the value
 *     ulPortRaiseBASEPRI at 0x005FA0A4 sets): IDLE -> it ends every instance and, if it releases
 *     the cache, takes the pointer, then frees after the section; ACTIVE -> it records whether the
 *     cache goes and sets PENDING; PENDING -> it adds its record.
 * Both sections are one function, damage_engine_decide, which holds a test and writes and no call
 * (tools/verify.py disassembles it). C2 (FIRMWARE.md §6.3, §6.8): the same branch makes the binding table not
 * live and sets S to 0, two stores beside the instances' (the first mode 27 after it empties the table). The holder's settlement runs inside the same masked section
 * as a release point's decision: a release point that landed between the settlement's read of the
 * owed byte and its store of IDLE would otherwise record into a word that was about to go IDLE, and
 * its cache release would be owed to nobody (C1 build, F1: the contract's text names the steps and
 * their order but not whether they are masked; the call is in the build report).
 */

/* ulPortRaiseBASEPRI (FUN_005FA0A4, read at instruction level with research/fwread.py dis
 * 2026-11-15): `mrs r0, basepri; mov.w r1, #0x30; msr basepri, r1; dsb sy; isb sy; bx lr`, and its
 * restore vPortSetBASEPRI (FUN_005FA0BA): `msr basepri, r0; dsb sy; isb sy; bx lr`. The same
 * instructions inline, so the section holds no call. Nothing on the host: one thread, no interrupts. */
#define DMG_ENG_BASEPRI 0x30u

static inline __attribute__((always_inline)) uint32_t damage_mask_raise(void) {
#ifdef CFW_HOST
    return 0;
#else
    uint32_t old, v = DMG_ENG_BASEPRI;
    __asm__ volatile("mrs %0, basepri\n\tmsr basepri, %1\n\tdsb sy\n\tisb sy" : "=&r"(old) : "r"(v) : "memory");
    return old;
#endif
}

static inline __attribute__((always_inline)) void damage_mask_restore(uint32_t old) {
#ifdef CFW_HOST
    (void)old;
#else
    __asm__ volatile("msr basepri, %0\n\tdsb sy\n\tisb sy" : : "r"(old) : "memory");
#endif
}

/* C4 F3 (Damage FIRMWARE.md §8.6): one write of Pulse's schedule — the generation byte + 1 (odd), the fields, the byte + 1
 * (even). The byte is written with sequentially consistent atomics, as the busy word; the fields through volatile, after a
 * release fence, so no field store moves before the odd store or after the even one. The two writers are serialized by the
 * engine word (a PULSE's handling holds it; a release point's clear is made in damage_engine_decide's ending branch), so
 * two writes never interleave. Inline, with no call: decide's masked section holds none. With count 0 the other fields
 * are not written (no reader uses them then). */
static inline __attribute__((always_inline)) void damage_pulse_put(customCfwContext *ctx, uint32_t count, uint32_t t0,
                                                                   uint32_t period, uint32_t depth, uint32_t attack,
                                                                   uint32_t decay) {
    volatile customCfwContext *v = ctx;
    uint8_t g = __atomic_load_n(&ctx->pulse_gen, __ATOMIC_SEQ_CST);
    __atomic_store_n(&ctx->pulse_gen, (uint8_t)(g + 1u), __ATOMIC_SEQ_CST);          /* odd: a write is under way */
    __atomic_thread_fence(__ATOMIC_RELEASE);
    if (count != 0u) {
        v->pulse_t0 = t0; v->pulse_period = period; v->pulse_depth = (int8_t)depth;
        v->pulse_attack = (uint8_t)attack; v->pulse_decay = (uint16_t)decay;
    }
    v->pulse_count = (uint16_t)count;
    __atomic_store_n(&ctx->pulse_gen, (uint8_t)(g + 2u), __ATOMIC_SEQ_CST);          /* even: the write is whole */
}
static void damage_pulse_give(customCfwContext *ctx);

#define DMG_ENG_KEEP   0u    /* a release point that keeps the cache (CACHE_KEEP latched) */
#define DMG_ENG_CACHE  1u    /* a release point that releases the cache */
#define DMG_ENG_SETTLE 2u    /* the holder's settlement of a PENDING word */

static int damage_engine_claim(customCfwContext *ctx) {
    uint8_t seen = DMG_BUSY_IDLE;
    return __atomic_compare_exchange_n(&ctx->eng_busy, &seen, (uint8_t)DMG_BUSY_ACTIVE, 0,
                                       __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
}

/* The one masked section. Returns the cache block to free once the section has ended (0 = none). */
static __attribute__((noinline)) uint8_t *damage_engine_decide(customCfwContext *ctx, uint32_t op) {
    uint8_t *cache = 0;
    uint32_t saved = damage_mask_raise();
    uint8_t word = ctx->eng_busy;                        /* read once, inside the section */
    if (op == DMG_ENG_SETTLE || word == DMG_BUSY_IDLE) {
        uint32_t goes = op == DMG_ENG_CACHE || (op == DMG_ENG_SETTLE && ctx->eng_cache_owed);
        for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) ctx->eng_inst[i].state = DMG_INST_EMPTY;   /* every instance ends */
        ctx->bind_live = 0;                              /* C2 (FIRMWARE.md §6.3, §6.8): the table is not live, */
        ctx->bind_seq = 0;                               /* and S restarts — the stores beside the instances' */
        damage_pulse_put(ctx, 0u, 0u, 0u, 0u, 0u, 0u);   /* C4 F3 (§8.6): Pulse's schedule is cleared (count 0), beside them */
        if (goes) {
            cache = __atomic_exchange_n(&ctx->texture_cache, (uint8_t *)0, __ATOMIC_SEQ_CST);
            ctx->dmg_cache_bytes = 0;                    /* after the pointer is withdrawn (damage_draw.c) */
        }
        if (op == DMG_ENG_SETTLE) {
            ctx->eng_cache_owed = 0;
            ctx->eng_busy = DMG_BUSY_IDLE;
        }
    } else {
        if (op == DMG_ENG_CACHE) ctx->eng_cache_owed = 1;   /* held: the holder settles */
        ctx->eng_busy = DMG_BUSY_PENDING;
    }
    damage_mask_restore(saved);
    return cache;
}

static void damage_engine_letdown(customCfwContext *ctx) {
    uint8_t seen = DMG_BUSY_ACTIVE;
    if (__atomic_compare_exchange_n(&ctx->eng_busy, &seen, (uint8_t)DMG_BUSY_IDLE, 0,
                                    __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST))
        return;
    if (seen != DMG_BUSY_PENDING) return;                /* not held: nothing to let down */
    uint8_t *cache = damage_engine_decide(ctx, DMG_ENG_SETTLE);
    if (cache) cfw_heap13_free(cache);                   /* after IDLE: never while the word is held */
    damage_pulse_give(ctx);                              /* C4 F3 (§8.6): the settlement cleared Pulse's schedule */
}

/* Every lease release point and mode 11 (C1-decisions A.7): every instance ends, nothing is drawn
 * after, no notify is sent; the cache goes when `cache_goes` (texture_cache.c's old release, now
 * this). Two release points in a row free the cache once: the pointer is taken by one exchange. */
static void damage_engine_release_point(customCfwContext *ctx, int cache_goes) {
    if (ctx == 0) return;
    uint8_t *cache = damage_engine_decide(ctx, cache_goes ? DMG_ENG_CACHE : DMG_ENG_KEEP);
    if (cache) cfw_heap13_free(cache);
    damage_pulse_give(ctx);                              /* C4 F3 (§8.6): after the section (a held word's clear: its settlement) */
}


/* ==== F2a: mode 26, its records, its paint (Damage FIRMWARE.md §5.4-§5.6, §5.8; C1-decisions A) ====
 *
 *   [26][0] PLAY      slot u8 · period u8 · prog u16 (off4) · tag u16 · cap u16 (off4) · P0..P3 s16
 *   [26][1] RETARGET  slot u8 · P0..P3 s16
 *   [26][2] CLOSE     slot u8 (0xFF all)
 *
 * The high bit of the mode byte is ignored. A program record (§5.4), little-endian:
 *   header  version u8 = 1 · tracks u8 (1..8) · length u16 (the whole record; parsing ends exactly there)
 *   track   segments u8 (1..8) · backdrop u8 (0..15 · 0x20 self · 0xFF none) · perLens u8 (0/1) · 0 ·
 *           area rect (8) or pair (16), then its segments
 *   segment verb · steps · ease · kind · src u16 · xL · xR · y · dxL · dxR · dy (s16) · lvl0 · lvl1 · opt · 0 ·
 *           table u16 · h0 u16 · h1 u16 · anchor · 0 · pref0 · pref1   (32 B)
 *   table   n u8 · 0 · E[1..n] s16, E[n] = 4096
 * The check order is part of the contract (§5.5), with C1-decisions A.6 (no shadow first), A.9 (the
 * (5)/(12) split) and A.10 (no range on P0..P3 before substitution). Every guard below is one line of
 * the form tools/mutate.py matches; the caller lets the word down and captures the outcome-2 notify
 * from the reason the guard recorded. */
#define DMG_MOTION_PLAY        0u
#define DMG_MOTION_RETARGET    1u
#define DMG_MOTION_CLOSE       2u
#define DMG_MOTION_COMMIT      3u              /* C2, FIRMWARE.md §6.5: the phone agrees with a local fire */
#define DMG_MOTION_DISCARD     4u              /* C2: it does not */
#define DMG_MOTION_SETTLE      5u              /* C2: ends local pictures held longer than `age` */
#define DMG_MOTION_PLAY_AFTER  8u              /* C3 F5, FIRMWARE.md §7.7: an OWN PLAY timed after an owner's last step */
#define DMG_MOTION_PULSE       9u              /* C4 F3, FIRMWARE.md §8.6: the beat schedule the panel's brightness follows */
#define DMG_MOTION_ALL         0xFFu
#define DMG_MOTION_NO_LIST     0xFFu           /* DISCARD's and SETTLE's "no list" */
#define DMG_MOTION_FIELD       114u            /* notify field 114 DamageMotion (§5.8) */
#define DMG_MOTION_PLAY_LEN    18u
#define DMG_MOTION_RETARGET_LEN 11u
#define DMG_MOTION_CLOSE_LEN   3u
#define DMG_MOTION_COMMIT_LEN  18u
#define DMG_MOTION_DISCARD_LEN 8u
#define DMG_MOTION_SETTLE_LEN  10u
#define DMG_MOTION_PLAY_AFTER_LEN 17u           /* slot · period · prog u16 · tag u16 · after · P0..P3 (§7.7) */
#define DMG_MOTION_PULSE_LEN    16u           /* t0 s32 · period u32 · count u16 · depth s8 · attack u8 · decay u16 (§8.6) */
#define DMG_PERIOD_MIN         16u
#define DMG_PERIOD_MAX         128u
#define DMG_STEPS_MAX          255u
#define DMG_ENG_FLAG_BIT       1u              /* the engine thread's one event flag */
#define DMG_UI_REFUSAL         DMG_ENG_SLOTS   /* eng_ui[4]: the message's refusal */
#define DMG_VERB_WAIT    0u
#define DMG_VERB_FILL    1u
#define DMG_VERB_DRAW    2u
#define DMG_VERB_REVEAL  3u
#define DMG_EASE_LINEAR  0u
#define DMG_EASE_OUT     1u
#define DMG_EASE_TABLE   2u
#define DMG_SRC_RECORD   0u
#define DMG_SRC_SELF     2u
#define DMG_SRC_LEVEL    3u
#define DMG_BACK_SELF    0x20u
#define DMG_BACK_NONE    0xFFu
#define DMG_SEG_BYTES    32u
#define DMG_NO_CAPTURE   0xFFFFu
#define DMG_OPT_DRAW     0x30u                 /* DRAW: bit 4 transparent, bit 5 inverse (§5.4) */
#define DMG_OPT_REVEAL   0x07u                 /* REVEAL: bits 0-1 the edge, bit 2 slide */
#define DMG_ANCHOR_TOP    0u                   /* C2 (FIRMWARE.md §6.6): a scaled DRAW's anchor */
#define DMG_ANCHOR_CENTRE 1u
#define DMG_ANCHOR_BOTTOM 2u
/* C3 (FIRMWARE.md §7.2): version-2 records — an 8-B header (version 2 · tracks · length u16 · flags · 0 · 0 u16) and 40-B
 * segments (§5.4's 32 B, then w0 · w1 · aux0 · aux1 u16), three verbs, the source and the backdrop `new` */
#define DMG_VERB_PIECES  4u
#define DMG_VERB_SHRINK  5u
#define DMG_VERB_GLYPHS  6u
#define DMG_VERB_FLOW    7u                    /* AF1 (FIRMWARE.md §12.4): bit 14 */
#define DMG_VERB_BURN    8u                    /* ANIM AF2 (FIRMWARE.md §12.6): bit 16 */
#define DMG_VAC_NEW      0x10u                 /* AF1 (§12.2): the vacate's src low byte — `new` at rest */
#define DMG_VAC_ATT      0x11u                 /* `new` attached (FLOW kind 0, SHRINK) */
#define DMG_SHRINK_CARRY   0x01u               /* AF1 (§12.5): SHRINK's opt bit 0, the carry (bit 15) */
#define DMG_SHRINK_PROFILE 0x02u               /* opt bit 1, the row profile at aux0 (bit 15) */
#define DMG_PROFILE_N_MAX  128u                /* AF1 (§12.3): a line profile's n, 1..128, each entry 0..4095 */
#define DMG_PROFILE_P_MAX  4095u
#define DMG_SRC_NEW      4u                    /* DRAW, REVEAL (and PIECES layer new, F3): this lens's track area of the shadow */
#define DMG_BACK_NEW     0x21u
#define DMG_BACK_DECAY   0x22u                 /* ANIM AF2b (FIRMWARE.md §14.2): the decay backdrop, bit 20; its byte in the
                                                * track header's reserved byte */
#define DMG_PAINT_PRESERVE 2u                  /* damage_motion_paint's `record` bit 1: this present did not copy the shadow
                                                * into the framebuffer first (the preserve path, §14.2) */
#define DMG_SEG2_BYTES   40u
#define DMG_HEAD2_BYTES  8u
#define DMG_PROG_OWN     0x01u                 /* flags bit 0: the program owns its area (§7.3) */
#define DMG_PROG_LAND    0x02u                 /* flags bit 1: its last step copies the shadow in (needs OWN) */
#define DMG_PROG_READS   0x80u                 /* the instance's own mark in its copy of the flags (the record's bit 7 is
                                                * 5): an OWN program that reads the shadow — LAND, a `new` source or
                                                * backdrop (the hook's guard when no pointer is published) */
/* who walks a program (§7.2's rules differ by it), and the EFFECTS value the message or fire read once */
#define DMG_WALK_NAMES   1u                    /* the records and tables the segments name (every walk but a SET's) */
#define DMG_WALK_OWN_OK  2u                    /* a PLAY or a PLAY-AFTER: an OWN program may run */
#define DMG_WALK_EFFECTS 4u                    /* EFFECTS was armed: a version-2 record may be walked */
#define DMG_WALK_KEEP    8u                    /* C3 F2: the walk that opens a fast instance keeps each record segment's
                                                * start in the candidate row (a PLAY, a fire) */
#define DMG_KEEP_CAND    DMG_ENG_SLOTS          /* eng_start's candidate row */

/* CMSIS-RTOS2 wrappers (Damage FIRMWARE.md §5.2's table: shapes V, names I). The attribute offsets read
 * at instruction level 2026-11-15 (research/fwread.py dis): osThreadNew FUN_004490E2 reads attr +0x00 the
 * name, +0x04 attr_bits (bit 0 set -> returns 0), +0x08 cb_mem, +0x0C cb_size (>= 0x70 for the static
 * path), +0x10 stack_mem, +0x14 stack_size in bytes (passed on >> 2, words), +0x18 priority (1..0x38;
 * 0 takes 0x18) — and the static path (all four non-zero) calls FUN_00454820; the ui_task's own attr at
 * 0x0075378C reads name, 0, 0, 0, 0, 0xC000, 0x2C there. osEventFlagsNew FUN_00449590 reads +0x08 cb_mem,
 * +0x0C cb_size (>= 0x20 for the static path, FUN_0047EB94). Set FUN_004495E4, Wait FUN_0044969C (the
 * fourth argument the wait in OS ticks). */
typedef uint32_t (*dmg_thread_new_fn)(void (*fn)(void *), void *arg, const uint32_t *attr);
typedef uint32_t (*dmg_flags_new_fn)(const uint32_t *attr);
typedef uint32_t (*dmg_flags_set_fn)(uint32_t id, uint32_t flags);
typedef uint32_t (*dmg_flags_wait_fn)(uint32_t id, uint32_t flags, uint32_t options, uint32_t ticks);
#define DMG_OS_THREAD_NEW ((dmg_thread_new_fn)0x004490E3u)   /* FUN_004490E2 osThreadNew */
#define DMG_OS_FLAGS_NEW  ((dmg_flags_new_fn)0x00449591u)    /* FUN_00449590 osEventFlagsNew */
#define DMG_OS_FLAGS_SET  ((dmg_flags_set_fn)0x004495E5u)    /* FUN_004495E4 osEventFlagsSet */
#define DMG_OS_FLAGS_WAIT ((dmg_flags_wait_fn)0x0044969Du)   /* FUN_0044969C osEventFlagsWait */
#define DMG_OS_WAIT_FOREVER 0xFFFFFFFFu
#define DMG_ENG_PRIORITY  44u                  /* §5.2: the ui_task's priority */
#define DMG_ENG_STACK     2048u

static const char damage_engine_name[] = "dmg_engine";

/* C4 F3 (§8.6): the wake a release point gives after its masked section, and a holder's settlement after its own, so the
 * engine thread evaluates the cleared schedule (the restore). With no thread there is no schedule to clear. From a task
 * the set does not go through a queue (§5.2, V). */
static void damage_pulse_give(customCfwContext *ctx) {
    if (ctx->eng_flags != 0u) DMG_OS_FLAGS_SET(ctx->eng_flags, DMG_ENG_FLAG_BIT);
}

/* The reads C1-decisions A.21 asks for, at instruction level with research/fwread.py dis (2026-11-15,
 * C1 F2b), each by the address it was read at:
 *   - the context block's alignment: cfw_malloc is FUN_00474CD2 malloc, which calls tlsf_malloc
 *     FUN_004D0722 (0x00474CEE), and that adjusts every request with ALIGN_SIZE 4 (`movs r1, #4` at
 *     0x004D0728 into FUN_004CFF42): the block, so eng_stack, is 4-aligned and not necessarily 8;
 *   - the stack inside it: xTaskCreateStatic FUN_00454820 (osThreadNew's static path, 0x00449180) hands
 *     stack_mem to prvInitialiseNewTask FUN_00454938, which fills depth*4 bytes with 0xA5 (0x0045494A ..
 *     0x00454950) and takes the top as (stack + depth*4 - 4) & ~7 (0x00454954 .. 0x0045495E), asserting
 *     the 8-alignment (0x00454960). The stack below is started 8-aligned inside its 8 spare bytes anyway,
 *     so the whole 2,048 B lies inside eng_stack and none of it is lost to the round-down; the name is
 *     copied into the control block (0x0045497E .. 0x00454996, up to 32 bytes);
 *   - osThreadNew FUN_004490E2's attribute offsets (F2a's read, checked again): +0x00 name (0x0044910E),
 *     +0x18 priority (0x00449116; 0 takes 0x18, >= 0x39 returns 0 at 0x00449122), +0x04 attr_bits bit 0
 *     returns 0 (0x00449126), +0x14 stack_size in bytes, passed on >> 2 (0x00449130 .. 0x00449138), +0x08
 *     cb_mem (0x0044913A), +0x0C cb_size >= 0x70 (0x00449140), +0x10 stack_mem (0x00449146);
 *   - osEventFlagsWait FUN_0044969C: r3, the fourth argument, is kept in r4 (0x004496A4) and passed as
 *     xEventGroupWaitBits' wait in ticks (`str r4, [sp]` 0x004496E2, the call at 0x004496E8); options bit 0
 *     clear is wait-any, bit 1 clear clears the bits on exit (0x004496CE .. 0x004496E0); with no bit set
 *     at the end it returns -2 when the wait was not 0 (0x004496FC / 0x00449710), the bits otherwise. A
 *     null id or a flag above bit 23 returns -4 at once (0x004496A6 .. 0x004496B0);
 *   - osEventFlagsSet FUN_004495E4 from a task (FUN_0044900E returns 0 there, 0x004495FA): xEventGroupSetBits
 *     FUN_0047ED76 directly (0x00449638), no queue; only the ISR form posts through the timer task's queue
 *     (FUN_0047EE4A at 0x0044960C);
 *   - the gate try FUN_00441C44 (xQueueSemaphoreTake): with the handle non-null (a null one raises BASEPRI and
 *     stops at 0x00441C52 .. 0x00441C5E) and a semaphore's count at +0x38 above 0 it takes one and returns 1
 *     (0x00441D3C .. 0x00441D66); with the count 0 and a wait of 0 it returns 0 at once (0x00441CB0 ..
 *     0x00441CB4, 0x00441D6A .. 0x00441D6E). The handle is the word at 0x200746BC, which the gate's only
 *     literal names (0x0047390C; FUN_0047381E loads it at 0x00473820 / 0x00473822, the creation stores it at
 *     0x004738B6); the give FUN_0047386A sends with a wait of 0 from a task (0x0047389A .. 0x004738A2). */
static uint32_t damage_engine_wake(customCfwContext *ctx);

/* The engine thread (§5.2): its own tick, no osTimer. Each iteration plans from every drawing instance's
 * t0, P, T and d, tries the gate and queues one engine refresh when a step is due, then waits on its own
 * flag for the planned w. The wait is pacing — its expiry is the scheduled step and gives up on nothing; a
 * set (a PLAY or RETARGET) ends it early and the thread plans again. The result is not read: -2 (the
 * expiry) and the bits (a set) both mean "plan again", and -4 cannot happen (the flags exist before the
 * thread, and bit 0 is below bit 24). The only timed wait in the engine. */
static void damage_engine_thread(void *arg) {
    customCfwContext *ctx = (customCfwContext *)arg;
    for (;;) {
        uint32_t w = damage_engine_wake(ctx);
        (void)DMG_OS_FLAGS_WAIT(ctx->eng_flags, DMG_ENG_FLAG_BIT, 0u, w);
    }
}

/* The thread and its flags at first use, flags first, both from static memory in the context (§5.2).
 * 0 when a handle is still null: that PLAY is refused (11) and the next one tries again. */
static int damage_engine_start(customCfwContext *ctx) {
    if (ctx->eng_flags == 0) {
        uint32_t fa[4] = {0u, 0u, (uint32_t)(uintptr_t)ctx->eng_flags_cb, (uint32_t)sizeof ctx->eng_flags_cb};
        ctx->eng_flags = DMG_OS_FLAGS_NEW(fa);
        if (ctx->eng_flags == 0) return 0;
    }
    if (ctx->eng_thread == 0) {
        uint32_t stack = ((uint32_t)(uintptr_t)ctx->eng_stack + 7u) & ~7u;   /* 8-aligned inside its 8 spare bytes */
        uint32_t ta[9] = {(uint32_t)(uintptr_t)damage_engine_name, 0u, (uint32_t)(uintptr_t)ctx->eng_thread_cb,
                          (uint32_t)sizeof ctx->eng_thread_cb, stack, DMG_ENG_STACK, DMG_ENG_PRIORITY, 0u, 0u};
        ctx->eng_thread = DMG_OS_THREAD_NEW(damage_engine_thread, ctx, ta);
        if (ctx->eng_thread == 0) return 0;
    }
    return 1;
}

/* ---- small helpers (no library calls: the build is freestanding) ---------------------------------- */

static void damage_motion_copy(void *dst, const void *src, uint32_t n) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    for (uint32_t i = 0; i < n; i++) d[i] = s[i];
}

/* Two byte ranges [a0, a1) and [b0, b1) meet when both are non-empty and they overlap. */
static int damage_ranges_meet(uint32_t a0, uint32_t a1, uint32_t b0, uint32_t b1) {
    return a0 < a1 && b0 < b1 && a0 < b1 && b0 < a1;
}

static uint32_t damage_lens(void) { return FW_SIDE() == 2 ? 0u : 1u; }   /* 0 LEFT, 1 RIGHT */

/* ---- the notify (§5.8; C1-decisions A.2) -------------------------------------------------------- */

#define DMG_MOTION_BODY_MAX 48u   /* 11 tags of 1 B + varints: seq 5, slot 1, tag 3, outcome 1, ordinal 5,
                                   * drawn 2, folded 2, CRC 5, µs 5, reason 1, uptime 5 = 46 */
_Static_assert(DMG_MOTION_BODY_MAX + DMG_PACKAGE_OVERHEAD <= sizeof(((customCfwContext *)0)->eng_ui_buf),
               "a notify-114 package must fit the ui_task's buffer");
_Static_assert(DMG_MOTION_BODY_MAX + DMG_PACKAGE_OVERHEAD <= sizeof(((customCfwContext *)0)->eng_hook_buf),
               "a notify-114 package must fit the display task's buffer");

/* Outcomes 0/1 carry fields 1-11; outcome 2 carries 1, 2 and 3 when the message held them, 4, 10, 11. */
static unsigned damage_motion_encode(const damage_motion_note *n, unsigned char *b) {
    unsigned k = damage_put_varint_field(b, 1, n->seq);
    if (n->has & 1u) k += damage_put_varint_field(b + k, 2, n->slot);
    if (n->has & 2u) k += damage_put_varint_field(b + k, 3, n->tag);
    k += damage_put_varint_field(b + k, 4, n->outcome);
    if (n->outcome != 2u) {
        k += damage_put_varint_field(b + k, 5, n->ordinal);
        k += damage_put_varint_field(b + k, 6, n->drawn);
        k += damage_put_varint_field(b + k, 7, n->folded);
        k += damage_put_varint_field(b + k, 8, n->crc);
        k += damage_put_varint_field(b + k, 9, n->us);
    }
    k += damage_put_varint_field(b + k, 10, n->reason);
    k += damage_put_varint_field(b + k, 11, n->uptime);
    return k;
}

/* One body through the stock sender, from RIGHT only (damage_send_package). The sender copies before it
 * returns, so one buffer per task serves every body in turn. */
static void damage_motion_send(unsigned char *buf, unsigned capacity, const damage_motion_note *n) {
    unsigned char body[DMG_MOTION_BODY_MAX];
    unsigned len = damage_motion_encode(n, body);
    damage_send_package(buf, capacity, DMG_MOTION_FIELD, body, len);
}

/* A drawing instance closed before its last step (outcome 1): one capture per slot, a later one in the
 * same message replacing it (a sequence gap, as the hook's owed record). The sequence is taken here. */
static void damage_motion_note_close(customCfwContext *ctx, uint32_t slot, const damage_instance *in) {
    damage_motion_note *n = &ctx->eng_ui[slot];
    n->seq = __atomic_add_fetch(&ctx->eng_seq, 1u, __ATOMIC_SEQ_CST);
    n->slot = (uint8_t)slot; n->tag = in->tag; n->outcome = 1u; n->ordinal = in->ordinal;
    n->drawn = in->drawn; n->folded = in->folded; n->crc = in->end_crc; n->us = in->step_us_max;
    n->reason = 0u; n->uptime = FW_MS_TICK; n->has = 3u;
    ctx->eng_ui_mask |= (uint8_t)(1u << slot);
}

/* A mode-26 message refused (outcome 2), with the reason damage_refuse just recorded. The slot and the
 * tag go in when the message held them: a slot byte for the six subs, a tag for a PLAY long enough, and (C2)
 * for a COMMIT its S, the tag of the instance it names (§6.5: its outcome-3 body's field 3); an unknown sub
 * (6..255) carries no slot. DISCARD's and SETTLE's S is a bound, not one instance's tag: no field 3. */
static void damage_motion_refused(customCfwContext *ctx, const uint8_t *src, uint32_t srclen) {
    if (ctx == 0 || src == 0) return;
    damage_motion_note *n = &ctx->eng_ui[DMG_UI_REFUSAL];
    uint32_t sub = srclen >= 2u ? src[1] : 0xFFu;
    n->seq = __atomic_add_fetch(&ctx->eng_seq, 1u, __ATOMIC_SEQ_CST);
    n->outcome = 2u; n->reason = ctx->dmg_ref_reason; n->uptime = FW_MS_TICK;
    n->has = 0u; n->slot = 0u; n->tag = 0u;
    n->ordinal = 0u; n->drawn = 0u; n->folded = 0u; n->crc = 0u; n->us = 0u;
    if (srclen >= 3u && (sub <= DMG_MOTION_SETTLE || sub == DMG_MOTION_PLAY_AFTER)) { n->has |= 1u; n->slot = src[2]; }
    /* C3 F5 (§7.7): a PLAY-AFTER's tag sits where a PLAY's does (bytes 6-7): field 3 whenever the message holds it */
    if (srclen >= 8u && (sub == DMG_MOTION_PLAY || sub == DMG_MOTION_PLAY_AFTER)) { n->has |= 2u; n->tag = (uint16_t)rd16(src + 6); }
    if (srclen >= 5u && sub == DMG_MOTION_COMMIT) { n->has |= 2u; n->tag = (uint16_t)rd16(src + 3); }
    ctx->eng_ui_mask |= (uint8_t)(1u << DMG_UI_REFUSAL);
}

/* The ui_task's captures, at the end of image_worker — after the present is queued or the gate given
 * back, outside the engine word: the closes in slot order, then (C2) the COMMITs' outcome-3 bodies in slot
 * order, then the refusal (A.2). */
static void damage_motion_send_ui(customCfwContext *ctx) {
    if (ctx == 0) return;
    uint8_t mask = ctx->eng_ui_mask, commits = ctx->eng_commit_mask;
    ctx->eng_ui_mask = 0;
    ctx->eng_commit_mask = 0;
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++)
        if (mask & (1u << i)) damage_motion_send(ctx->eng_ui_buf, sizeof ctx->eng_ui_buf, &ctx->eng_ui[i]);
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++)
        if (commits & (1u << i)) damage_motion_send(ctx->eng_ui_buf, sizeof ctx->eng_ui_buf, &ctx->eng_commit[i]);
    if (mask & (1u << DMG_UI_REFUSAL))
        damage_motion_send(ctx->eng_ui_buf, sizeof ctx->eng_ui_buf, &ctx->eng_ui[DMG_UI_REFUSAL]);
}

/* ---- closes (§5.6), under the word -------------------------------------------------------------- */

/* Empty a slot. A drawing instance's notify says outcome 1; a done one sends none. The panel may hold
 * its steps outside any hinted rows, so the next present goes whole ("shows the shadow ... whole"). */
static void damage_motion_close(customCfwContext *ctx, uint32_t slot) {
    damage_instance *in = &ctx->eng_inst[slot];
    uint8_t st = in->state;
    if (st == DMG_INST_EMPTY) return;
    if (st == DMG_INST_DRAWING) damage_motion_note_close(ctx, slot, in);
    in->state = DMG_INST_EMPTY;
    in->owns = 0;                                        /* C3 (§7.3): every close ends the mark (EMPTY already does) */
    ctx->dmg_panel_stale = 1;
}

/* A cache write (modes 12, 19, 25) whose entry [lo, hi) meets an open instance's read ranges — its
 * first (program, records, tables) or its capture range — closes that instance first (§5.6). */
static void damage_motion_close_meeting_range(customCfwContext *ctx, uint32_t lo, uint32_t hi) {
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
        damage_instance *in = &ctx->eng_inst[i];
        if (in->state == DMG_INST_EMPTY) continue;
        if (damage_ranges_meet(lo, hi, in->first_lo, in->first_hi) || damage_ranges_meet(lo, hi, in->cap_lo, in->cap_hi))
            damage_motion_close(ctx, i);
    }
}

/* A live keyframe (mode 6) closes every instance once its length and no-shadow checks passed, before
 * the inflate, decided from the bytes alone; a self-test step's mode 6 closes nothing (A.8). Returns -1
 * when the word could not be claimed (refused, 14: cannot happen on the glasses, as for the cache writes). */
static int damage_motion_keyframe(const uint8_t *src) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (ctx == 0 || ctx->dmg_st_active) return 0;
    uint32_t open = 0;
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) open |= ctx->eng_inst[i].state;   /* only this task opens one */
    if (open == 0) return 0;
    if (!damage_engine_claim(ctx)) { damage_refuse(src, DMG_REF_BUSY); return -1; }
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) damage_motion_close(ctx, i);
    damage_engine_letdown(ctx);
    return 0;
}

/* ---- a segment, decoded with its parameters substituted (§5.4): damage_seg, cfw_context.h ------------------------------ */

/* Substitution first: pref bit 7 = used, bits 0-1 the parameter, bits 2-6 the field (0 src · 1 xL · 2 xR ·
 * 3 xL and xR · 4 y · 5 dxL · 6 dxR · 7 dxL and dxR · 8 dy · 9 lvl0 · 10 lvl1 · 11 h0 · 12 h1 · 13 steps;
 * C3, a version-2 segment: 14 w0 · 15 w1 · 16 aux0 · 17 aux1, each taking the whole value); u8 fields take the low
 * byte; pref0 then pref1. A field past 13 (version 1) or 17 (version 2) is malformed (`bad`, 5). A track that is
 * not per lens uses xL / dxL on both lenses. */
static void damage_motion_seg(const uint8_t *s, const int16_t *P, uint32_t perlens, uint32_t v2, damage_seg *g) {
    g->verb = s[0]; g->steps = s[1]; g->ease = s[2]; g->kind = s[3];
    g->src = (uint16_t)rd16(s + 4);
    g->x[0] = (int16_t)rd16(s + 6); g->x[1] = (int16_t)rd16(s + 8); g->y = (int16_t)rd16(s + 10);
    g->dx[0] = (int16_t)rd16(s + 12); g->dx[1] = (int16_t)rd16(s + 14); g->dy = (int16_t)rd16(s + 16);
    g->lvl0 = s[18]; g->lvl1 = s[19]; g->opt = s[20]; g->z0 = s[21];
    g->table = (uint16_t)rd16(s + 22); g->h0 = (uint16_t)rd16(s + 24); g->h1 = (uint16_t)rd16(s + 26);
    g->anchor = s[28]; g->z1 = s[29]; g->bad = 0;
    g->w0 = 0; g->w1 = 0; g->aux0 = 0; g->aux1 = 0;
    if (v2) { g->w0 = (uint16_t)rd16(s + 32); g->w1 = (uint16_t)rd16(s + 34); g->aux0 = (uint16_t)rd16(s + 36); g->aux1 = (uint16_t)rd16(s + 38); }
    for (uint32_t i = 0; i < 2u; i++) {
        uint8_t pref = s[30 + i];
        if (!(pref & 0x80u)) continue;
        int32_t v = P[pref & 3u];
        switch ((pref >> 2) & 0x1fu) {
        case 0:  g->src = (uint16_t)v; break;
        case 1:  g->x[0] = v; break;
        case 2:  g->x[1] = v; break;
        case 3:  g->x[0] = v; g->x[1] = v; break;
        case 4:  g->y = v; break;
        case 5:  g->dx[0] = v; break;
        case 6:  g->dx[1] = v; break;
        case 7:  g->dx[0] = v; g->dx[1] = v; break;
        case 8:  g->dy = v; break;
        case 9:  g->lvl0 = (uint8_t)v; break;
        case 10: g->lvl1 = (uint8_t)v; break;
        case 11: g->h0 = (uint16_t)v; break;
        case 12: g->h1 = (uint16_t)v; break;
        case 13: g->steps = (uint8_t)v; break;
        case 14: if (v2) g->w0 = (uint16_t)v; else g->bad = 1; break;
        case 15: if (v2) g->w1 = (uint16_t)v; else g->bad = 1; break;
        case 16: if (v2) g->aux0 = (uint16_t)v; else g->bad = 1; break;
        case 17: if (v2) g->aux1 = (uint16_t)v; else g->bad = 1; break;
        default: g->bad = 1; break;
        }
    }
    if (!perlens) { g->x[1] = g->x[0]; g->dx[1] = g->dx[0]; }
}

/* A segment's steps after substitution, without decoding the rest (the paint's search). */
static uint32_t damage_motion_seg_steps(const uint8_t *s, const int16_t *P) {
    uint32_t steps = s[1];
    for (uint32_t i = 0; i < 2u; i++) {
        uint8_t pref = s[30 + i];
        if ((pref & 0x80u) && ((pref >> 2) & 0x1fu) == 13u) steps = (uint8_t)P[pref & 3u];
    }
    return steps;
}

/* E[j] (§5.4): E[0] = 0; linear 4096·j / n; ease-out 4096 - 4096·(n-j)² / n² (u32); a table's E[j]. */
static int32_t damage_motion_E(const uint8_t *cache, const damage_seg *g, uint32_t j) {
    uint32_t n = g->steps;
    if (j == 0u || n == 0u) return 0;
    if (j > n) j = n;
    if (g->ease == DMG_EASE_LINEAR) return (int32_t)((4096u * j) / n);
    if (g->ease == DMG_EASE_OUT) { uint32_t r = n - j; return (int32_t)(4096u - (4096u * r * r) / (n * n)); }
    const uint8_t *tb = cache + (uint32_t)g->table * 4u;
    if (j > tb[0]) j = tb[0];                 /* C3: a staggered PIECES' table holds n' = steps - stagger entries (§7.4): its
                                               * E[n'] = 4096 stands for every later step; never past the table (equal to
                                               * C2's whenever the table's n is the segment's steps) */
    return (int32_t)(int16_t)rd16(tb + 2u + 2u * (j - 1u));
}

/* v0 + ((D·E + 2048) >> 12) on a signed 32-bit product (wrapping, as the contract's 32-bit arithmetic),
 * `>>` arithmetic, so v(n) = v0 + D exactly. */
static int32_t damage_motion_ease(int32_t v0, int32_t D, int32_t E) {
    return v0 + ((int32_t)((uint32_t)D * (uint32_t)E + 2048u) >> 12);
}

/* ---- the record walk and the checks of §5.5 ----------------------------------------------------- */

static const uint8_t *damage_motion_prog(customCfwContext *ctx, const damage_instance *in) {
    return ctx->texture_cache + (uint32_t)in->prog4 * 4u;
}

/* C3 (§7.2): a segment's size in the instance's record (32 B version 1, 40 B version 2), and segment s of track tr */
static uint32_t damage_motion_segb(const damage_instance *in) { return in->version == 2u ? DMG_SEG2_BYTES : DMG_SEG_BYTES; }
static const uint8_t *damage_motion_segp(customCfwContext *ctx, const damage_instance *in, const damage_track *tr, uint32_t s) {
    return damage_motion_prog(ctx, in) + tr->seg_off + s * damage_motion_segb(in);
}

/* C3 (§6.6, §7.2): the anchor — version 1: a DRAW's 0..2, any other verb's 0; version 2: a DRAW's (and SHRINK's) bits 0-1
 * (vertical) and 2-3 (horizontal) each 0..2, bits 4-7 zero; any other verb's 0. Each 5 at the walk. */
static int damage_motion_anchor_ok(const damage_seg *g, uint32_t v2) {
    if (g->verb != DMG_VERB_DRAW && !(v2 && g->verb == DMG_VERB_SHRINK)) return g->anchor == 0u;
    if (!v2) return g->anchor <= DMG_ANCHOR_BOTTOM;
    return (g->anchor & 3u) != 3u && ((g->anchor >> 2) & 3u) != 3u && (g->anchor >> 4) == 0u;
}

/* C3 (§7.2): a version-2 segment's further rules at the walk (5), after the rules version 1 shares (verb, ease, reserved
 * bytes, anchor, opt bits, kinds): w0, w1, aux0 and aux1 0 on every verb that does not use them (§5.4's "a field a verb
 * does not use is ignored" stands for the 32 B of verbs 0-3); a DRAW of `self` or `new` has no source window; the
 * context rules — `self` never in an OWN program, `new` only in one. Every check is one line. */
static int damage_motion_seg2_ok(const damage_seg *g, uint32_t pflags) {
    uint32_t own = pflags & DMG_PROG_OWN, src = g->verb == DMG_VERB_DRAW || g->verb == DMG_VERB_REVEAL || g->verb == DMG_VERB_PIECES;
    uint32_t inplace = (g->verb == DMG_VERB_PIECES && g->kind == DMG_SRC_RECORD) || g->verb == DMG_VERB_SHRINK;   /* FLOW: below */
    /* C3 F4 (§7.2's table, §7.6): GLYPHS — kind 0 CELLS or 1 RAIN, h1, w0, w1 and aux1 0, RAIN's aux0 0, opt bit 7 only.
     * C4 (§8.4): kind 2 ROWS on this bit-12 build — w0 and w1 0; aux1 bits 0-5 m (1..32), bits 6-7 and 10-15 zero, bits
     * 8-9 the role (0 plain, 1 out, 2 in; 3 refused); h1 bits 0-7 N, bits 8-15 zero, the whole h1 0 with role 0; opt bit 3
     * `box` on ROWS with role 1 only (§8.5; on kinds 0 and 1 and with roles 0 and 2: 5). Each after substitution (§7.2): a
     * SET decides them with every parameter 0, so an aux1 from a parameter has m = 0 there (5). */
    if (g->verb == DMG_VERB_GLYPHS && g->kind > 2u) return 0;
    if (g->verb == DMG_VERB_GLYPHS && g->kind < 2u && (g->h1 | g->w0 | g->w1 | g->aux1) != 0u) return 0;
    if (g->verb == DMG_VERB_GLYPHS && g->kind == 1u && g->aux0 != 0u) return 0;
    if (g->verb == DMG_VERB_GLYPHS && (g->opt & ~0x88u) != 0u) return 0;                     /* opt bits 7 and 3 only */
    if (g->verb == DMG_VERB_GLYPHS && (g->opt & 0x08u) != 0u && (g->kind != 2u || (g->aux1 & 0x300u) != 0x100u)) return 0;
    if (g->verb == DMG_VERB_GLYPHS && g->kind == 2u && (g->w0 | g->w1) != 0u) return 0;
    if (g->verb == DMG_VERB_GLYPHS && g->kind == 2u && (g->h1 & 0xFF00u) != 0u) return 0;                 /* h1 bits 8-15 */
    if (g->verb == DMG_VERB_GLYPHS && g->kind == 2u && (g->aux1 & 0x300u) == 0u && g->h1 != 0u) return 0;   /* role 0: h1 0 */
    if (g->verb == DMG_VERB_GLYPHS && g->kind == 2u && (g->aux1 & 0xFCC0u) != 0u) return 0;          /* aux1's reserved bits */
    if (g->verb == DMG_VERB_GLYPHS && g->kind == 2u && ((g->aux1 & 63u) < 1u || (g->aux1 & 63u) > 32u)) return 0;   /* m */
    if (g->verb == DMG_VERB_GLYPHS && g->kind == 2u && (g->aux1 & 0x300u) == 0x300u) return 0;                      /* role 3 */
    if (g->verb <= DMG_VERB_REVEAL && g->verb != DMG_VERB_DRAW && (g->w0 | g->w1 | g->aux0 | g->aux1) != 0u) return 0;
    /* C3 F3 (§7.2's table, §7.4, §7.5): PIECES — kind 0 old or 4 new, h1 0, opt bits 4, 6, 7 only (layer old: not 4 or 6),
     * model 0..2, aux1 bits 2-7 zero; SHRINK — kind 0, opt 0, x, y, dx, dy, aux0, aux1 all 0. An in-place segment only in an
     * OWN program (PIECES kind 4 is `new`: the same, below). Each after substitution (§7.2). */
    if (g->verb == DMG_VERB_PIECES && g->kind != DMG_SRC_RECORD && g->kind != DMG_SRC_NEW) return 0;
    if (g->verb == DMG_VERB_PIECES && (g->h1 != 0u || (g->opt & ~0xD0u) != 0u)) return 0;
    if (g->verb == DMG_VERB_PIECES && g->kind == DMG_SRC_RECORD && (g->opt & 0x50u) != 0u) return 0;
    if (g->verb == DMG_VERB_PIECES && ((g->aux1 & 3u) == 3u || (g->aux1 & 0xFCu) != 0u)) return 0;
    /* AF1 (§12.5, §12.9's table): on this bit-15 build SHRINK takes opt bits 0 (the carry) and 1 (the row profile, at aux0;
     * aux0 0 without it) and dxL (the quiver; its range and dxR: the values, 12) */
    if (g->verb == DMG_VERB_SHRINK && (g->kind != 0u || (g->opt & ~(uint32_t)(DMG_SHRINK_CARRY | DMG_SHRINK_PROFILE)) != 0u)) return 0;
    if (g->verb == DMG_VERB_SHRINK && (g->x[0] | g->x[1] | g->y | g->dy | g->aux1) != 0) return 0;
    if (g->verb == DMG_VERB_SHRINK && !(g->opt & DMG_SHRINK_PROFILE) && g->aux0 != 0u) return 0;
    /* AF1 (§12.4): FLOW — kind 0 old or 4 new; kind, src, lvl0, lvl1, h1, w0, w1 and aux0 bit 0 (the axis) used, every
     * other field 0, no opt bit; only in an OWN program (either kind) */
    if (g->verb == DMG_VERB_FLOW && g->kind != DMG_SRC_RECORD && g->kind != DMG_SRC_NEW) return 0;
    if (g->verb == DMG_VERB_FLOW && (g->x[0] | g->x[1] | g->y | g->dx[0] | g->dx[1] | g->dy | g->h0 | g->aux1 | (g->aux0 & ~1u) | g->opt) != 0) return 0;
    if (g->verb == DMG_VERB_FLOW && !own) return 0;
    /* ANIM AF2 (§12.6, §12.9's table): BURN — kind 0; kind, src, y, dy, h0, h1, w0, w1, aux0 and aux1 used, every other field
     * 0 (x and dx on both lenses, lvl0, lvl1; the anchor by damage_motion_anchor_ok); opt bit 7 only; w1 bits 12-15 zero; only
     * in an OWN program */
    if (g->verb == DMG_VERB_BURN && g->kind != 0u) return 0;
    if (g->verb == DMG_VERB_BURN && (g->x[0] | g->x[1] | g->dx[0] | g->dx[1] | g->lvl0 | g->lvl1) != 0) return 0;
    if (g->verb == DMG_VERB_BURN && (g->opt & ~0x80u) != 0u) return 0;
    if (g->verb == DMG_VERB_BURN && (g->w1 & 0xF000u) != 0u) return 0;
    if (g->verb == DMG_VERB_BURN && !own) return 0;
    if (inplace && !own) return 0;                                         /* an in-place track only in an OWN program */
    if (g->verb == DMG_VERB_DRAW && g->kind != DMG_SRC_RECORD && (g->aux0 | g->aux1) != 0u) return 0;   /* §7.5: kinds 2 and 4 */
    if (src && g->kind == DMG_SRC_SELF && own) return 0;                   /* `self` never in an OWN program */
    if (src && g->kind == DMG_SRC_NEW && !own) return 0;                   /* `new` only in one */
    return 1;
}

/* A v2 image record named by a segment: valid, and its bytes [off, off + 4 + RLE) folded into the range. C3 F5 (§7.12):
 * `*L`, the bytes of the tokens that hold a pixel of source rows [s0, s1) — the whole stream when they are all its rows,
 * else one more pass over the walked stream (a source window on a path that keeps no start: a COMMIT's v1, a RETARGET). */
static int damage_motion_name_record(customCfwContext *ctx, uint32_t off, uint32_t *lo, uint32_t *hi, uint32_t s0, uint32_t s1,
                                     uint32_t *L) {
    damage_image2 img;
    if (!damage_image2_at(ctx, off, &img)) return 0;
    if (off < *lo) *lo = off;
    if (off + 4u + img.rle_len > *hi) *hi = off + 4u + img.rle_len;
    uint32_t len;
    *L = img.rle_len;
    if (s0 != 0u || s1 < img.height) (void)damage_rle_keep(img.rle, img.rle_len, img.width, img.height, 0u, 0, &len, s0, s1, L);
    return 1;
}

/* C3 F3 (damage_effects.c, included after this file): PIECES and SHRINK's values, the in-place track's rules, the paint */
struct damage_eval_s;
static int damage_motion_ease_rises(const uint8_t *cache, const damage_seg *g);
static int damage_effects_values(customCfwContext *ctx, const damage_instance *in, uint32_t t, const damage_seg *g);
static int damage_effects_track_ok(customCfwContext *ctx, const damage_instance *in, uint32_t t);
static uint32_t damage_effects_waits(customCfwContext *ctx, const damage_instance *in, uint32_t t);   /* AF1 (§12.8) */
static int damage_glyphs_walk(customCfwContext *ctx, const damage_seg *g, uint32_t pflags, const damage_track *tr, uint32_t *lo,
                              uint32_t *hi, uint64_t *term);
static int damage_glyphs_rain_reveal(customCfwContext *ctx, const damage_seg *g);
static int damage_glyphs_values(customCfwContext *ctx, const damage_seg *g);
static void damage_effects_paint(customCfwContext *ctx, damage_instance *in, uint8_t *buf, const uint8_t *shadow, uint32_t t,
                                 uint32_t k, uint32_t lens, const struct damage_eval_s *e);

/* C3 F2 (§7.12): the fast path's kept starts (below, after the evaluation they read) */
static int damage_fast_keep(customCfwContext *ctx, damage_instance *in, uint32_t t, uint32_t s, uint32_t off, uint32_t *lo, uint32_t *hi,
                           uint32_t *L);
static void damage_fast_rekeep(customCfwContext *ctx, damage_instance *in);

/* The program record and every record and table it names, inside the cache and well formed (5). Fills
 * each track's shape and area and the first read range [lowest, highest) (§5.6). Without DMG_WALK_NAMES (C2, mode 27's
 * SET, FIRMWARE.md §6.3) only the record's own structure — the header, tracks and segments, enumerations and
 * reserved bytes — is read: the records and tables a segment names depend on the parameters (src and steps
 * are substituted), so a bound fire walks them again with its own (§6.2 step 10).
 * C3 (§7.2): a version-2 record — its header's flags (bits 2-7 and the reserved bytes zero, LAND only with OWN), only
 * with EFFECTS armed (DMG_WALK_EFFECTS, the value the message or fire read once), OWN only at a PLAY or PLAY-AFTER
 * (DMG_WALK_OWN_OK: a SET, a fire and a COMMIT 5; a RETARGET of an OWN instance is 12 earlier), the `new` backdrop only
 * in an OWN program and `self` never there, 40-B segments and their rules (damage_motion_seg2_ok). Sets the instance's
 * version and record flags. */
/* AF1 (§12.3): a line profile at off4 — n u8 (1..128) · 0 u8 · P[n] u16 (each 0..4095), inside the cache (5) — its 2 + 2n
 * bytes folded into the read range (the padding to 4 B is not read) */
static int damage_motion_name_profile(customCfwContext *ctx, uint32_t off4, uint32_t *lo, uint32_t *hi) {
    uint32_t size = damage_cache_size(ctx), at = off4 * 4u;
    if (at > size || size - at < 2u) return 0;
    const uint8_t *p = ctx->texture_cache + at;
    uint32_t n = p[0];
    if (n < 1u || n > DMG_PROFILE_N_MAX || p[1] != 0u || size - at - 2u < 2u * n) return 0;
    for (uint32_t i = 0; i < n; i++) if (rd16(p + 2u + 2u * i) > DMG_PROFILE_P_MAX) return 0;
    if (at < *lo) *lo = at;
    if (at + 2u + 2u * n > *hi) *hi = at + 2u + 2u * n;
    return 1;
}

/* ---- C3 F5 (FIRMWARE.md §7.12): the step budget's terms — unsigned 64-bit, from both lenses' rects (A the larger area,
 * Ha the larger height), in units u of the display task's time (1 u ≈ 1/64 µs) ---------------------------------------- */
#define DMG_BUDGET_CAP   8000000u          /* the largest period, 128 ticks (§7.12) */
#define DMG_BUDGET_TRACK 1024u             /* a track's setup */
static uint64_t damage_budget_A(const damage_track *tr) {
    uint64_t a0 = (uint64_t)tr->area[0][2] * tr->area[0][3], a1 = (uint64_t)tr->area[1][2] * tr->area[1][3];
    return a0 > a1 ? a0 : a1;
}
static uint64_t damage_budget_back(const damage_track *tr) {          /* a level or `new` A, `self` 10·A, none 0 */
    uint64_t A = damage_budget_A(tr);
    if (tr->backdrop == DMG_BACK_DECAY) return 3u * A;                 /* ANIM AF2b (§14.8): 0x22 3·A, the byte table's rate */
    return tr->backdrop == DMG_BACK_SELF ? 10u * A : tr->backdrop == DMG_BACK_NONE ? 0u : A;
}
/* one segment's term (GLYPHS': damage_glyphs_walk); L the bytes of the tokens holding a pixel of a record source's rows */
static uint64_t damage_budget_seg(customCfwContext *ctx, const damage_track *tr, const damage_seg *g, uint32_t L) {
    uint64_t A = damage_budget_A(tr), Ha = tr->area[0][3] > tr->area[1][3] ? tr->area[0][3] : tr->area[1][3];
    uint32_t scales = (g->w0 | g->w1) != 0u;                          /* a width scales when w0 or w1 is not 0 */
    if (g->verb == DMG_VERB_WAIT) return 0;
    if (g->verb == DMG_VERB_FILL || g->verb == DMG_VERB_PIECES) return g->verb == DMG_VERB_FILL ? A : 3u * A;
    if (g->verb == DMG_VERB_FLOW) {                                   /* AF1 (§12.9): either kind, 3·A + 64·NL */
        uint64_t Wa = tr->area[0][2] > tr->area[1][2] ? tr->area[0][2] : tr->area[1][2];
        return 3u * A + 64u * ((g->aux0 & 1u) ? Ha : (Wa + 1u) >> 1);
    }
    if (g->verb == DMG_VERB_SHRINK) return (scales ? 13u * A : 3u * A) + ((g->opt & DMG_SHRINK_PROFILE) ? 64u * Ha : 0u);   /* AF1 */
    if (g->verb == DMG_VERB_BURN) {          /* ANIM AF2 (§12.9): 3·A + 10·Wa·min(S + Tmax, Ha) + 64·(NL + ⌈NL / kw⌉ + 1), kw read as 1
                                              * when Tmax is 0 — and when kw is 0, a program the values refuse (12) before the budget
                                              * is judged; the division in 32 bits (no 64-bit divide in the image) */
        uint32_t Wa = tr->area[0][2] > tr->area[1][2] ? tr->area[0][2] : tr->area[1][2], NL = (Wa + 1u) >> 1;
        uint32_t band = (g->aux1 & 0xFFu) + (g->aux0 & 0xFFu), kw = (g->aux0 & 0xFFu) == 0u || (g->aux0 >> 8) == 0u ? 1u : (uint32_t)g->aux0 >> 8;
        return 3u * A + 10u * (uint64_t)Wa * (band < Ha ? band : Ha) + 64u * (uint64_t)(NL + (NL + kw - 1u) / kw + 1u);
    }
    if (g->kind == DMG_SRC_SELF) return 10u * A;                      /* DRAW or REVEAL of `self` */
    if (g->verb == DMG_VERB_REVEAL && g->kind != DMG_SRC_RECORD) return A;   /* REVEAL of a level or of `new` */
    if (g->kind == DMG_SRC_NEW) return scales ? 10u * A : 3u * A;    /* DRAW of `new` */
    if (g->verb == DMG_VERB_DRAW && scales)                           /* a record, its width scaling: + w·Ha */
        return 26u * (uint64_t)L + 10u * A + (uint64_t)rd16(ctx->texture_cache + (uint32_t)g->src * 4u) * Ha;
    return 26u * (uint64_t)L + 4u * A;                                /* DRAW or REVEAL of a record */
}
static void damage_own_box(const damage_instance *in, uint32_t lens, int32_t *b);

static int damage_motion_walk_as(customCfwContext *ctx, damage_instance *in, uint32_t use) {
    if (ctx->texture_cache == 0) return 0;
    uint32_t size = damage_cache_size(ctx);
    uint32_t off = (uint32_t)in->prog4 * 4u;
    if (off > size || size - off < 4u) return 0;
    const uint8_t *rec = ctx->texture_cache + off;
    uint32_t tracks = rec[1], len = rd16(rec + 2), v2 = rec[0] == 2u, names = use & DMG_WALK_NAMES;
    if ((rec[0] != 1u && !v2) || tracks < 1u || tracks > DMG_ENG_TRACKS) return 0;
    if (len < 4u || len > size - off) return 0;
    uint32_t lo = off, hi = off + len, pos = 4u, pflags = 0u, sb = v2 ? DMG_SEG2_BYTES : DMG_SEG_BYTES, reads = 0u;
    uint64_t C = 0;                                                    /* C3 F5: the instance's step budget cost (§7.12) */
    if (v2 && !(use & DMG_WALK_EFFECTS)) return 0;                     /* version 2 is malformed unless EFFECTS is armed */
    if (v2 && len < DMG_HEAD2_BYTES) return 0;
    if (v2) { pflags = rec[4]; pos = DMG_HEAD2_BYTES; in->fast = 1u; }   /* C3 F5 (§7.12): a version-2 instance always runs the
                                                                       * fast path (its two-axis draw and window are its own) */
    if (v2 && ((pflags & ~(uint32_t)(DMG_PROG_OWN | DMG_PROG_LAND)) || rec[5] != 0u || rd16(rec + 6) != 0u)) return 0;
    if ((pflags & DMG_PROG_LAND) && !(pflags & DMG_PROG_OWN)) return 0;    /* LAND needs OWN */
    if ((pflags & DMG_PROG_OWN) && !(use & DMG_WALK_OWN_OK)) return 0;     /* an OWN program only by PLAY or PLAY-AFTER */
    in->version = (uint8_t)(v2 ? 2u : 1u);
    in->pflags = (uint8_t)pflags;
    if (names) for (uint32_t i = 0; i < DMG_GLYPH_FONTS; i++) ctx->eng_glyph[i].used = 0;   /* C3 F4: GLYPHS' (font, code) marks, per walk */
    in->tracks = (uint8_t)tracks;
    for (uint32_t t = 0; t < tracks; t++) {
        damage_track *tr = &in->track[t];
        if (len - pos < 12u) return 0;
        const uint8_t *h = rec + pos;
        uint32_t segs = h[0], back = h[1], pl = h[2];
        if (segs < 1u || segs > 8u) return 0;
        if (!(back <= 15u || back == DMG_BACK_SELF || back == DMG_BACK_NONE || (v2 && (back == DMG_BACK_NEW || back == DMG_BACK_DECAY)))) return 0;
        if (back == DMG_BACK_SELF && (pflags & DMG_PROG_OWN)) return 0;   /* C3: `self` never in an OWN program */
        if (back == DMG_BACK_NEW && !(pflags & DMG_PROG_OWN)) return 0;   /* C3: `new` only in one */
        if (back == DMG_BACK_DECAY && (pflags & DMG_PROG_OWN)) return 0;  /* ANIM AF2b (§14.2): decay never in one */
        if (back == DMG_BACK_NEW) reads = 1;
        /* the reserved byte: 0 with every backdrop but 0x22, whose decay byte's f (bits 4-7) is 1..15 (§14.2) */
        if (pl > 1u || (back != DMG_BACK_DECAY && h[3] != 0u)) return 0;
        if (back == DMG_BACK_DECAY && (h[3] >> 4) == 0u) return 0;
        uint32_t hs = pl ? 20u : 12u;
        if (len - pos < hs) return 0;
        for (uint32_t l = 0; l < 2u; l++)
            for (uint32_t f = 0; f < 4u; f++) tr->area[l][f] = (uint16_t)rd16(h + 4u + (pl ? 8u * l : 0u) + 2u * f);
        tr->backdrop = (uint8_t)back; tr->segs = (uint8_t)segs; tr->perlens = (uint8_t)pl; tr->decay = h[3];
        pos += hs;
        tr->seg_off = (uint16_t)pos;
        if ((len - pos) / sb < segs) return 0;
        uint32_t inplace = 0, seg0 = pos;
        uint64_t top = 0;                                              /* C3 F5: the largest of its segments' terms */
        for (uint32_t s = 0; s < segs; s++, pos += sb) {
            damage_seg g;
            damage_motion_seg(rec + pos, in->param, pl, v2, &g);
            if (g.bad || g.verb > (v2 ? DMG_VERB_BURN : DMG_VERB_REVEAL) || g.ease > DMG_EASE_TABLE) return 0;   /* AF1: 7; AF2: 8 */
            if (g.z0 != 0u || g.z1 != 0u) return 0;                     /* reserved bytes */
            if (!damage_motion_anchor_ok(&g, v2)) return 0;              /* C2, §6.6 (C2-decisions I.7: C1's refusal); C3, §7.2 */
            if ((g.verb == DMG_VERB_WAIT || g.verb == DMG_VERB_FILL) && g.opt != 0u) return 0;
            if (g.verb == DMG_VERB_DRAW && ((g.opt & ~DMG_OPT_DRAW) || (g.kind != DMG_SRC_RECORD && g.kind != DMG_SRC_SELF && !(v2 && g.kind == DMG_SRC_NEW)))) return 0;
            if (g.verb == DMG_VERB_REVEAL && ((g.opt & ~DMG_OPT_REVEAL) || g.kind == 1u || g.kind > (v2 ? DMG_SRC_NEW : DMG_SRC_LEVEL))) return 0;
            if (v2 && !damage_motion_seg2_ok(&g, pflags)) return 0;
            if ((g.verb == DMG_VERB_DRAW || g.verb == DMG_VERB_REVEAL || g.verb == DMG_VERB_PIECES || g.verb == DMG_VERB_FLOW) &&
                g.kind == DMG_SRC_NEW) reads = 1;                                                                    /* AF1: FLOW */
            if (((g.verb == DMG_VERB_PIECES || g.verb == DMG_VERB_FLOW) && g.kind == DMG_SRC_RECORD) || g.verb == DMG_VERB_SHRINK)
                inplace = s + 1u;                                                                              /* C3 F3; AF1 */
            if (!names) continue;
            if (g.ease == DMG_EASE_TABLE) {
                uint32_t to = (uint32_t)g.table * 4u;
                if (to > size || size - to < 2u) return 0;
                const uint8_t *tb = ctx->texture_cache + to;
                uint32_t n = tb[0];
                if (n < 1u || tb[1] != 0u || size - to - 2u < 2u * n) return 0;
                /* C3 F3 (§7.4): with stagger the table's n is steps - stagger, and with stagger >= steps that comparison
                 * alone is skipped (12 at the values) */
                uint32_t st = g.verb == DMG_VERB_PIECES ? (uint32_t)g.aux1 >> 8 : 0u, skip = st != 0u && st >= g.steps;
                if ((!skip && n != g.steps - st) || rd16(tb + 2u * n) != 4096u) return 0;      /* E[n] at 2 + 2(n-1) */
                if (to < lo) lo = to;
                if (to + 2u + 2u * n > hi) hi = to + 2u + 2u * n;
            }
            /* AF1 (§12.3): the line profile — FLOW's h1, SHRINK's aux0 with opt bit 1 */
            if (g.verb == DMG_VERB_FLOW && !damage_motion_name_profile(ctx, g.h1, &lo, &hi)) return 0;
            if (g.verb == DMG_VERB_SHRINK && (g.opt & DMG_SHRINK_PROFILE) && !damage_motion_name_profile(ctx, g.aux0, &lo, &hi)) return 0;
            /* ANIM AF2 (§12.6): BURN's ragged edge at h1, and its ease never falls (5, as an in-place track's; the table walked
             * above) */
            if (g.verb == DMG_VERB_BURN && !damage_motion_name_profile(ctx, g.h1, &lo, &hi)) return 0;
            if (g.verb == DMG_VERB_BURN && !damage_motion_ease_rises(ctx->texture_cache, &g)) return 0;
            /* C3 F4 (§7.6): a GLYPHS segment's records — the cell table and list or the rain record, the alphabet, the fonts
             * and every glyph its codes name, each (font, code) once this walk; rain with reveal 1 or 2 is in place, OWN
             * only (5 in the walk), reveal 1 reads the shadow */
            uint64_t term = 0;
            if (g.verb == DMG_VERB_GLYPHS && !damage_glyphs_walk(ctx, &g, pflags, tr, &lo, &hi, &term)) return 0;
            if (g.verb == DMG_VERB_GLYPHS && g.kind == 1u && damage_glyphs_rain_reveal(ctx, &g) > 0) inplace = s + 1u;
            if (g.verb == DMG_VERB_GLYPHS && g.kind == 1u && damage_glyphs_rain_reveal(ctx, &g) == 1) reads = 1;
            /* the record after the table (C3 F2: a fast instance's keep evaluates the segment's states, which read it) */
            uint32_t L = 0, win = g.verb == DMG_VERB_DRAW && g.aux1 != 0u;           /* C3 F5: a source window (§7.5) */
            if ((g.verb == DMG_VERB_DRAW || g.verb == DMG_VERB_REVEAL) && g.kind == DMG_SRC_RECORD && in->fast && (use & DMG_WALK_KEEP) &&
                !damage_fast_keep(ctx, in, t, s, (uint32_t)g.src * 4u, &lo, &hi, &L)) return 0;
            if ((g.verb == DMG_VERB_DRAW || g.verb == DMG_VERB_REVEAL) && g.kind == DMG_SRC_RECORD && !(in->fast && (use & DMG_WALK_KEEP)) &&
                !damage_motion_name_record(ctx, (uint32_t)g.src * 4u, &lo, &hi, win ? g.aux0 : 0u, win ? (uint32_t)g.aux0 + g.aux1 : 0xFFFFu, &L)) return 0;
            /* C3 F5 (§7.5): the window inside the record, aux0 + aux1 <= its height in 32 bits; aux1 0 is the whole record and
             * then aux0 is 0 — decided here, at the record (a SET walks none) */
            if (g.verb == DMG_VERB_DRAW && g.kind == DMG_SRC_RECORD && !win && g.aux0 != 0u) return 0;
            if (win && g.kind == DMG_SRC_RECORD && (uint32_t)g.aux0 + g.aux1 > rd16(ctx->texture_cache + (uint32_t)g.src * 4u + 2u)) return 0;
            if (g.verb != DMG_VERB_GLYPHS) term = damage_budget_seg(ctx, tr, &g, L);
            if (term > top) top = term;
        }
        C += DMG_BUDGET_TRACK + damage_budget_back(tr) + top;
        /* C3 F3 (§7.2): an in-place track's backdrop is none, and its ease never falls (ease 0 or 1, or a table whose
         * E[0..n] never falls), checked on EVERY non-WAIT segment of the track, before the one-segment shape (12 at the
         * values) — the tables were walked above; a SET walks none, and refuses the track for want of OWN */
        if (inplace && back != DMG_BACK_NONE) return 0;
        for (uint32_t s = 0; inplace && names && s < segs; s++) {
            damage_seg g;
            damage_motion_seg(rec + seg0 + s * sb, in->param, pl, v2, &g);
            if (g.verb != DMG_VERB_WAIT && !damage_motion_ease_rises(ctx->texture_cache, &g)) return 0;
        }
    }
    if (pos != len) return 0;
    in->first_lo = lo; in->first_hi = hi;
    if (pflags & DMG_PROG_LAND) {                                      /* C3 F5: LAND's copy at step T, the larger lens's */
        int32_t b0[4], b1[4];
        damage_own_box(in, 0u, b0); damage_own_box(in, 1u, b1);
        uint64_t a0 = (uint64_t)(uint32_t)(b0[2] - b0[0]) * (uint32_t)(b0[3] - b0[1]), a1 = (uint64_t)(uint32_t)(b1[2] - b1[0]) * (uint32_t)(b1[3] - b1[1]);
        C += a0 > a1 ? a0 : a1;
    }
    in->cost[0] = (uint32_t)C; in->cost[1] = (uint32_t)(C >> 32);     /* kept (8 B). A SET's walk names no record: it keeps
                                                                       * Σ (1,024 + the backdrop's term), every segment term 0,
                                                                       * and its probe is discarded (a SET judges no budget) */
    if ((pflags & DMG_PROG_OWN) && (reads || (pflags & DMG_PROG_LAND))) in->pflags = (uint8_t)(pflags | DMG_PROG_READS);
    return 1;
}


/* C2 (FIRMWARE.md §6.2 step 10, §6.3, §6.5): a walked program with a track whose backdrop or any segment is
 * `self`. A bound program and a COMMIT's are refused it (5): a local draw captures nothing. Neither the backdrop
 * nor a segment's kind is ever substituted. */
static int damage_motion_has_self(customCfwContext *ctx, const damage_instance *in) {
    for (uint32_t t = 0; t < in->tracks; t++) {
        const damage_track *tr = &in->track[t];
        if (tr->backdrop == DMG_BACK_SELF) return 1;
        for (uint32_t s = 0; s < tr->segs; s++) {
            const uint8_t *sp = damage_motion_segp(ctx, in, tr, s);
            if ((sp[0] == DMG_VERB_DRAW || sp[0] == DMG_VERB_REVEAL) && sp[3] == DMG_SRC_SELF) return 1;
        }
    }
    return 0;
}

/* Areas inside the panel, not empty; a pair one size and one row range — every pair whole, both lenses (2). */
static int damage_motion_areas(const damage_instance *in) {
    for (uint32_t t = 0; t < in->tracks; t++) {
        const damage_track *tr = &in->track[t];
        for (uint32_t l = 0; l < 2u; l++) {
            const uint16_t *a = tr->area[l];
            if (a[2] == 0u || a[3] == 0u || (uint32_t)a[0] + a[2] > PANEL_W || (uint32_t)a[1] + a[3] > PANEL_H) return 0;
        }
        if (tr->area[0][1] != tr->area[1][1] || tr->area[0][2] != tr->area[1][2] || tr->area[0][3] != tr->area[1][3]) return 0;
    }
    return 1;
}

static int damage_rect_inside(const uint16_t *a, const uint16_t *b) {   /* a inside b */
    return a[0] >= b[0] && a[1] >= b[1] && (uint32_t)a[0] + a[2] <= (uint32_t)b[0] + b[2] &&
           (uint32_t)a[1] + a[3] <= (uint32_t)b[1] + b[3];
}

/* C3 (§7.2): a track paints its whole area when its backdrop is a level, `self` or `new` (F3: or it is in place). For a
 * version-1 record this is "its backdrop is not `none`" exactly (0x21 is 5 there). AF1 (§12.8): a waiting track does not,
 * as the track that would hold a none-backdrop one (damage_motion_backdrops). */
static int damage_motion_track_in_place(customCfwContext *ctx, const damage_instance *in, const damage_track *tr);
static int damage_motion_paints_whole(customCfwContext *ctx, const damage_instance *in, const damage_track *tr) {
    return tr->backdrop != DMG_BACK_NONE || damage_motion_track_in_place(ctx, in, tr);   /* C3 F3: an in-place track paints it */
}

/* C3 (§7.2): an ease that never falls — ease 0 or 1, or a table whose E[0..n] never falls (the table was walked: 5). */
static int damage_motion_ease_rises(const uint8_t *cache, const damage_seg *g) {
    if (g->ease != DMG_EASE_TABLE) return 1;
    for (uint32_t j = 1; j <= g->steps; j++)
        if (damage_motion_E(cache, g, j) < damage_motion_E(cache, g, j - 1u)) return 0;
    return 1;
}

/* C3 (§7.2): the none-backdrop rule's exception — in an OWN program, a track whose segments are WAITs and exactly one
 * REVEAL (ANIM AF2, §12.6: or BURN) whose ease never falls keeps the panel's picture where it does not paint (two REVEALs are not excepted: the
 * second's uncovered part would be the first's result, which a fold past the first's last step never drew). */
static int damage_motion_reveal_keeps(customCfwContext *ctx, const damage_instance *in, const damage_track *tr) {
    uint32_t reveals = 0;
    for (uint32_t s = 0; s < tr->segs; s++) {
        damage_seg g;
        damage_motion_seg(damage_motion_segp(ctx, in, tr, s), in->param, tr->perlens, in->version == 2u, &g);
        if (g.verb == DMG_VERB_WAIT) continue;
        if ((g.verb != DMG_VERB_REVEAL && g.verb != DMG_VERB_BURN) || !damage_motion_ease_rises(ctx->texture_cache, &g)) return 0;
        reveals++;
    }
    return reveals == 1u;
}

/* A `none` backdrop's area (both rects) inside one earlier track's area whose backdrop is not `none` (2). C3 (§7.2, for a
 * version-2 record, in place of §5.5's at its position): a track whose backdrop is none and which does not paint its
 * whole area lies inside an earlier track's area that does — except a REVEAL in an OWN program with a non-decreasing ease. */
static int damage_motion_backdrops(customCfwContext *ctx, const damage_instance *in) {
    for (uint32_t t = 0; t < in->tracks; t++) {
        if (damage_motion_paints_whole(ctx, in, &in->track[t])) continue;
        if ((in->pflags & DMG_PROG_OWN) && damage_motion_reveal_keeps(ctx, in, &in->track[t])) continue;
        int held = 0;
        for (uint32_t e = 0; e < t && !held; e++)
            held = damage_motion_paints_whole(ctx, in, &in->track[e]) && !damage_effects_waits(ctx, in, e) &&
                   damage_rect_inside(in->track[t].area[0], in->track[e].area[0]) &&
                   damage_rect_inside(in->track[t].area[1], in->track[e].area[1]);
        if (!held) return 0;
    }
    return 1;
}

/* A REVEAL's source size: a record's, the area's (`self`), or a level source's dxL x dy. */
static void damage_motion_source_size(customCfwContext *ctx, const damage_track *tr, const damage_seg *g,
                                      int32_t *w, int32_t *h, uint32_t fast) {
    if (g->kind == DMG_SRC_RECORD && fast) {                      /* C3 F2: the header, walked at the opening (§7.12) */
        const uint8_t *r = ctx->texture_cache + (uint32_t)g->src * 4u;
        *w = (int32_t)rd16(r); *h = g->verb == DMG_VERB_DRAW && g->aux1 ? (int32_t)g->aux1 : (int32_t)rd16(r + 2);   /* F5: a window */
        return;
    }
    if (g->kind == DMG_SRC_RECORD) {
        damage_image2 img;
        if (damage_image2_at(ctx, (uint32_t)g->src * 4u, &img)) { *w = (int32_t)img.width; *h = (int32_t)img.height; return; }
        *w = 0; *h = 0;
        return;
    }
    if (g->kind == DMG_SRC_SELF || g->kind == DMG_SRC_NEW) { *w = tr->area[0][2]; *h = tr->area[0][3]; return; }   /* C3: `new` */
    *w = g->dx[0]; *h = g->dy;
}

/* C2 (FIRMWARE.md §6.6, a bit-10 build's form of §5.5's "h0/h1 = 0"): h0 and h1 both 0 (unscaled), or both inside
 * 1..2048 with the eased H inside 1..2048 at every j = 0..n (h0 = 0 with h1 not, or the reverse: 12, ruled 2026-11-18);
 * a scaled DRAW's source is a record — `self` with h0/h1 not 0 is 12 (ruled on the fork's first review pass: no use asks
 * for a scaled capture, and no vector compared one; at a COMMIT and a fire `self` is refused 5 before this).
 * The loop covers "both inside": H at j = 0 is h0 and at j = n is h1 exactly (E[0] = 0, E[n] = 4096, §5.4; steps >= 1
 * was checked first), so a separate test of the two was a mutant no input tells apart (C2 F2's sweep).
 * Only a DRAW: on any other verb h0 and h1 stay C1's zeros (C2-decisions I.7). */
static int damage_motion_scale_ok(const uint8_t *cache, const damage_seg *g) {
    if (g->verb >= DMG_VERB_PIECES) return 1;                    /* C3: PIECES' and GLYPHS' h0 a seed, SHRINK's §7.5's */
    if ((g->h0 | g->h1 | g->w0 | g->w1) == 0u) return 1;         /* C3 F5: w0 and w1 are a version-2 DRAW's (5 elsewhere) */
    if (g->verb != DMG_VERB_DRAW) return 0;
    if (g->kind == DMG_SRC_SELF) return 0;                       /* `self` only unscaled in both axes (§7.5) */
    for (uint32_t j = 0; j <= g->steps; j++) {
        int32_t E = damage_motion_E(cache, g, j);
        int32_t H = damage_motion_ease(g->h0, (int32_t)g->h1 - (int32_t)g->h0, E);
        int32_t W = damage_motion_ease(g->w0, (int32_t)g->w1 - (int32_t)g->w0, E);   /* C3 F5 (§7.5): W as H */
        if ((g->h0 | g->h1) != 0u && (H < 1 || H > (int32_t)DMG_IMAGE2_MAX_H)) return 0;
        if ((g->w0 | g->w1) != 0u && (W < 1 || W > (int32_t)DMG_IMAGE2_MAX_H)) return 0;
    }
    return 1;
}

/* Every step's values in range after substitution (12; A.9): steps 1..255, a FILL's level and a level
 * source's 0..15 with its width and height > 0, a DRAW's eased level 0..15 and a REVEAL's eased extent
 * 0..F at every j = 0..n, the H rule above (C2), T <= 255. (A RETARGET's shape is checked earlier, right
 * after 16: damage_motion_shape.) Sets T. At a PLAY, a RETARGET, a COMMIT and a fire alike. */
static int damage_motion_values(customCfwContext *ctx, damage_instance *in) {
    uint32_t T = 0;
    for (uint32_t t = 0; t < in->tracks; t++) {
        const damage_track *tr = &in->track[t];
        uint32_t total = 0;
        for (uint32_t s = 0; s < tr->segs; s++) {
            damage_seg g;
            damage_motion_seg(damage_motion_segp(ctx, in, tr, s), in->param, tr->perlens, in->version == 2u, &g);
            if (g.steps == 0u) return 0;
            if (!damage_motion_scale_ok(ctx->texture_cache, &g)) return 0;
            total += g.steps;
            if (g.verb == DMG_VERB_FILL && g.kind > 15u) return 0;
            if ((g.verb == DMG_VERB_PIECES || g.verb == DMG_VERB_SHRINK || g.verb == DMG_VERB_FLOW || g.verb == DMG_VERB_BURN) &&
                !damage_effects_values(ctx, in, t, &g)) return 0;                                             /* C3 F3; AF1; AF2 */
            if (g.verb == DMG_VERB_GLYPHS && !damage_glyphs_values(ctx, &g)) return 0;                          /* C3 F4 */
            if (g.verb == DMG_VERB_DRAW)
                for (uint32_t j = 0; j <= g.steps; j++) {
                    int32_t v = damage_motion_ease(g.lvl0, (int32_t)g.lvl1 - (int32_t)g.lvl0, damage_motion_E(ctx->texture_cache, &g, j));
                    if (v < 0 || v > 15) return 0;
                }
            if (g.verb == DMG_VERB_REVEAL) {
                if (g.kind == DMG_SRC_LEVEL && (g.src > 15u || g.dx[0] <= 0 || g.dy <= 0)) return 0;
                int32_t w, h;
                damage_motion_source_size(ctx, tr, &g, &w, &h, 0u);
                int32_t F = (g.opt & 3u) < 2u ? h : w;
                for (uint32_t j = 0; j <= g.steps; j++) {
                    int32_t e = damage_motion_ease(0, F, damage_motion_E(ctx->texture_cache, &g, j));
                    if (e < 0 || e > F) return 0;
                }
            }
        }
        if (total > T) T = total;
        if (damage_motion_track_in_place(ctx, in, tr) && !damage_effects_track_ok(ctx, in, t)) return 0;      /* C3 F3 (§7.2) */
    }
    if (T > DMG_STEPS_MAX) return 0;
    in->T = (uint8_t)T;
    return 1;
}

/* The `self` captures (C1-decisions A.5): only the tracks whose backdrop or any segment is `self`, in
 * track order, each starting 4-byte aligned at `cap`; the capture range [cap·4, the end of the last)
 * inside the cache and not meeting this PLAY's own first range (5). Sets each track's cap4. */
static int damage_motion_captures(customCfwContext *ctx, damage_instance *in) {
    uint32_t at = (uint32_t)in->cap4 * 4u, end = at, any = 0;
    for (uint32_t t = 0; t < in->tracks; t++) {
        damage_track *tr = &in->track[t];
        uint32_t self = tr->backdrop == DMG_BACK_SELF;
        for (uint32_t s = 0; s < tr->segs; s++) {
            const uint8_t *sp = damage_motion_segp(ctx, in, tr, s);
            if ((sp[0] == DMG_VERB_DRAW || sp[0] == DMG_VERB_REVEAL) && sp[3] == DMG_SRC_SELF) self = 1;
        }
        tr->cap4 = DMG_NO_CAPTURE;
        if (!self) continue;
        at = (end + 3u) & ~3u;
        tr->cap4 = (uint16_t)(at / 4u);
        end = at + (((uint32_t)tr->area[0][2] + 1u) >> 1) * tr->area[0][3];
        any = 1;
    }
    in->cap_lo = any ? (uint32_t)in->cap4 * 4u : 0u;
    in->cap_hi = any ? end : 0u;
    if (any && end > damage_cache_size(ctx)) return 0;
    return !damage_ranges_meet(in->cap_lo, in->cap_hi, in->first_lo, in->first_hi);
}

/* ---- a track's state at a step (§5.4: "a track holds the state it reached") --------------------- */

/* damage_eval: cfw_context.h (C3 F5: the paint's lives in the context's scratch, eng_eval) */

/* The values of segment `s` (non-WAIT) at local step j. A retargeted instance (ordinal > 0) whose track
 * holds a `from` state moves from it to the new final state (§5.5; its program has one moving segment). A scaled
 * DRAW's H (C2, §6.6) is eased from h0 to h1 — on that path from the rows last drawn — and is clamped to 1..2048
 * as a level is (reached only there: the program's own values passed the H rule). A segment the new P leaves
 * unscaled is drawn at its source's height from its first step (FIRMWARE.md §6.6 does not say; C2 F2's reading). */
static void damage_motion_value(customCfwContext *ctx, const damage_instance *in, uint32_t t, uint32_t s,
                                uint32_t j, int use_from, damage_eval *e) {
    const damage_track *tr = &in->track[t];
    damage_motion_seg(damage_motion_segp(ctx, in, tr, s), in->param, tr->perlens, in->version == 2u, &e->g);
    e->seg = s; e->j = j;
    const damage_seg *g = &e->g;
    int32_t E = damage_motion_E(ctx->texture_cache, g, j);
    int from = use_from && in->ordinal != 0u && tr->from.set;
    const damage_track_state *f = &tr->from;
    e->lvl = 15; e->ext = 0; e->F = 0; e->sw = 0; e->sh = 0; e->H = 0; e->W = 0;
    if (g->verb == DMG_VERB_DRAW) {
        for (uint32_t l = 0; l < 2u; l++)
            e->x[l] = from ? damage_motion_ease(f->x[l], g->x[l] + g->dx[l] - f->x[l], E) : damage_motion_ease(g->x[l], g->dx[l], E);
        e->y = from ? damage_motion_ease(f->y, g->y + g->dy - f->y, E) : damage_motion_ease(g->y, g->dy, E);
        e->lvl = from ? damage_motion_ease(f->lvl, (int32_t)g->lvl1 - f->lvl, E)
                      : damage_motion_ease(g->lvl0, (int32_t)g->lvl1 - (int32_t)g->lvl0, E);
        if (g->kind == DMG_SRC_SELF || g->kind == DMG_SRC_NEW) { e->sw = tr->area[0][2]; e->sh = tr->area[0][3]; }   /* C3: `new` */
        if (g->h0 != 0u || g->h1 != 0u) {
            int32_t h0 = from && f->h != 0u ? (int32_t)f->h : (int32_t)g->h0;
            e->H = damage_motion_ease(h0, (int32_t)g->h1 - h0, E);
            if (e->H < 1) e->H = 1;
            if (e->H > (int32_t)DMG_IMAGE2_MAX_H) e->H = (int32_t)DMG_IMAGE2_MAX_H;
        }
        if (g->w0 != 0u || g->w1 != 0u) {                 /* C3 F5 (§7.5): W eased as H, from the width last drawn on that path */
            int32_t w0 = from && f->w != 0u ? (int32_t)f->w : (int32_t)g->w0;
            e->W = damage_motion_ease(w0, (int32_t)g->w1 - w0, E);
            if (e->W < 1) e->W = 1;
            if (e->W > (int32_t)DMG_IMAGE2_MAX_H) e->W = (int32_t)DMG_IMAGE2_MAX_H;   /* 2048, as H */
        }
    } else {
        e->x[0] = g->x[0]; e->x[1] = g->x[1]; e->y = g->y;
        if (g->verb == DMG_VERB_PIECES || g->verb == DMG_VERB_GLYPHS || g->verb == DMG_VERB_FLOW) e->lvl = damage_motion_ease(g->lvl0, (int32_t)g->lvl1 - (int32_t)g->lvl0, E);   /* C3: as DRAW's */
        if (g->verb == DMG_VERB_REVEAL) {
            damage_motion_source_size(ctx, tr, g, &e->sw, &e->sh, in->fast);
            e->F = (g->opt & 3u) < 2u ? e->sh : e->sw;
            e->ext = from ? damage_motion_ease(f->ext, e->F - f->ext, E) : damage_motion_ease(0, e->F, E);
        }
    }
    /* reachable only on a retargeted path whose table leaves 0..4096: the program's own values were
     * checked (12), a restart from a drawn state is not, and a level or an extent past its range would
     * read past the source. The extent's lower clamp is not reached by any input the checks accept (the
     * same E passed 12 with the F the state was drawn under and with the new F, so the restart stays >= 0;
     * C1 FX3's report has the bound): a guard, pinned on the host through a planted table */
    if (e->lvl < 0) e->lvl = 0;
    if (e->lvl > 15) e->lvl = 15;
    if (e->ext < 0) e->ext = 0;
    if (e->ext > e->F) e->ext = e->F;
}

/* The state track t paints at instance step k (1..T): the segment holding k at its local step; inside a
 * WAIT the last non-WAIT segment's final state, or before the first one that segment's state at j = 0;
 * past the track's end its final state. 0 when the track has no non-WAIT segment (backdrop only). */
static int damage_motion_eval(customCfwContext *ctx, const damage_instance *in, uint32_t t, uint32_t k, damage_eval *e) {
    const damage_track *tr = &in->track[t];
    const uint8_t *sp = damage_motion_prog(ctx, in) + tr->seg_off;
    uint32_t segs = tr->segs, acc = 0, cur = segs - 1u, j = 0, sb = damage_motion_segb(in);
    for (uint32_t s = 0; s < segs; s++) {
        uint32_t n = damage_motion_seg_steps(sp + s * sb, in->param);
        if (s == segs - 1u) j = n;                        /* past the end: the last segment's final step */
        if (k <= acc + n) { cur = s; j = k - acc; break; }
        acc += n;
    }
    if (sp[cur * sb] != DMG_VERB_WAIT) { damage_motion_value(ctx, in, t, cur, j, 1, e); return 1; }
    for (uint32_t b = cur; b-- > 0u; )
        if (sp[b * sb] != DMG_VERB_WAIT) {
            damage_motion_value(ctx, in, t, b, damage_motion_seg_steps(sp + b * sb, in->param), 1, e);
            return 1;
        }
    for (uint32_t f = cur + 1u; f < segs; f++)
        if (sp[f * sb] != DMG_VERB_WAIT) { damage_motion_value(ctx, in, t, f, 0, 1, e); return 1; }
    return 0;
}

/* ---- the paint (§5.4 "per step, per track") ----------------------------------------------------- */

#define DMG_STRIDE (PANEL_W / 2u)

static void damage_motion_fill(uint8_t *buf, const damage_clip *c, int32_t l, int32_t t, int32_t r, int32_t b, uint8_t level) {
    if (l < c->l) l = c->l;
    if (t < c->t) t = c->t;
    if (r > c->r) r = c->r;
    if (b > c->b) b = c->b;
    uint8_t pair = (uint8_t)(level * 0x11u);
    for (int32_t y = t; y < b; y++) {
        int32_t x = l;
        if (l < r) DMG_HOST_VISIT(r - l);
        if (x < r && (x & 1)) { damage_put_nibble(buf, DMG_STRIDE, x, y, level); x++; }
        uint8_t *row = buf + (uint32_t)y * DMG_STRIDE;
        while (x + 1 < r) { row[(uint32_t)x >> 1] = pair; x += 2; }
        if (x < r) damage_put_nibble(buf, DMG_STRIDE, x, y, level);
    }
}

/* Tight packed rows (w+1)/2 bytes, high nibble first, drawn at (x0, y0) inside `c`: through `lut`
 * (0 = as stored), the transparency tested on the source nibble. The `self` source and backdrop. C3 (§7.12): the rows
 * and columns cut to the clip before they are walked. */
static void damage_motion_blit(uint8_t *buf, const damage_clip *c, int32_t x0, int32_t y0, const uint8_t *rows,
                               uint32_t w, uint32_t h, const uint8_t *lut, int transparent) {
    uint32_t rb = (w + 1u) >> 1;
    int32_t r0 = c->t - y0 > 0 ? c->t - y0 : 0, r1 = c->b - y0 < (int32_t)h ? c->b - y0 : (int32_t)h;
    int32_t q0 = c->l - x0 > 0 ? c->l - x0 : 0, q1 = c->r - x0 < (int32_t)w ? c->r - x0 : (int32_t)w;
    for (int32_t r = r0; r < r1; r++) {
        int32_t py = y0 + r;
        const uint8_t *row = rows + (uint32_t)r * rb;
        if (q0 < q1) DMG_HOST_VISIT(q1 - q0);
        for (int32_t q = q0; q < q1; q++) {
            int32_t px = x0 + q;
            uint8_t v = (q & 1u) ? (uint8_t)(row[q >> 1] & 0x0fu) : (uint8_t)(row[q >> 1] >> 4);
            if (transparent && v == 0u) continue;
            damage_put_nibble(buf, DMG_STRIDE, px, py, lut ? lut[v] : v);
        }
    }
}

/* C2 (FIRMWARE.md §6.6): where a source h rows tall drawn H rows tall starts below y — anchor 0 top, 1 centre
 * (h − H) >> 1 (arithmetic), 2 bottom h − H. */
static int32_t damage_motion_anchor(uint32_t anchor, int32_t h, int32_t H) {
    if (anchor == DMG_ANCHOR_CENTRE) return (h - H) >> 1;
    if (anchor == DMG_ANCHOR_BOTTOM) return h - H;
    return 0;
}

/* ---- C3 F2 (§7.12): the fast path's kept starts ------------------------------------------------------------------
 * The walk that opens a fast instance (a PLAY, a fire; a RETARGET's apply) keeps, for each DRAW or REVEAL segment of a
 * record, the stream position where the first source row any of its steps can show inside its area begins: the minimum
 * over j = 0..n of that step's first shown row, the row map included (on a RETARGET's restart path, from the state this
 * lens last drew to the new final — damage_motion_value's `from`). Rows are the area's (a REVEAL's window lies inside it),
 * so the start is at or above every row any step shows; a step decodes from it and stops after its own last row. */
static uint32_t damage_fast_first(customCfwContext *ctx, const damage_instance *in, uint32_t t, uint32_t s, uint32_t h) {
    const damage_track *tr = &in->track[t];
    int32_t at = tr->area[0][1], ab = at + tr->area[0][3];
    uint32_t first = h, n = damage_motion_seg_steps(damage_motion_segp(ctx, in, tr, s), in->param);
    for (uint32_t j = 0; j <= n; j++) {
        damage_eval e;
        damage_motion_value(ctx, in, t, s, j, 1, &e);
        const damage_seg *g = &e.g;
        int32_t y = e.y, outH = (int32_t)h;
        if (g->verb == DMG_VERB_DRAW && e.H) { y += damage_motion_anchor(g->anchor & 3u, (int32_t)h, e.H); outH = e.H; }
        if (g->verb == DMG_VERB_REVEAL && (g->opt & 4u) && (g->opt & 3u) < 2u) y += (g->opt & 3u) == 0u ? -(e.F - e.ext) : e.F - e.ext;
        int32_t r0 = at - y > 0 ? at - y : 0, r1 = ab - y < outH ? ab - y : outH;
        if (r0 >= r1) continue;                                   /* this step shows no row inside the area */
        uint32_t sr = (g->verb == DMG_VERB_DRAW && e.H) ? damage_scale_row((uint32_t)r0, h, (uint32_t)e.H) : (uint32_t)r0;
        if (sr < first) first = sr;
    }
    return first;
}

/* Segment s of track t names the record at `off`: validated whole (5 at the caller) and its start kept in the candidate
 * row; its bytes folded into the first read range. */
static int damage_fast_keep(customCfwContext *ctx, damage_instance *in, uint32_t t, uint32_t s, uint32_t off, uint32_t *lo, uint32_t *hi,
                           uint32_t *L) {
    uint32_t size = damage_cache_size(ctx), len;
    if (off > size || size - off < 4u) return 0;
    const uint8_t *rec = ctx->texture_cache + off;
    uint32_t w = rd16(rec), h = rd16(rec + 2);
    if (w == 0u || h == 0u || w > DMG_IMAGE2_MAX_W || h > DMG_IMAGE2_MAX_H) return 0;
    damage_seg g;                                     /* C3 F5 (§7.5): a DRAW's window — rows aux0 .. aux0 + aux1 - 1 */
    damage_motion_seg(damage_motion_segp(ctx, in, &in->track[t], s), in->param, in->track[t].perlens, in->version == 2u, &g);
    /* a window past the record is refused (5) by the walk's own check right after this call (damage_motion_walk_as), and a
     * RETARGET's re-keep follows its check's walk; until then nothing here reads by it: damage_fast_first computes rows,
     * and damage_rle_keep reads only the stream, keeping "the end" for a row past it (V2F F-6: the keep's own copy of that
     * check removed) */
    uint32_t w0 = g.verb == DMG_VERB_DRAW && g.aux1 ? g.aux0 : 0u, wh = g.verb == DMG_VERB_DRAW && g.aux1 ? g.aux1 : h;
    uint32_t R = w0 + damage_fast_first(ctx, in, t, s, wh);
    if (!damage_rle_keep(rec + 4, size - off - 4u, w, h, R, &ctx->eng_start[DMG_KEEP_CAND][t * 8u + s], &len, w0, w0 + wh, L)) return 0;
    if (off < *lo) *lo = off;
    if (off + 4u + len > *hi) *hi = off + 4u + len;
    return 1;
}

/* A RETARGET of a fast instance (§7.12: "walks again and recomputes everything kept for the values it sets"): every record
 * segment's start again, over the restarted states, into the candidate row. Its records were walked by the check (5 there);
 * a cache write that met them since would have closed the instance (16). */
static void damage_fast_rekeep(customCfwContext *ctx, damage_instance *in) {
    uint32_t lo = 0xFFFFFFFFu, hi = 0;
    for (uint32_t t = 0; t < in->tracks; t++)
        for (uint32_t s = 0; s < in->track[t].segs; s++) {
            const uint8_t *sp = damage_motion_segp(ctx, in, &in->track[t], s);
            damage_seg g;
            damage_motion_seg(sp, in->param, in->track[t].perlens, in->version == 2u, &g);
            uint32_t L;
            if ((g.verb == DMG_VERB_DRAW || g.verb == DMG_VERB_REVEAL) && g.kind == DMG_SRC_RECORD)
                (void)damage_fast_keep(ctx, in, t, s, (uint32_t)g.src * 4u, &lo, &hi, &L);
        }
}


/* C3 (§7.12): the 256-entry byte table of a 16-entry LUT — byte b maps to lut[b >> 4] << 4 | lut[b & 15] — built per
 * track and step into the context (256 B a lens; the display task's, under the word). */
static const uint8_t *damage_bytetab(customCfwContext *ctx, const uint8_t *lut) {
    for (uint32_t i = 0; i < 256u; i++) ctx->eng_bytetab[i] = (uint8_t)((lut[i >> 4] << 4) | lut[i & 15u]);
    return ctx->eng_bytetab;
}

/* ANIM AF2b (FIRMWARE.md §14.2): the decay backdrop at a step k < T drawn by a present that did not copy the shadow first —
 * every pixel of this lens's track area `c` in the framebuffer becomes D(v) = max(0, ⌊v·f / 16⌋ − s), (f, s) the decay
 * byte's high and low nibbles; two pixels a byte through the byte table built once from D (the call-scoped eng_bytetab,
 * built before the segment builds its own), a nibble at each odd edge: bt[b] holds D(b >> 4) high and D(b & 15) low. */
static __attribute__((noinline)) void damage_motion_decay(customCfwContext *ctx, uint8_t *buf, const damage_clip *c, uint32_t fs) {
    uint8_t *bt = ctx->eng_bytetab;
    uint32_t f = fs >> 4, s = fs & 15u;
    for (uint32_t b = 0; b < 256u; b++) {
        uint32_t hi = ((b >> 4) * f) >> 4, lo = ((b & 15u) * f) >> 4;
        bt[b] = (uint8_t)(((hi > s ? hi - s : 0u) << 4) | (lo > s ? lo - s : 0u));
    }
    for (int32_t y = c->t; y < c->b; y++) {
        uint8_t *row = buf + (uint32_t)y * DMG_STRIDE;
        int32_t x = c->l;
        if (c->l < c->r) DMG_HOST_VISIT(c->r - c->l);
        if (x < c->r && (x & 1)) { row[x >> 1] = (uint8_t)((row[x >> 1] & 0xF0u) | (bt[row[x >> 1]] & 0x0Fu)); x++; }
        for (; x + 1 < c->r; x += 2) row[x >> 1] = bt[row[x >> 1]];
        if (x < c->r) row[x >> 1] = (uint8_t)((row[x >> 1] & 0x0Fu) | (bt[row[x >> 1]] & 0xF0u));
    }
}

/* C3 (§7.3, §7.12): the source `new` — this lens's track area a (l, t, w, h) of the shadow, a w x h source whose pixel
 * (c, r) is the shadow's (l + c, t + r) — drawn at (x, y) inside `c`: only the output pixels inside the clip are visited;
 * two pixels a byte through the byte table `bt` (0: as stored), transparency by a mask from the source byte (a source
 * pixel of 0 is not drawn), an odd offset between the source and the output by combining two source bytes, a nibble at
 * each odd edge through the byte table's low half (bt[v] & 15 = lut[v]). The pixels are the per-pixel definition's. */
static void damage_new_draw(uint8_t *buf, const damage_clip *c, int32_t x, int32_t y, const uint8_t *shadow,
                            const uint16_t *a, const uint8_t *bt, int transparent, uint32_t H, uint32_t W) {
    int32_t outW = (int32_t)(W ? W : a[2]), outH = (int32_t)(H ? H : a[3]);   /* C3 F5 (§7.5): drawn W x H (0: unscaled) */
    int32_t X0 = x > c->l ? x : c->l, X1 = x + outW < c->r ? x + outW : c->r;
    int32_t Y0 = y > c->t ? y : c->t, Y1 = y + outH < c->b ? y + outH : c->b;
    int32_t off = (int32_t)a[0] - x;                     /* the source column of output column X: X + off */
    for (int32_t Y = Y0; Y < Y1; Y++) {
        uint32_t sr = H ? damage_scale_row((uint32_t)(Y - y), a[3], H) : (uint32_t)(Y - y);   /* the row map */
        uint8_t *d = buf + (uint32_t)Y * DMG_STRIDE;
        const uint8_t *src = shadow + ((uint32_t)a[1] + sr) * DMG_STRIDE;
        if (W == 0u) { damage_row_blit(d, src, X0, X1, off, bt, transparent); continue; }
        if (X0 < X1) DMG_HOST_VISIT(X1 - X0);            /* a width that scales: a pixel at a time, the column map */
        for (int32_t X = X0; X < X1; X++)
            damage_blit_pixel(d, src, X, (int32_t)a[0] + (int32_t)damage_scale_row((uint32_t)(X - x), a[2], W), bt, transparent);
    }
}

/* One source (a record, the capture, a level; C3: `new`) at (x, y) inside `c`; a scaled DRAW's (e->H, C2; its source is
 * always a record, §6.6) H rows tall at its anchor. Returns the rows it is drawn tall (a DRAW's restart state, §5.5). */
/* C3 F2 (§7.12): a record's DRAW or REVEAL on the fast path — from its segment's kept start, the row buffer on this frame
 * (a scaled draw's), the byte table built from the level ramp for a scaled draw. Returns the rows drawn tall. */
static __attribute__((noinline)) int32_t damage_motion_fast(customCfwContext *ctx, const damage_eval *e, uint8_t *buf,
                                                            const damage_clip *c, int32_t x, int32_t y, const uint8_t *lut,
                                                            int transparent, const damage_seg_start *keep, int32_t *cols) {
    const damage_seg *g = &e->g;
    const uint8_t *rec = ctx->texture_cache + (uint32_t)g->src * 4u;
    uint32_t w = rd16(rec), h = rd16(rec + 2);
    uint32_t wr = g->verb == DMG_VERB_DRAW && g->aux1 ? g->aux0 : 0u;   /* C3 F5 (§7.5): the window, h = aux1 for the maps */
    if (g->verb == DMG_VERB_DRAW && g->aux1) h = g->aux1;
    uint8_t *rowbuf = ctx->eng_rowbuf;                 /* scratch (cfw_context.h): the word's holder's alone */
    if (e->H) y += damage_motion_anchor(g->anchor & 3u, (int32_t)h, e->H);
    if (e->W) x += damage_motion_anchor((g->anchor >> 2) & 3u, (int32_t)w, e->W);   /* the horizontal anchor (§7.5) */
    damage_fast_draw(buf, DMG_STRIDE, c, x, y, rec + 4, keep, w, h, wr, (uint32_t)e->H, (uint32_t)e->W, lut,
                     e->H || e->W ? damage_bytetab(ctx, lut) : 0, rowbuf, transparent);
    *cols = e->W ? e->W : (int32_t)w;
    return e->H ? e->H : (int32_t)h;
}

static int32_t damage_motion_source(customCfwContext *ctx, const damage_track *tr, const damage_eval *e, uint8_t *buf,
                                    const damage_clip *c, int32_t x, int32_t y, const uint8_t *lut, int transparent,
                                    const uint8_t *shadow, uint32_t lens, const damage_seg_start *keep, int32_t *cols) {
    const damage_seg *g = &e->g;
    if (g->kind == DMG_SRC_RECORD && keep) return damage_motion_fast(ctx, e, buf, c, x, y, lut, transparent, keep, cols);
    if (g->kind == DMG_SRC_NEW) {
        /* C3: a DRAW through the byte table built from its level ramp; a REVEAL (no LUT: `lut` 0) as stored, a byte copy at
         * the same place. C3 F5 (§7.5): a DRAW scaled in either axis at its anchors, the source this lens's area. `shadow`
         * is never 0 for an owner (the hook's guard); an END never paints `new` (an OWN program writes none) */
        const uint16_t *a = tr->area[lens];
        if (e->H) y += damage_motion_anchor(g->anchor & 3u, (int32_t)a[3], e->H);
        if (e->W) x += damage_motion_anchor((g->anchor >> 2) & 3u, (int32_t)a[2], e->W);
        if (shadow) damage_new_draw(buf, c, x, y, shadow, a, lut ? damage_bytetab(ctx, lut) : 0, transparent, (uint32_t)e->H, (uint32_t)e->W);
        *cols = e->W ? e->W : (int32_t)a[2];
        return e->H ? e->H : (int32_t)a[3];
    }
    if (g->kind == DMG_SRC_RECORD) {
        damage_image2 img;
        if (!damage_image2_at(ctx, (uint32_t)g->src * 4u, &img)) return 0;   /* validated, and closed if overwritten */
        *cols = (int32_t)img.width;
        if (e->H == 0) {
            damage_render_runs(buf, DMG_STRIDE, c, x, y, img.rle, img.rle_len, img.width, img.height, lut, transparent);
            return (int32_t)img.height;
        }
        damage_render_scaled(buf, DMG_STRIDE, c, x, y + damage_motion_anchor(g->anchor & 3u, (int32_t)img.height, e->H),
                             img.rle, img.rle_len, img.width, img.height, (uint32_t)e->H, lut, transparent);
        return e->H;
    } else if (g->kind == DMG_SRC_SELF) {
        damage_motion_blit(buf, c, x, y, ctx->texture_cache + (uint32_t)tr->cap4 * 4u, tr->area[0][2], tr->area[0][3],
                           lut, transparent);
        *cols = tr->area[0][2];
        return tr->area[0][3];
    }
    damage_motion_fill(buf, c, x, y, x + e->sw, y + e->sh, (uint8_t)g->src);
    *cols = e->sw;
    return e->sh;
}

/* Paint instance `in` at step k (1..T; END is k = T) into `buf` (the shadow, or the framebuffer over the
 * copied shadow), this lens's areas. Each track paints its whole area: its backdrop (a level · the
 * capture · nothing), then its state clipped to the area. With `record`, each track's drawn state is
 * kept (`last`, the copy hook's; a RETARGET restarts from it); ANIM AF2b: its bit 1 (DMG_PAINT_PRESERVE, the copy hook's
 * alone) says this present did not copy the shadow first, where the decay backdrop dims what the framebuffer holds (§14.2). */
static void damage_motion_paint(customCfwContext *ctx, damage_instance *in, uint8_t *buf, const uint8_t *shadow, uint32_t k,
                                uint32_t lens, int record, const damage_seg_start *krow) {
    for (uint32_t t = 0; t < in->tracks; t++) {
        damage_track *tr = &in->track[t];
        const uint16_t *a = tr->area[lens];
        damage_clip c;
        c.l = a[0]; c.t = a[1]; c.r = (int32_t)a[0] + a[2]; c.b = (int32_t)a[1] + a[3];
        if (t != 0u && k <= damage_effects_waits(ctx, in, t)) continue;   /* AF1 (§12.8): a waiting track, no backdrop, no state */
        if (tr->backdrop == DMG_BACK_DECAY && (record & DMG_PAINT_PRESERVE) && k < in->T)
            damage_motion_decay(ctx, buf, &c, tr->decay);                /* ANIM AF2b (§14.2): the trail, dimmed once */
        else if (tr->backdrop <= 15u || tr->backdrop == DMG_BACK_DECAY)  /* a level; AF2b: 0x22 at k = T and on the direct path, 0 */
            damage_motion_fill(buf, &c, c.l, c.t, c.r, c.b, tr->backdrop <= 15u ? tr->backdrop : 0u);
        else if (tr->backdrop == DMG_BACK_SELF)
            damage_motion_blit(buf, &c, c.l, c.t, ctx->texture_cache + (uint32_t)tr->cap4 * 4u, a[2], a[3], 0, 0);
        else if (tr->backdrop == DMG_BACK_NEW && shadow)                 /* C3 (§7.3): the shadow's own area, a byte copy */
            damage_copy_rect(buf, shadow, c.l, c.t, c.r, c.b);
        damage_eval *const pe = &ctx->eng_eval;        /* C3 F5: scratch (cfw_context.h), the word's holder's, one track at a time */
        if (!damage_motion_eval(ctx, in, t, k, pe)) continue;
        const damage_seg *g = &pe->g;
        int32_t x = pe->x[lens], y = pe->y, rows = 0, cols = 0;
        if (g->verb >= DMG_VERB_PIECES) {                                  /* C3 F3, F4 (§7.4-§7.6): damage_effects.c */
            damage_effects_paint(ctx, in, buf, shadow, t, k, lens, pe);
            continue;
        }
        if (g->verb == DMG_VERB_FILL) {
            damage_motion_fill(buf, &c, c.l, c.t, c.r, c.b, g->kind);
        } else if (g->verb == DMG_VERB_DRAW) {
            uint8_t lut[16];
            cfw_texture_make_lut((uint8_t)((g->opt & DMG_OPT_DRAW) | (uint32_t)pe->lvl), lut);
            rows = damage_motion_source(ctx, tr, pe, buf, &c, x, y, lut, (g->opt & CFW_TEXTURE_OPT_TRANSPARENT) != 0, shadow, lens,
                                        in->fast && krow ? krow + t * 8u + pe->seg : 0, &cols);
        } else {
            /* REVEAL: wipe — the source at rest, visible in the e rows or columns at its edge; slide — moved
             * in from the edge by F - e, visible in the same window */
            uint32_t edge = g->opt & 3u;
            int32_t F = pe->F, ex = pe->ext, gap = (g->opt & 4u) ? F - ex : 0;
            damage_clip w = c;
            int32_t lo, hi;
            if (edge == 0u)      { y -= gap; lo = pe->y;              hi = pe->y + ex; }
            else if (edge == 1u) { y += gap; lo = pe->y + pe->sh - ex; hi = pe->y + pe->sh; }
            else if (edge == 2u) { x -= gap; lo = pe->x[lens];        hi = pe->x[lens] + ex; }
            else                 { x += gap; lo = pe->x[lens] + pe->sw - ex; hi = pe->x[lens] + pe->sw; }
            if (edge < 2u) { if (lo > w.t) w.t = lo; if (hi < w.b) w.b = hi; }
            else           { if (lo > w.l) w.l = lo; if (hi < w.r) w.r = hi; }
            uint8_t ident[16];
            cfw_texture_make_lut(0x0fu, ident);           /* the source as stored: REVEAL has no level (§5.4) */
            if (w.l < w.r && w.t < w.b)
                damage_motion_source(ctx, tr, pe, buf, &w, x, y, g->kind == DMG_SRC_NEW ? 0 : ident, 0, shadow, lens,
                                     in->fast && krow ? krow + t * 8u + pe->seg : 0, &cols);
        }
        if (record) {
            tr->last.x[0] = pe->x[0]; tr->last.x[1] = pe->x[1]; tr->last.y = pe->y;
            tr->last.lvl = (uint8_t)pe->lvl; tr->last.ext = pe->ext; tr->last.h = (uint16_t)rows; tr->last.set = 1;
            tr->last.w = (uint16_t)(g->verb == DMG_VERB_DRAW ? cols : 0);   /* C3 F5: the width drawn (§7.5's restart) */
        }
    }
}

/* The `self` captures: this lens's area of each capturing track, as it is in the shadow when the PLAY
 * runs, into the cache at the track's cap4 as tight packed rows. Not a cache write: field 17 does not
 * count it; RIGHT's field-19 CRC covers it (§5.4). */
static void damage_motion_capture(customCfwContext *ctx, const uint8_t *shadow, const damage_instance *in, uint32_t lens) {
    for (uint32_t t = 0; t < in->tracks; t++) {
        const damage_track *tr = &in->track[t];
        if (tr->cap4 == DMG_NO_CAPTURE) continue;
        const uint16_t *a = tr->area[lens];
        uint32_t rb = ((uint32_t)a[2] + 1u) >> 1;
        uint8_t *dst = ctx->texture_cache + (uint32_t)tr->cap4 * 4u;
        for (uint32_t r = 0; r < a[3]; r++) {
            uint8_t *row = dst + r * rb;
            for (uint32_t q = 0; q < rb; q++) row[q] = 0;
            for (uint32_t q = 0; q < a[2]; q++) {
                uint8_t v = damage_get_nibble(shadow, DMG_STRIDE, (int32_t)(a[0] + q), (int32_t)(a[1] + r));
                row[q >> 1] = (uint8_t)(row[q >> 1] | ((q & 1u) ? v : (uint8_t)(v << 4)));
            }
        }
    }
}

/* The END CRC (§5.6): CRC-32 of this lens's shadow over the instance's areas, each area's tight packed
 * rows ((w+1)/2 bytes, high nibble first) in track order, taken right after the END write. RIGHT's is
 * the one the notify carries. */
static uint32_t damage_motion_end_crc(const uint8_t *shadow, const damage_instance *in, uint32_t lens) {
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t t = 0; t < in->tracks; t++) {
        const uint16_t *a = in->track[t].area[lens];
        for (uint32_t r = 0; r < a[3]; r++)
            for (uint32_t q = 0; q < a[2]; q += 2u) {
                uint32_t b = (uint32_t)damage_get_nibble(shadow, DMG_STRIDE, (int32_t)(a[0] + q), (int32_t)(a[1] + r)) << 4;
                if (q + 1u < a[2]) b |= damage_get_nibble(shadow, DMG_STRIDE, (int32_t)(a[0] + q + 1u), (int32_t)(a[1] + r));
                crc = damage_crc_table[(crc ^ b) & 15u] ^ (crc >> 4);
                crc = damage_crc_table[(crc ^ (b >> 4)) & 15u] ^ (crc >> 4);
            }
    }
    return ~crc;
}

/* C3 (§7.3): a track's box over both lenses (l, t, r, b) — its pair's x range on either lens, its one row range — and an
 * instance's owned rect: on one lens the bounding box of its tracks' rects there; over both lenses (`lens` 2) the bounding
 * box of its tracks' boxes, so the closes that meet by it decide alike on both lenses as §5.5's "meets" does. */
static void damage_track_box(const damage_track *p, uint32_t lens, int32_t *b) {
    int32_t l0 = p->area[0][0], l1 = p->area[1][0];
    b[0] = lens == 2u ? (l0 < l1 ? l0 : l1) : p->area[lens][0];
    b[2] = (lens == 2u ? (l0 > l1 ? l0 : l1) : p->area[lens][0]) + p->area[0][2];
    b[1] = p->area[0][1]; b[3] = b[1] + p->area[0][3];
}
static void damage_own_box(const damage_instance *in, uint32_t lens, int32_t *b) {
    b[0] = (int32_t)PANEL_W; b[1] = (int32_t)PANEL_H; b[2] = 0; b[3] = 0;
    for (uint32_t t = 0; t < in->tracks; t++) {
        int32_t q[4];
        damage_track_box(&in->track[t], lens, q);
        if (q[0] < b[0]) b[0] = q[0];
        if (q[1] < b[1]) b[1] = q[1];
        if (q[2] > b[2]) b[2] = q[2];
        if (q[3] > b[3]) b[3] = q[3];
    }
}
static int damage_boxes_meet(const int32_t *p, const int32_t *q) { return p[0] < q[2] && q[0] < p[2] && p[1] < q[3] && q[1] < p[3]; }

/* "Meets" (§5.5): the bounding boxes of two tracks' pairs intersect — one decision on both lenses. C3 (§7.3): an owning
 * instance meets another when the other's areas meet its owned rect; two owning instances meet when their owned rects
 * intersect (`owns` is read only on open instances and on a PLAY's or PLAY-AFTER's candidate, which carries it from just
 * before the step budget's close set on: damage_motion_check sets it there, the apply again before its close pass). */
static int damage_motion_areas_meet(const damage_instance *a, const damage_instance *b) {
    if (a->owns || b->owns) {
        int32_t oa[4], ob[4];
        if (a->owns && b->owns) { damage_own_box(a, 2u, oa); damage_own_box(b, 2u, ob); return damage_boxes_meet(oa, ob); }
        const damage_instance *o = a->owns ? a : b, *x = a->owns ? b : a;
        damage_own_box(o, 2u, oa);
        for (uint32_t j = 0; j < x->tracks; j++) {
            damage_track_box(&x->track[j], 2u, ob);
            if (damage_boxes_meet(oa, ob)) return 1;
        }
        return 0;
    }
    for (uint32_t i = 0; i < a->tracks; i++)
        for (uint32_t j = 0; j < b->tracks; j++) {
            const damage_track *p = &a->track[i], *q = &b->track[j];
            int32_t pl = p->area[0][0] < p->area[1][0] ? p->area[0][0] : p->area[1][0];
            int32_t pr = (p->area[0][0] > p->area[1][0] ? p->area[0][0] : p->area[1][0]) + p->area[0][2];
            int32_t ql = q->area[0][0] < q->area[1][0] ? q->area[0][0] : q->area[1][0];
            int32_t qr = (q->area[0][0] > q->area[1][0] ? q->area[0][0] : q->area[1][0]) + q->area[0][2];
            int32_t pt = p->area[0][1], pb = pt + p->area[0][3], qt = q->area[0][1], qb = qt + q->area[0][3];
            if (pl < qr && ql < pr && pt < qb && qt < pb) return 1;
        }
    return 0;
}

/* A track's start state (C1-decisions A.13): its first non-WAIT segment at j = 0, the parameters in
 * force. Unset when it has none. */
static void damage_motion_start_state(customCfwContext *ctx, const damage_instance *in, uint32_t t, damage_track_state *st) {
    const damage_track *tr = &in->track[t];
    st->set = 0;
    for (uint32_t s = 0; s < tr->segs; s++) {
        if (damage_motion_segp(ctx, in, tr, s)[0] == DMG_VERB_WAIT) continue;
        damage_eval e;
        damage_motion_value(ctx, in, t, s, 0, 0, &e);
        st->x[0] = e.x[0]; st->x[1] = e.x[1]; st->y = e.y; st->lvl = (uint8_t)e.lvl; st->ext = e.ext; st->set = 1;
        int32_t w = 0, h = 0;                                     /* C2: a DRAW's rows, as damage_motion_source draws them */
        if (e.g.verb == DMG_VERB_DRAW) damage_motion_source_size(ctx, tr, &e.g, &w, &h, in->fast);
        st->h = (uint16_t)(e.g.verb != DMG_VERB_DRAW ? 0 : e.H ? e.H : h);
        st->w = (uint16_t)(e.g.verb != DMG_VERB_DRAW ? 0 : e.W ? e.W : w);   /* C3 F5: and its columns */
        return;
    }
}

/* ---- mode 26 -------------------------------------------------------------------------------------- */

typedef struct {
    uint32_t sub, slot;
    uint32_t seq, list, cursor, age;   /* C2: COMMIT, DISCARD, SETTLE (§6.5) */
    uint32_t after;                    /* C3 F5: PLAY-AFTER's `after` slot (§7.7) */
    damage_instance cand;     /* PLAY: the instance to open; RETARGET: the slot's, walked with its new P; COMMIT: its program */
} damage_motion_msg;

/* A CLOSE, and an unknown sub (3..255), are 3 bytes, as §4 holds mode 23's other subs ("3 for any other
 * sub (1)"); an unknown sub of the right length is then refused for its value (12), with no slot in its
 * notify body (C1-R1 item 8). */
static uint32_t damage_motion_need(const uint8_t *src, uint32_t srclen) {
    if (srclen < 2u) return 2u;
    if (src[1] == DMG_MOTION_PLAY) return DMG_MOTION_PLAY_LEN;
    if (src[1] == DMG_MOTION_RETARGET) return DMG_MOTION_RETARGET_LEN;
    if (src[1] == DMG_MOTION_COMMIT) return DMG_MOTION_COMMIT_LEN;
    if (src[1] == DMG_MOTION_DISCARD) return DMG_MOTION_DISCARD_LEN;
    if (src[1] == DMG_MOTION_SETTLE) return DMG_MOTION_SETTLE_LEN;
    if (src[1] == DMG_MOTION_PLAY_AFTER) return DMG_MOTION_PLAY_AFTER_LEN;   /* C3 F5 */
    if (src[1] == DMG_MOTION_PULSE) return DMG_MOTION_PULSE_LEN;             /* C4 F3 */
    return DMG_MOTION_CLOSE_LEN;
}

/* Before the word: no shadow (4, A.6) -> length (1) -> a self-test step (8) -> the lease (3). A step's
 * own list refuses mode 26 before it gets here (zlib_glue.c damage_step_mode_ok); this is the re-check
 * on the byte that dispatches, as mode 25's. */
static int damage_motion_gate(customCfwContext *ctx, const uint8_t *shadow, const uint8_t *src, uint32_t srclen) {
    if (shadow == 0) { damage_refuse(src, DMG_REF_NO_SHADOW); return -1; }
    if (srclen != damage_motion_need(src, srclen)) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
    if (ctx->dmg_st_active) { damage_refuse(src, DMG_REF_MODE); return -1; }
    if (!cfw_fb_lease_active()) { damage_refuse(src, DMG_REF_NO_LEASE); return -1; }
    return 0;
}

/* The word, claimed after the lease check (§5.11 row 3): the ui_task's claim cannot fail on the glasses
 * (the copy hook never blocks while it holds it); refused (14) if it ever does, as the cache writes. */
static int damage_motion_claim(customCfwContext *ctx, const uint8_t *src) {
    if (!damage_engine_claim(ctx)) { damage_refuse(src, DMG_REF_BUSY); return -1; }
    return 0;
}

/* The candidate: a PLAY's own fields, or a copy of the slot's instance with the RETARGET's P. */
static void damage_motion_prepare(customCfwContext *ctx, const uint8_t *src, damage_motion_msg *m) {
    damage_instance *c = &m->cand;
    if (m->sub == DMG_MOTION_PLAY) {
        bzero((uint8_t *)c, sizeof *c);
        c->period = src[3]; c->prog4 = (uint16_t)rd16(src + 4); c->tag = (uint16_t)rd16(src + 6);
        c->cap4 = (uint16_t)rd16(src + 8);
        for (uint32_t i = 0; i < 4u; i++) c->param[i] = (int16_t)rd16(src + 10u + 2u * i);
    } else if (m->sub == DMG_MOTION_PLAY_AFTER) {       /* C3 F5 (§7.7): a PLAY's fields with `after` for cap4 */
        bzero((uint8_t *)c, sizeof *c);
        c->period = src[3]; c->prog4 = (uint16_t)rd16(src + 4); c->tag = (uint16_t)rd16(src + 6);
        for (uint32_t i = 0; i < 4u; i++) c->param[i] = (int16_t)rd16(src + 9u + 2u * i);
    } else {
        damage_motion_copy(c, &ctx->eng_inst[m->slot], sizeof *c);
        for (uint32_t i = 0; i < 4u; i++) c->param[i] = (int16_t)rd16(src + 3u + 2u * i);
    }
}

/* RETARGET's shape (C1-R1 item 9): every track of the instance's own program is [WAIT], [one non-WAIT] or
 * [WAIT, one non-WAIT] — no trailing WAIT, no second move. Read from the program the instance was opened
 * (or last retargeted) with, which its walk validated then and which no cache write has met since (one
 * that met it closed the instance: 16); a verb is never substituted, so the answer is the same for any P
 * and needs no new walk. With no cache an instance cannot be open (every release point that takes the
 * cache ends them all); the walk would refuse it (5). */
static int damage_motion_shape(customCfwContext *ctx, const damage_instance *in) {
    if (ctx->texture_cache == 0) return 1;
    /* C3 (§7.2): an OWN program — and with it every `new` source or backdrop, which the walk takes only in one */
    if (in->pflags & DMG_PROG_OWN) return 0;
    for (uint32_t t = 0; t < in->tracks; t++) {
        const damage_track *tr = &in->track[t];
        const uint8_t *sp = damage_motion_segp(ctx, in, tr, 0), *sq = damage_motion_segp(ctx, in, tr, 1);
        if (tr->segs > 2u) return 0;
        if (tr->segs == 2u && (sp[0] != DMG_VERB_WAIT || sq[0] == DMG_VERB_WAIT)) return 0;
        for (uint32_t s = 0; s < tr->segs; s++)
            if (damage_motion_segp(ctx, in, tr, s)[0] >= DMG_VERB_PIECES) return 0;   /* C3: a PIECES, SHRINK or GLYPHS segment */
    }
    return 1;
}

/* The slots a PLAY or PLAY-AFTER of `c` into `slot` closes (§5.6, §7.7): the slot's instance, every open instance whose
 * areas meet c's (an owner by its owned rect), every one whose read ranges meet c's capture range — except, for a
 * PLAY-AFTER, an owning instance in its `after` slot (`keep`; DMG_MOTION_ALL for none). A fire's close set is the same
 * with no capture range (damage_input.c). The step budget reads it before the apply closes it (§7.12). */
static uint32_t damage_motion_closes(customCfwContext *ctx, const damage_instance *c, uint32_t slot, uint32_t keep) {
    uint32_t mask = 0;
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
        const damage_instance *o = &ctx->eng_inst[i];
        if (o->state == DMG_INST_EMPTY || (i == keep && o->owns)) continue;
        if (i == slot || damage_motion_areas_meet(o, c) || damage_ranges_meet(c->cap_lo, c->cap_hi, o->first_lo, o->first_hi) ||
            damage_ranges_meet(c->cap_lo, c->cap_hi, o->cap_lo, o->cap_hi)) mask |= 1u << i;
    }
    return mask;
}

/* C3 F5 (§7.12): the step budget's sum. Every slot of this lens drawing once the operation's closes (`closes`) are done, each
 * by the C its own walk kept, the candidate `c` (opened into or restarting `slot`) by its new C; an instance waits on
 * another when it is a PLAY-AFTER whose `after` slot holds that other's recorded triple (the candidate PLAY-AFTER on the
 * owner in `after` it will record, when that one draws); each counts f(i) = max(C_i, Σ f(w) over the instances waiting on
 * i), the sum over those that wait on none (a cycle, which only a reused tag makes, is cut at its lowest slot: that slot's own wait is dropped, the others keep theirs). 64-bit, against the cap.
 * A version-1 program is not refused (its C is kept and counts in others' sums). */
static uint64_t damage_budget_C(const damage_instance *in) { return (uint64_t)in->cost[0] | ((uint64_t)in->cost[1] << 32); }
static int damage_budget_ok(customCfwContext *ctx, const damage_instance *c, uint32_t slot, uint32_t closes) {
    if (c->version != 2u) return 1;
    uint64_t C[DMG_ENG_SLOTS], f[DMG_ENG_SLOTS], total = 0;
    int32_t on[DMG_ENG_SLOTS];
    uint32_t member = 0;
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
        const damage_instance *o = i == slot ? c : &ctx->eng_inst[i];
        on[i] = -1;
        if (i != slot && (o->state != DMG_INST_DRAWING || ((closes >> i) & 1u))) continue;
        C[i] = damage_budget_C(o);
        member |= 1u << i;
    }
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
        const damage_instance *o = i == slot ? c : &ctx->eng_inst[i];
        uint32_t a = o->after;
        if (!((member >> i) & 1u) || !o->by_after || a >= DMG_ENG_SLOTS || !((member >> a) & 1u)) continue;
        const damage_instance *w = a == slot ? c : &ctx->eng_inst[a];
        if (i == slot ? w->owns != 0u : (w->tag == o->after_tag && w->ordinal == o->after_ordinal)) on[i] = (int32_t)a;
    }
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {                     /* a cycle (a reused tag): cut at its lowest slot only */
        int32_t j = on[i];
        for (uint32_t n = 0; n < DMG_ENG_SLOTS && j >= 0 && j != (int32_t)i; n++) j = on[j];
        if (j == (int32_t)i) on[i] = -1;
    }
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) f[i] = (member >> i) & 1u ? C[i] : 0u;
    for (uint32_t n = 0; n < DMG_ENG_SLOTS; n++)                       /* chains are at most four long */
        for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
            if (!((member >> i) & 1u)) continue;
            uint64_t s = 0;
            for (uint32_t w = 0; w < DMG_ENG_SLOTS; w++) if (on[w] == (int32_t)i) s += f[w];
            f[i] = s > C[i] ? s : C[i];
        }
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) if (((member >> i) & 1u) && on[i] < 0) total += f[i];
    return total <= DMG_BUDGET_CAP;
}

/* C2 (FIRMWARE.md §6.5): COMMIT's, DISCARD's and SETTLE's values (12: slot 0..3, also 0xFF for DISCARD and
 * SETTLE; list 0..3, also 0xFF none for DISCARD and SETTLE; a named list's cursor below its count), then
 * COMMIT's program: the walk (5; `self` 5) -> areas (2) -> a `none` backdrop's area (2) -> step values (12).
 *   [26][3] COMMIT   slot u8 · S u16 · list u8 · cursor u16 · prog u16 · P0..P3 s16          (18 B)
 *   [26][4] DISCARD  slot u8 (0xFF all) · S u16 · list u8 (0xFF none) · cursor u16           (8 B)
 *   [26][5] SETTLE   slot u8 (0xFF all) · S u16 · list u8 (0xFF none) · cursor u16 · age u16 (10 B) */
static int damage_motion_check_answer(customCfwContext *ctx, const uint8_t *src, damage_motion_msg *m, uint32_t flags) {
    uint32_t commit = m->sub == DMG_MOTION_COMMIT;
    m->seq = rd16(src + 3); m->list = src[5]; m->cursor = rd16(src + 6);
    m->age = m->sub == DMG_MOTION_SETTLE ? rd16(src + 8) : 0u;
    if (m->slot >= DMG_ENG_SLOTS && (commit || m->slot != DMG_MOTION_ALL)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (m->list >= DMG_BIND_LISTS && (commit || m->list != DMG_MOTION_NO_LIST)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (m->list < DMG_BIND_LISTS && m->cursor >= (ctx->bind_live ? ctx->bind_list[m->list].count : 0u)) { damage_refuse(src, DMG_REF_VALUE); return -1; }   /* the empty table: count 0 (C2-decisions I.1) */
    if (!commit) return 0;
    damage_instance *c = &m->cand;
    bzero((uint8_t *)c, sizeof *c);
    c->prog4 = (uint16_t)rd16(src + 8);
    for (uint32_t i = 0; i < 4u; i++) c->param[i] = (int16_t)rd16(src + 10u + 2u * i);
    if (!damage_motion_walk_as(ctx, c, DMG_WALK_NAMES | DMG_WALK_KEEP | ((flags & DMG_FLAG_EFFECTS) ? DMG_WALK_EFFECTS : 0u))) { damage_refuse(src, DMG_REF_RECORD); return -1; }   /* C3 F5: a version-2 program keeps its starts (the fast path's END) */
    if (damage_motion_has_self(ctx, c)) { damage_refuse(src, DMG_REF_RECORD); return -1; }
    if (!damage_motion_areas(c)) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }
    if (!damage_motion_backdrops(ctx, c)) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }
    if (!damage_motion_values(ctx, c)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    /* C3 F5 (§7.12): a COMMIT of a version-2 program opens no instance: its program's own C against the cap (12) */
    if (c->version == 2u && damage_budget_C(c) > DMG_BUDGET_CAP) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    return 0;
}

/* ---- C4 F3 (Damage FIRMWARE.md §8.6): PULSE, mode 26 sub 9 ---------------------------------------------------------------
 *   [26][9] t0 s32 · period u32 · count u16 · depth s8 · attack u8 · decay u16   (16 B with the header, little-endian)
 * After mode 26's prefix (8, 4, 1, 3, 14, 9, 15): flag bit 7 PULSE (15, from the flags read once under the word) -> the
 * values (12) -> the thread and its flags at first use (11), as a PLAY's. Count 0 clears the schedule and its other fields
 * are not read. The values: count 0..256; t0 -65,536..65,536 ticks; period 87,552..1,048,576 (ticks x 256: 342..4,096
 * ticks a beat, at most three beats a second); depth -25..-1 or 1..25; decay >= 1; attack + decay <= period / 256 (a swell
 * ends before the next beat); and t0 + (count - 1)·period / 256 + attack + decay <= 90,000 — a schedule ends within one
 * lease period (the firmware's 90,000-tick expiry, FIRMWARE.md §8.6; FORK.md §3.1: a phone that is gone leaves stock
 * behaviour within 90 s), so the engine thread reads no lease. (count - 1)·period <= 255·2^20 fits u32. */
#define DMG_PULSE_COUNT_MAX   256u
#define DMG_PULSE_T0_MAX      65536
#define DMG_PULSE_PERIOD_MIN  87552u           /* 342 ticks x 256 */
#define DMG_PULSE_PERIOD_MAX  1048576u         /* 4,096 ticks x 256 */
#define DMG_PULSE_DEPTH_MAX   25
#define DMG_PULSE_END_MAX     90000            /* ticks: one lease period (op 5's 90,000-tick expiry) */

static int damage_pulse_values(const uint8_t *src) {
    uint32_t count = rd16(src + 10);
    if (count > DMG_PULSE_COUNT_MAX) return 0;
    if (count == 0u) return 1;                                                /* the other fields are not read */
    int32_t t0 = (int32_t)rd32(src + 2), depth = (int8_t)src[12];
    uint32_t period = rd32(src + 6), attack = src[13], decay = rd16(src + 14);
    if (t0 < -DMG_PULSE_T0_MAX || t0 > DMG_PULSE_T0_MAX) return 0;
    if (period < DMG_PULSE_PERIOD_MIN || period > DMG_PULSE_PERIOD_MAX) return 0;
    if (depth == 0 || depth < -DMG_PULSE_DEPTH_MAX || depth > DMG_PULSE_DEPTH_MAX) return 0;
    if (decay < 1u) return 0;
    if (attack + decay > period / 256u) return 0;
    if (t0 + (int32_t)((count - 1u) * period / 256u) + (int32_t)(attack + decay) > DMG_PULSE_END_MAX) return 0;
    return 1;
}

static int damage_pulse_check(customCfwContext *ctx, const uint8_t *src, uint32_t flags) {
    if (!(flags & DMG_FLAG_PULSE)) { damage_refuse(src, DMG_REF_FLAG); return -1; }
    if (!damage_pulse_values(src)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    /* 11; written apart from the PLAY's line, which tools/mutate.py's order entries name */
    if (damage_engine_start(ctx) == 0) { damage_refuse(src, DMG_REF_NO_MEMORY); return -1; }
    return 0;
}

/* Accepted, under the word: count >= 1 replaces the schedule whole, T0 = this handling's tick + t0 (u32, wrapping); count
 * 0 clears it. PULSE draws nothing and asks for no present; the thread's wake follows the let-down (damage_op_motion). */
static void damage_pulse_take(customCfwContext *ctx, const uint8_t *src) {
    damage_pulse_put(ctx, rd16(src + 10), FW_MS_TICK + rd32(src + 2), rd32(src + 6), src[12], src[13], rd16(src + 14));
}

/* Under the word: DRAW2 (9) -> ENGINE (15) -> slot, period (12; an unknown sub too; no range on P0..P3,
 * A.10) -> RETARGET of an empty slot (16) -> RETARGET's shape, from the instance's program (12, C1-R1
 * item 9) -> the record walk (5) -> areas (2) -> `none` backdrops (2) ->
 * the values after substitution (12) -> a PLAY's capture range (5) / a RETARGET's new first range
 * against the capture range (5) -> the thread and its flags at first use (11). Only then is anything
 * closed, captured or written. */
static int damage_motion_check(customCfwContext *ctx, const uint8_t *src, damage_motion_msg *m) {
    uint32_t flags = ctx->dmg_flags;                     /* read once per message (§5.8) */
    if (!(flags & DMG_FLAG_DRAW2)) { damage_refuse(src, DMG_REF_DRAW2); return -1; }
    if (!(flags & DMG_FLAG_ENGINE)) { damage_refuse(src, DMG_REF_FLAG); return -1; }
    if (m->sub == DMG_MOTION_PULSE) return damage_pulse_check(ctx, src, flags);   /* C4 F3 (§8.6): 15, 12, 11 */
    uint32_t after = m->sub == DMG_MOTION_PLAY_AFTER;    /* C3 F5 (§7.7) */
    if (m->sub > DMG_MOTION_SETTLE && !after) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (m->sub == DMG_MOTION_CLOSE && m->slot >= DMG_ENG_SLOTS && m->slot != DMG_MOTION_ALL) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (m->sub == DMG_MOTION_CLOSE) return 0;
    if (m->sub >= DMG_MOTION_COMMIT && !after) return damage_motion_check_answer(ctx, src, m, flags);   /* C2: BIND is not checked (§6.5) */
    if (after && !(flags & DMG_FLAG_EFFECTS)) { damage_refuse(src, DMG_REF_FLAG); return -1; }   /* C3 F5: EFFECTS (15) */
    if (m->slot >= DMG_ENG_SLOTS) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if ((m->sub == DMG_MOTION_PLAY || after) && (src[3] < DMG_PERIOD_MIN || src[3] > DMG_PERIOD_MAX)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    m->after = after ? src[8] : DMG_MOTION_ALL;
    if (after && (m->after >= DMG_ENG_SLOTS || m->after == m->slot)) { damage_refuse(src, DMG_REF_VALUE); return -1; }   /* 12 */
    if (m->sub == DMG_MOTION_RETARGET && ctx->eng_inst[m->slot].state == DMG_INST_EMPTY) { damage_refuse(src, DMG_REF_NO_INSTANCE); return -1; }
    if (m->sub == DMG_MOTION_RETARGET && !damage_motion_shape(ctx, &ctx->eng_inst[m->slot])) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    damage_motion_prepare(ctx, src, m);
    /* C3 F2 (§7.12): the path is the instance's — a PLAY chooses it by the EFFECTS value this message read; a RETARGET keeps
     * the instance's (its walk validates; its keep is recomputed at the apply, over the restart's states) */
    uint32_t opens = m->sub == DMG_MOTION_PLAY || after;
    if (opens) m->cand.fast = (uint8_t)DMG_FAST_CHOICE((flags & DMG_FLAG_EFFECTS) != 0u);
    uint32_t use = DMG_WALK_NAMES | ((flags & DMG_FLAG_EFFECTS) ? DMG_WALK_EFFECTS : 0u) | (opens ? DMG_WALK_OWN_OK | DMG_WALK_KEEP : 0u);
    if (!damage_motion_walk_as(ctx, &m->cand, use)) { damage_refuse(src, DMG_REF_RECORD); return -1; }
    if (!damage_motion_areas(&m->cand)) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }
    if (!damage_motion_backdrops(ctx, &m->cand)) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }
    if (after && !(m->cand.pflags & DMG_PROG_OWN)) { damage_refuse(src, DMG_REF_VALUE); return -1; }   /* C3 F5: OWN (12) */
    if (!damage_motion_values(ctx, &m->cand)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    /* the capture range (5); C3 F5: a PLAY-AFTER's too — an OWN program has no `self`, and this marks each track as capturing
     * nothing (the apply's capture pass reads the mark). Computed before the step budget, whose close set reads it, and
     * refused after it, in §7.2's order */
    uint32_t cap_ok = !opens || damage_motion_captures(ctx, &m->cand);
    /* C3 F5 (§7.12): the step budget (12) — a PLAY's or PLAY-AFTER's close set leaves, a RETARGET restarts its own slot */
    if (m->cand.by_after == 0u && after) m->cand.by_after = 1u;        /* the candidate records `after` at its apply */
    if (after) m->cand.after = (uint8_t)m->after;
    /* C3 X2 (§7.3, §7.12; V1F A-1): an OWN program being opened meets by its meeting box from its close pass on — set its
     * owns mark before the budget's close set is built, as the apply sets it before its own, so both decide alike */
    if (opens) m->cand.owns = (m->cand.pflags & DMG_PROG_OWN) ? 1u : 0u;
    if (!damage_budget_ok(ctx, &m->cand, m->slot, opens ? damage_motion_closes(ctx, &m->cand, m->slot, m->after) : 0u)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (!cap_ok) { damage_refuse(src, DMG_REF_RECORD); return -1; }
    if (m->sub == DMG_MOTION_RETARGET && damage_ranges_meet(m->cand.first_lo, m->cand.first_hi, m->cand.cap_lo, m->cand.cap_hi)) { damage_refuse(src, DMG_REF_RECORD); return -1; }
    if (!damage_engine_start(ctx)) { damage_refuse(src, DMG_REF_NO_MEMORY); return -1; }
    return 0;
}

/* Accepted, still under the word. CLOSE empties its slot (or all). PLAY closes the slot's instance, every
 * open instance whose areas meet this one's and every one whose read ranges meet the capture range, then
 * writes the captures. RETARGET keeps each track's restart state (the state this lens last drew, or with
 * nothing drawn its start state, A.13). Both write END into the shadow, take the END CRC and open the
 * instance at step 1 now (t0, d = 0; ordinal 0, or + 1). The state word is written last. */
static void damage_motion_apply(customCfwContext *ctx, uint8_t *shadow, damage_motion_msg *m, cfw_rectlist *rl) {
    uint32_t lens = damage_lens();
    if (m->sub == DMG_MOTION_CLOSE) {
        for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++)
            if (m->slot == DMG_MOTION_ALL || m->slot == i) damage_motion_close(ctx, i);
        return;
    }
    damage_instance *c = &m->cand, *in = &ctx->eng_inst[m->slot];
    uint32_t ta = 0, later = 0;                           /* C3 F5: a PLAY-AFTER's t0 after a drawing owner's last step */
    if (m->sub == DMG_MOTION_PLAY || m->sub == DMG_MOTION_PLAY_AFTER) {
        c->owns = (c->pflags & DMG_PROG_OWN) ? 1u : 0u;  /* C3 (§7.3): it meets by its owned rect from its close pass on */
        if (c->owns) ctx->eng_live_shadow = shadow;      /* C3: the live pointer (this task's read of the container), as its
                                                          * own present_shadow will publish it a moment later */
        uint32_t closes = damage_motion_closes(ctx, c, m->slot, m->after);
        for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++)
            if (closes & (1u << i)) damage_motion_close(ctx, i);
        damage_motion_capture(ctx, shadow, c, lens);
        c->ordinal = 0;
        c->after = 0xFFu;
        if (m->sub == DMG_MOTION_PLAY_AFTER) {
            /* C3 F5 (§7.7): an owner in slot `after` (drawing or done, kept by the close pass) is recorded — its (slot, tag,
             * ordinal) — and t0 is the later of now and its t0 + T·P when it is drawing (signed), now when it is done */
            const damage_instance *o = &ctx->eng_inst[m->after];
            c->by_after = 1u;
            if (o->state != DMG_INST_EMPTY && o->owns) {
                c->after = (uint8_t)m->after; c->after_tag = o->tag; c->after_ordinal = o->ordinal;
                ta = o->t0 + (uint32_t)o->T * o->period;
                later = o->state == DMG_INST_DRAWING;
            }
        }
    } else {
        for (uint32_t t = 0; t < c->tracks; t++) {
            const damage_track *ot = &in->track[t];
            if (ot->last.set) c->track[t].from = ot->last;
            else if (!(in->ordinal != 0u && ot->from.set)) damage_motion_start_state(ctx, in, t, &c->track[t].from);
        }
        c->ordinal = in->ordinal + 1u;
    }
    for (uint32_t t = 0; t < c->tracks; t++) c->track[t].last.set = 0;
    c->d = 0; c->drawn = 0; c->folded = 0; c->step_us_max = 0;
    c->state = DMG_INST_EMPTY;
    /* END, into the shadow — C3 (§7.3): an OWN program writes nothing there; its CRC is the shadow's over its areas right
     * after the message's closes */
    if (c->fast && m->sub == DMG_MOTION_RETARGET) damage_fast_rekeep(ctx, c);   /* C3 F2: over the restart's states (§7.12) */
    if (!c->owns) damage_motion_paint(ctx, c, shadow, 0, c->T, lens, 0, ctx->eng_start[DMG_KEEP_CAND]);
    c->end_crc = damage_motion_end_crc(shadow, c, lens);
    c->t0 = FW_MS_TICK;
    if (later && (int32_t)(ta - c->t0) > 0) c->t0 = ta;   /* the later of now and t0_a + T_a·P_a, signed (§7.7) */
    in->state = DMG_INST_EMPTY;
    damage_motion_copy(in, c, sizeof *in);
    if (c->fast) damage_motion_copy(ctx->eng_start[m->slot], ctx->eng_start[DMG_KEEP_CAND], sizeof ctx->eng_start[0]);   /* C3 F2 */
    in->state = DMG_INST_DRAWING;
    for (uint32_t t = 0; t < c->tracks; t++)
        rl_add(rl, c->track[t].area[lens][0], c->track[t].area[lens][1], c->track[t].area[lens][2], c->track[t].area[lens][3]);
}

/* ---- C2: the phone's answers (FIRMWARE.md §6.5), accepted, under the word ------------------------------
 * Keyed by S as a signed 16-bit difference (it wraps). Each close goes through damage_motion_close: a drawing
 * instance's outcome-1 body captured, a done one emptied silently, the stale mark set. Returns whether the message
 * presents: COMMIT and DISCARD always; SETTLE only when it stopped one. */

/* A local instance tagged at or after S in slot i (the comparison DISCARD and SETTLE key on). */
static int damage_motion_local_from(const damage_instance *o, uint32_t seq) {
    return o->state != DMG_INST_EMPTY && o->local && (int16_t)(uint16_t)(o->tag - seq) >= 0;
}

/* COMMIT: PLAY's close pass over the OTHER slots; END(prog, P) into the shadow, always, and RIGHT's CRC right
 * after it; in its slot the local instance tagged S becomes ordinary (a drawing one runs on to step T and sends
 * its own outcome-0 body carrying this CRC; a holding one turns done, no body), a local one tagged newer is left
 * drawing, anything else is closed; the list's cursor := COMMIT's only when S is the list's newest fire; one
 * outcome-3 body (fields 6, 7, 9 the adopted instance's, 0 when none was adopted). */
static void damage_motion_commit(customCfwContext *ctx, uint8_t *shadow, damage_motion_msg *m, cfw_rectlist *rl) {
    uint32_t lens = damage_lens(), slot = m->slot;
    damage_instance *c = &m->cand, *in = &ctx->eng_inst[slot];
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++)
        if (i != slot && ctx->eng_inst[i].state != DMG_INST_EMPTY && damage_motion_areas_meet(&ctx->eng_inst[i], c))
            damage_motion_close(ctx, i);
    /* END, into the shadow. A COMMIT opens no instance: a version-1 program on C2's path; C3 F5: a version-2 one on the fast
     * path (its two-axis draw and window are the fast path's) from the starts its walk kept in the candidate row */
    damage_motion_paint(ctx, c, shadow, 0, c->T, lens, 0, c->fast ? ctx->eng_start[DMG_KEEP_CAND] : 0);
    uint32_t crc = damage_motion_end_crc(shadow, c, lens);
    damage_motion_note *n = &ctx->eng_commit[slot];
    n->drawn = 0; n->folded = 0; n->us = 0;
    if (in->state != DMG_INST_EMPTY && in->local && in->tag == (uint16_t)m->seq) {
        n->drawn = in->drawn; n->folded = in->folded; n->us = in->step_us_max;
        in->local = 0;
        in->end_crc = crc;
        if (in->state == DMG_INST_DRAWING && in->d >= in->T) in->state = DMG_INST_DONE;   /* it held step T */
        ctx->dmg_panel_stale = 1;
    } else if (!(in->state != DMG_INST_EMPTY && in->local && (int16_t)(uint16_t)(in->tag - m->seq) > 0)) {
        damage_motion_close(ctx, slot);
    }
    damage_bind_list *L = &ctx->bind_list[m->list];
    if (L->has_newest && L->newest == (uint16_t)m->seq) L->cursor = (uint16_t)m->cursor;
    n->seq = __atomic_add_fetch(&ctx->eng_seq, 1u, __ATOMIC_SEQ_CST);
    n->slot = (uint8_t)slot; n->tag = (uint16_t)m->seq; n->outcome = 3u; n->ordinal = 0u; n->crc = crc;
    n->reason = 0u; n->uptime = FW_MS_TICK; n->has = 3u;
    ctx->eng_commit_mask = (uint8_t)(ctx->eng_commit_mask | (1u << slot));
    for (uint32_t t = 0; t < c->tracks; t++)
        rl_add(rl, c->track[t].area[lens][0], c->track[t].area[lens][1], c->track[t].area[lens][2], c->track[t].area[lens][3]);
}

/* DISCARD: in each named slot every local instance tagged at or after S stops (outcome 1 drawing or holding; a
 * done one emptied silently); ordinary ones are untouched; the named list's cursor is set (clearing lost). */
static void damage_motion_discard(customCfwContext *ctx, damage_motion_msg *m) {
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++)
        if ((m->slot == DMG_MOTION_ALL || m->slot == i) && damage_motion_local_from(&ctx->eng_inst[i], m->seq))
            damage_motion_close(ctx, i);
    if (m->list != DMG_MOTION_NO_LIST) ctx->bind_list[m->list].cursor = (uint16_t)m->cursor;
}

/* SETTLE: in each named slot a local instance tagged at or after S that has held its last step for at least
 * `age` OS ticks — d = T and now - (t0 + (T-1)·P) >= age, an unsigned 32-bit difference — stops (outcome 1);
 * drawing, younger and ordinary ones are untouched; then the named list's cursor is set (clearing lost) unless
 * a local instance tagged at or after S still draws in a named slot. Returns 1 when it stopped one. */
static uint32_t damage_motion_settle(customCfwContext *ctx, damage_motion_msg *m) {
    uint32_t now = FW_MS_TICK, stopped = 0, drawing = 0;
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
        damage_instance *o = &ctx->eng_inst[i];
        if (m->slot != DMG_MOTION_ALL && m->slot != i) continue;
        if (o->state != DMG_INST_DRAWING || !damage_motion_local_from(o, m->seq) || o->d != o->T) continue;
        if ((uint32_t)(now - (o->t0 + (uint32_t)(o->T - 1u) * o->period)) < m->age) continue;
        damage_motion_close(ctx, i);
        stopped = 1;
    }
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++)
        if ((m->slot == DMG_MOTION_ALL || m->slot == i) && ctx->eng_inst[i].state == DMG_INST_DRAWING &&
            damage_motion_local_from(&ctx->eng_inst[i], m->seq)) drawing = 1;
    if (m->list != DMG_MOTION_NO_LIST && !drawing) ctx->bind_list[m->list].cursor = (uint16_t)m->cursor;
    return stopped;
}

/* Mode 26 (§5.5), from image_dispatch: `present` 1 at the top level, 0 inside a batch (the batch then
 * presents). A PLAY or RETARGET presents its END (step 1 is drawn by that present's copy hook, F2b).
 * An accepted CLOSE presents like every gated message — alone its own present, in a batch the batch's —
 * and a CLOSE that ended an open instance has set the stale mark (damage_motion_close), so that present
 * goes whole: the lens shows the shadow's END, never a mid-motion step the phone no longer expects
 * (C1-R1 item 1). Every refusal records its reason and captures an outcome-2 notify; every exit after
 * the claim lets the word down, and the word goes down before any present is queued. The notifies go
 * at the end of image_worker. */
static int damage_op_motion(uint8_t *state, const uint8_t *src, uint32_t srclen, int present, void *rl_) {
    cfw_rectlist *rl = (cfw_rectlist *)rl_;
    customCfwContext *ctx = getCustomCfwContext();
    if (ctx == 0 || src == 0 || srclen < 1u) return -1;
    uint8_t *shadow = cfw_shadow_buffer(state);
    if (damage_motion_gate(ctx, shadow, src, srclen) != 0) { damage_motion_refused(ctx, src, srclen); return -1; }
    if (damage_motion_claim(ctx, src) != 0) { damage_motion_refused(ctx, src, srclen); return -1; }
    damage_motion_msg m;
    m.sub = src[1];
    m.slot = srclen >= 3u ? src[2] : 0xFFu;
    if (damage_motion_check(ctx, src, &m) != 0) {
        damage_engine_letdown(ctx);
        damage_motion_refused(ctx, src, srclen);
        return -1;
    }
    uint32_t show = 1;
    if (m.sub == DMG_MOTION_COMMIT) damage_motion_commit(ctx, shadow, &m, rl);
    else if (m.sub == DMG_MOTION_DISCARD) damage_motion_discard(ctx, &m);
    else if (m.sub == DMG_MOTION_SETTLE) show = damage_motion_settle(ctx, &m);
    else if (m.sub == DMG_MOTION_PULSE) {                   /* C4 F3: no present (§8.6); F3X: at the top level, no stale mark */
        damage_pulse_take(ctx, src);
        show = 0;
        if (present) rl->draws_nothing = 1;
    }
    else damage_motion_apply(ctx, shadow, &m, rl);
    damage_engine_letdown(ctx);
    /* a PLAY or RETARGET opened an instance: the thread replans whether or not this message's own present
     * is queued (§5.2); from a task the set does not go through a queue and cannot fail for one (V, §5.2).
     * A CLOSE, COMMIT, DISCARD or SETTLE opened nothing (and may come before any PLAY made the flags). */
    if (m.sub == DMG_MOTION_PLAY || m.sub == DMG_MOTION_RETARGET || m.sub == DMG_MOTION_PLAY_AFTER) DMG_OS_FLAGS_SET(ctx->eng_flags, DMG_ENG_FLAG_BIT);
    /* C4 F3 (§8.6): a PULSE (count 0 too) wrote the schedule; the thread evaluates it at the wake this gives */
    if (m.sub == DMG_MOTION_PULSE) DMG_OS_FLAGS_SET(ctx->eng_flags, DMG_ENG_FLAG_BIT);
    /* a SETTLE that stopped nothing queues no present: the image worker marks the panel stale (§6.5) */
    if (present && show) present_shadow(state, PANEL_W, PANEL_H, rl);
    return 0;
}


/* ==== F2b: the engine's clock — the plan, the thread's wake, the copy hook's draw, the owed notifies ====
 * (Damage FIRMWARE.md §5.2, §5.3, §5.8, §5.11 rows 1, 4-6, 8, 10; C1-decisions A.11, A.12)
 *
 * Who touches what:
 *   - the thread (priority 44) plans from each slot's state, t0, P, T and d, read WITHOUT the word (a torn
 *     read costs one early or late wake), and the outstanding mark; it tries the gate with a wait of 0 and
 *     queues a type-3 refresh with no direct job. It never takes the word and never draws.
 *   - the copy hook (the display task, priority 45) runs damage_engine_present on every present: it clears
 *     the outstanding mark, and, when it wins the word, draws each drawing instance's due step into the
 *     framebuffer (its direct and preserve paths) or turns every drawing instance done (its stock path).
 *     Losing the claim it folds (field 33) and never waits; holding the word it never sends, allocates or
 *     frees, and it lets the word down on every exit (a settlement's free comes after the word is IDLE).
 *   - a last step's notify is built by the copy hook into the slot's owed record and sent by the refresh
 *     hook after the refresh, outside the word (damage_ext.c damage_refresh_hook); both run on the display
 *     task, one after the other, so the owed records are that task's alone. */

/* The display gate's handle: the word at 0x200746BC, named by the gate's only literal (0x0047390C), read
 * through the literal as FUN_0047381E reads it (0x00473820 / 0x00473822; the reads above). */
#define DMG_GATE_LITERAL  0x0047390Cu
typedef uint32_t (*dmg_gate_try_fn)(uint32_t handle, uint32_t ticks);
#define DMG_GATE_TRY ((dmg_gate_try_fn)0x00441C45u)  /* FUN_00441C44 xQueueSemaphoreTake: 1 taken, 0 not (above) */
#define DMG_DWT_CYCCNT (*(volatile uint32_t *)0xE0001004u)   /* DWT->CYCCNT, the counter debug.c times with */
#define DMG_DEMCR      (*(volatile uint32_t *)0xE000EDFCu)   /* CoreDebug->DEMCR: bit 24 TRCENA (debug.c's DWT_DEMCR) */
#define DMG_DWT_CTRL   (*(volatile uint32_t *)0xE0001000u)   /* DWT->CTRL: bit 0 CYCCNTENA (debug.c's DWT_CTRL) */

/* C2 (the fork's first review pass, F7): whether the cycle counter runs — TRCENA and CYCCNTENA both set. Stock clears
 * TRCENA in a power path (FUN_004D403E, `bics r1, r1, #0x1000000; str` at 0x004D4064-0x004D4068, the DEMCR literal at
 * 0x004D409C); debug.c's cfw_time_start sets both again for the worker's and the present's figures. Read only: nothing
 * here writes the counter's control registers. Fields 16 and 37 are omitted when it did not run. */
static uint32_t damage_dwt_running(void) {
    return (DMG_DEMCR & (1u << 24)) != 0u && (DMG_DWT_CTRL & 1u) != 0u;
}

static uint32_t damage_gate_handle(void) {
    return *(volatile uint32_t *)(uintptr_t)(*(const volatile uint32_t *)(uintptr_t)DMG_GATE_LITERAL);
}

/* C3 F5 (§7.7): whether PLAY-AFTER instance `in` waits — its `after` slot holds its recorded (slot, tag, ordinal) in state
 * drawing; `st` the slot states to read (the copy hook's as its present began), 0 for each slot's own (the plan's reads,
 * without the word: a torn read costs a wake). */
static int damage_motion_waits(const customCfwContext *ctx, const damage_instance *in, const uint8_t *st) {
    if (!in->by_after || in->after >= DMG_ENG_SLOTS) return 0;
    const damage_instance *o = &ctx->eng_inst[in->after];
    return (st ? st[in->after] : o->state) == DMG_INST_DRAWING && o->tag == in->after_tag && o->ordinal == in->after_ordinal;
}

/* ---- the plan, a pure function (§5.2) ------------------------------------------------------------------
 * For each drawing slot whose P reads inside 16..128 (else skipped), with T 1..255 and d below T (else it
 * has nothing left to draw): k = min(T, 1 + (now - t0) / P), `now - t0` unsigned (the tick wraps after
 * ~48.5 days). k > d: due now. Otherwise its next due time is t0 + d·P, the time of step d + 1, never past
 * step T. Due now with nothing outstanding: act (try the gate and queue); due now with a refresh
 * outstanding, or after a failed try or put: one period, the smallest P among the due slots. Otherwise
 * max(1, (int32_t)(due - now)) over the earliest due time, signed, so a time already passed waits one tick
 * and never 0 or ~2^32. Nothing drawing: forever. `wait` is the wait to use whatever the action's result:
 * when `act` is set it is the one period. */
typedef struct {
    uint32_t t0;
    uint8_t  state, period, T, d;
    uint8_t  by_after;       /* C3 F5 (§7.7): opened by a PLAY-AFTER — its t0 may be ahead */
    uint8_t  waits;          /* C3 F5: its `after` slot held its recorded (slot, tag, ordinal) in state drawing */
} damage_plan_slot;

typedef struct {
    damage_plan_slot slot[DMG_ENG_SLOTS];
    uint8_t outstanding;
    uint8_t pulse_has;       /* C4 F3 (§8.6): Pulse has a due time (the one the thread's last wake computed) */
    uint32_t pulse_due;
} damage_plan_in;

typedef struct {
    uint32_t wait;           /* OS ticks; DMG_OS_WAIT_FOREVER with nothing drawing */
    uint32_t period;         /* the smallest P among the due slots (0 when none is due) */
    uint8_t  act;            /* a step is due and no engine refresh is outstanding */
    uint8_t  due;            /* C3 F5 (§7.10): the due slots, a bit each */
    uint8_t  next;           /* C3 F5: every due slot's k is exactly d + 1 */
} damage_plan_out;

static void damage_engine_plan(const damage_plan_in *in, uint32_t now, damage_plan_out *out) {
    uint32_t period = 0, due = 0, next = 1;
    int32_t best = 0;
    int have = 0;
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
        const damage_plan_slot *s = &in->slot[i];
        if (s->state != DMG_INST_DRAWING) continue;
        uint32_t P = s->period, T = s->T, d = s->d;
        if (P < DMG_PERIOD_MIN || P > DMG_PERIOD_MAX) continue;      /* a torn or foreign read: skipped */
        if (T == 0u || d >= T) continue;                             /* nothing left to draw */
        /* C3 F5 (§7.7): a PLAY-AFTER is due at its t0 while that is ahead, and one period on while it waits */
        int32_t r = s->by_after && (int32_t)(now - s->t0) < 0 ? (int32_t)(s->t0 - now) : s->waits ? (int32_t)P : 0;
        if (r != 0) { if (!have || r < best) { best = r; have = 1; } continue; }
        uint32_t k = 1u + (now - s->t0) / P;
        if (k > T) k = T;
        if (k > d) {                                                 /* due now */
            if (period == 0u || P < period) period = P;
            due |= 1u << i;
            next &= k == d + 1u;                                     /* C3 F5 (§7.10): one step late at most */
            continue;
        }
        r = (int32_t)(s->t0 + d * P - now);                          /* step d + 1 */
        if (!have || r < best) { best = r; have = 1; }
    }
    out->period = period;
    out->due = (uint8_t)due;
    out->next = (uint8_t)next;
    out->act = 0;
    if (period != 0u) {
        out->act = in->outstanding ? 0u : 1u;
        out->wait = period;
    } else if (have) {
        out->wait = best < 1 ? 1u : (uint32_t)best;
    } else {
        out->wait = DMG_OS_WAIT_FOREVER;
    }
    /* C4 F3 (§8.6): Pulse's due time is one more due time of the plan — its part is the due time less now, a signed 32-bit
     * difference, 0 when that is <= 0 — and the wait is the earliest over the slots and Pulse. No spin: every wake that
     * evaluates Pulse gives it a due time after that wake's now. */
    if (in->pulse_has) {
        int32_t r = (int32_t)(in->pulse_due - now);
        uint32_t pw = r < 0 ? 0u : (uint32_t)r;
        if (pw < out->wait) out->wait = pw;
    }
}

/* Each slot's state, t0, P, T and d read once, and the outstanding mark, without the word (§5.11 row 1). */
static void damage_engine_snapshot(const customCfwContext *ctx, damage_plan_in *in) {
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
        const damage_instance *s = &ctx->eng_inst[i];
        damage_plan_slot *p = &in->slot[i];
        p->state = s->state; p->t0 = s->t0; p->period = s->period; p->T = s->T; p->d = s->d;
        p->by_after = s->by_after;
        p->waits = (uint8_t)damage_motion_waits(ctx, s, 0);
    }
    in->outstanding = ctx->eng_outstanding;
    in->pulse_has = ctx->pulse_has_due;                  /* C4 F3: the engine thread's own fields (its one writer) */
    in->pulse_due = ctx->pulse_due;
}

/* ---- C4 F3 (Damage FIRMWARE.md §8.6): Pulse's part of the engine thread's wake -------------------------------------------
 * Run at every wake, after the survival check and before the slots' plan, so no early return of the plan or a fold skips it.
 * It copies the schedule between two reads of its generation byte (the thread never takes the engine word): a first read
 * that is odd, or two reads that differ, is a torn copy — that wake posts nothing, changes nothing, and Pulse is due again
 * 32 ticks later. Otherwise, with u = now - T0 (signed): before T0 the level is b and Pulse is due at T0; from T0 on, the
 * latest grid point t = T0 + 32·G not after now is evaluated (a late wake skips the points it missed). The end is decided
 * first: at t >= s_(count-1) + attack + decay the schedule has ended (L = b, no due time). Before it, beat k is the latest
 * with s_k = T0 + k·period / 256 <= t, v = t - s_k, the envelope (Q12) 4096·v / attack rising, 4096 - 4096·(v - attack) /
 * decay falling, 0 after; L = b with env 0, else min(100, b + b·depth·env / 409,600) for depth > 0 and max(2, b -
 * b·|depth|·env / 409,600) for depth < 0 (2: the lowest level 0x0046C1C8 passes, its clamp `movs r4,#2` at 0x0046C1D8).
 * The post rule: E = the last posted level while the swelled mark is set, else b; L != E posts L (last := L, mark := L != b,
 * telemetry 43 + 1); L = E = b clears the mark with no post. Only while the stock gate byte reads 1, else nothing of the
 * mark or the last level changes (no retry: the panel's next INIT re-applies b). At most one post a wake. The due time:
 * t_(G+1) while beat k's swell is under way, the first grid point at or after s_(k+1) between swells, none after the last.
 * u < 155,536 before the end (t0 >= -65,536 and the end bound), so 256·u fits u32. */
#define DMG_PULSE_GRID        32u              /* ticks between grid points; a torn copy's retry */
#define DMG_PULSE_LEVEL_MAX   100u             /* 0x0046C1C8 clamps 2..100 (FIRMWARE.md §8.3, V) */
#define DMG_PULSE_LEVEL_MIN   2u               /* its floor: `movs r4,#2` at 0x0046C1D8 */
/* The stock byte b: the level 0x0046C1C8 stores (`strb r4,[r5,#1]` at 0x0046C208, literal 0x0046C6A8 = 0x20072DA8),
 * read at each wake, never a copy, as a volatile byte at a constant address (as damage_input.c reads the UI context). */
#define DMG_STOCK_BRIGHT (*(const volatile uint8_t *)0x20072DA9u)
/* The stock gate: the stock display thread's byte 0x20074F2C (0 closed, 1 an app started to its close, 2 closing), the byte
 * 0x00443484 tests before 0x0046C18C calls the entry (`ldr` of the literal at 0x004437D0, `ldrb`, compare with 1; FIRMWARE.md
 * §8.6, V). Read here directly: no second stock call. */
#define DMG_STOCK_GATE   (*(const volatile uint8_t *)0x20074F2Cu)
/* The post: the stock display API table's entry +0x14, Async_GraphicsDev_BrightCtrl 0x00473FF6 (the table 0x0047394C
 * returns is 0x00776A3C; its word at 0x00776A50 = 0x00473FF7, V): a type-4 message with the level in r0, put with the
 * stock's own 1,000-tick put (0x0047400E) on the display task's queue; it returns nothing the caller uses. Called from the
 * engine thread only (the display task drains that queue). tools/verify.py's Thumb-bit audit checks 0x00473FF7. */
typedef void (*dmg_bright_post_fn)(uint32_t level);
#define DMG_BRIGHT_POST ((dmg_bright_post_fn)0x00473FF7u)   /* FUN_00473FF6 Async_GraphicsDev_BrightCtrl */
#ifdef CFW_HOST
volatile uint32_t host_pulse_tear;     /* host only (cfw_host_shim.c `pulsetear`): a whole write lands between the next wake's
                                        * two generation reads. Nothing on the glasses. */
#define DMG_PULSE_TEAR(ctx) do { if (host_pulse_tear) { host_pulse_tear = 0u; (ctx)->pulse_gen = (uint8_t)((ctx)->pulse_gen + 2u); } } while (0)
#else
#define DMG_PULSE_TEAR(ctx) ((void)0)
#endif

static void damage_pulse_wake(customCfwContext *ctx) {
    const volatile customCfwContext *v = ctx;
    uint8_t g1 = __atomic_load_n(&ctx->pulse_gen, __ATOMIC_SEQ_CST);
    uint32_t T0 = v->pulse_t0, period = v->pulse_period, count = v->pulse_count, attack = v->pulse_attack;
    uint32_t decay = v->pulse_decay;
    int32_t depth = v->pulse_depth;
    __atomic_thread_fence(__ATOMIC_ACQUIRE);                    /* no load of the copy moves after the second read */
    DMG_PULSE_TEAR(ctx);
    uint8_t g2 = __atomic_load_n(&ctx->pulse_gen, __ATOMIC_SEQ_CST);
    uint32_t now = FW_MS_TICK;
    if (g1 != g2 || (g1 & 1u)) { ctx->pulse_due = now + DMG_PULSE_GRID; ctx->pulse_has_due = 1; return; }   /* torn */
    uint32_t b = DMG_STOCK_BRIGHT, gate = DMG_STOCK_GATE, L = b, has = 0, due = 0;
    int32_t u = (int32_t)(now - T0);
    if (count != 0u && u < 0) { has = 1; due = T0; }                                   /* before T0: its grid point */
    if (count != 0u && u >= 0) {
        uint32_t t = (uint32_t)u / DMG_PULSE_GRID * DMG_PULSE_GRID;                    /* the latest grid point, from T0 */
        uint32_t span = attack + decay;
        if (t < (count - 1u) * period / 256u + span) {                                 /* the end first: not ended */
            uint32_t k = (256u * t + 255u) / period;                                   /* the latest beat with s_k <= t */
            if (k > count - 1u) k = count - 1u;
            uint32_t w = t - k * period / 256u, env = 0;
            if (w < attack) env = 4096u * w / attack;
            else if (w < span) env = 4096u - 4096u * (w - attack) / decay;
            uint32_t a = (uint32_t)(depth < 0 ? -depth : depth), d = b * a * env / 409600u;
            if (env != 0u) L = depth > 0 ? (b + d > DMG_PULSE_LEVEL_MAX ? DMG_PULSE_LEVEL_MAX : b + d)
                                         : (b - d < DMG_PULSE_LEVEL_MIN ? DMG_PULSE_LEVEL_MIN : b - d);
            has = 1;
            if (w < span) due = T0 + t + DMG_PULSE_GRID;                               /* the swell: the next grid point */
            else if (k + 1u < count) due = T0 + ((k + 1u) * period / 256u + DMG_PULSE_GRID - 1u) / DMG_PULSE_GRID * DMG_PULSE_GRID;
            else has = 0;
        }
    }
    ctx->pulse_due = due;
    ctx->pulse_has_due = (uint8_t)has;
    uint32_t E = ctx->pulse_mark ? ctx->pulse_last : b;
    if (gate != 1u) return;                                     /* the stock gate closed: nothing posted, nothing changed */
    if (L != E) {
        DMG_BRIGHT_POST(L);
        ctx->pulse_last = (uint8_t)L;
        ctx->pulse_mark = L != b;
        ctx->pulse_posts++;                                     /* telemetry 43 (u32, wrapping); 42 is pulse_last */
    } else if (L == b) {
        ctx->pulse_mark = 0;                                    /* L = E = b: back at base with no post */
    }
}

/* One iteration of the thread (§5.2, §5.11 rows 4-6): plan; with a step due and nothing outstanding, the
 * gate handle checked non-null, the try with a wait of 0 and its result read, the mark set BEFORE the put
 * (the display task runs at a higher priority and may clear it before the put returns), a type-3 refresh
 * with no direct job queued through FUN_00474066 (its 1,000-tick put is stock's, as the worker's is), then
 * plan again. A null handle, a failed try or a failed put (the mark cleared, the gate given back) is a
 * fold (33) and the wait is one period. One refresh per iteration: a second plan that is due again with
 * nothing outstanding waits one period too. A context that is no longer the live one (the survival check
 * refused it, §5.9) is not this thread's to drive: its flag is never set again, so it waits for ever. */
static uint32_t damage_engine_wake(customCfwContext *ctx) {
    if (peekCustomCfwContext() != ctx) return DMG_OS_WAIT_FOREVER;
    damage_pulse_wake(ctx);                                     /* C4 F3 (§8.6): before the slots' plan; it posts at most once */
    uint32_t late = (ctx->dmg_flags & DMG_FLAG_EFFECTS) != 0u;  /* C3 F5 (§7.10): EFFECTS, read once, before the first plan */
    damage_plan_in in, in2;
    damage_plan_out out;
    damage_engine_snapshot(ctx, &in);
    damage_engine_plan(&in, FW_MS_TICK, &out);
    if (!out.act) return out.wait;
    uint32_t h = damage_gate_handle();
    if (h == 0u) { __atomic_add_fetch(&ctx->eng_folds, 1u, __ATOMIC_SEQ_CST); return out.wait; }
    if (DMG_GATE_TRY(h, 0u) == 0u) { __atomic_add_fetch(&ctx->eng_folds, 1u, __ATOMIC_SEQ_CST); return out.wait; }
    ctx->eng_outstanding = 1;
    if (FW_DISPLAY_QUEUE(0, 0, 0, 0, PANEL_W, PANEL_H) != 0) {
        ctx->eng_outstanding = 0;
        FW_DISPLAY_SIGNAL();
        __atomic_add_fetch(&ctx->eng_folds, 1u, __ATOMIC_SEQ_CST);
        return out.wait;
    }
    __atomic_add_fetch(&ctx->eng_frames, 1u, __ATOMIC_SEQ_CST);   /* field 32: the thread's successful puts (A.11) */
    uint32_t due1 = out.due;
    damage_engine_snapshot(ctx, &in2);
    damage_engine_plan(&in2, FW_MS_TICK, &out);
    /* C3 F5 (§7.10): the late step — with EFFECTS, a present that drew (a slot due before the put has a larger d after it)
     * and every slot due now exactly one step late, the next wake is 1 tick away, not a period; every other case is C2's
     * wait (a present that drew nothing, a real overrun at k >= d + 2). Nothing is kept across wakes. */
    uint32_t drew = 0;
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) drew |= ((due1 >> i) & 1u) && in2.slot[i].d > in.slot[i].d;
    if (late && drew && out.act && out.next) return 1u;
    return out.wait;
}

/* ---- C3 (§7.3): the held present — the job's owned rects --------------------------------------------------------
 * present_shadow (the image worker, holding the display gate) runs this before it publishes the job: with the engine word
 * claimed it reads each slot's state and owns mark once and records, in the context's queued set, the owned rect on this
 * lens of every slot that owns — drawing, waiting or done — then lets the word down; the copy hook's direct path reads the
 * set once and copies the shadow everywhere but inside it. A claim that fails records no rect (the copy is whole) and is
 * counted in field 33 (§5.11: the ui_task's claim does not fail on the glasses; a host door makes it fail). Before the
 * claim, the marks are read once without the word: only this task (the ui_task: a PLAY, a PLAY-AFTER) makes an instance
 * owning, so a read that finds none open is exact, and a job with no owner then takes C2's path whole, with no claim
 * (the brief's first risk: with no owner open the copy stays C2's byte for byte). A close that takes no display gate and
 * lands between the snapshot and the copy (a release point, a cache write over the owner's read range) leaves the rect
 * out of that one copy; a copy that left rects out leaves the stale mark set, so the next present goes whole (V2F E-1),
 * and after a release point the stock repaint follows (§7.14). */
#ifdef CFW_HOST
#define DMG_PRESENT_CLAIM(ctx) (host_present_claim_fail ? (host_present_claim_fail = 0u, 0) : damage_engine_claim(ctx))
#else
#define DMG_PRESENT_CLAIM(ctx) damage_engine_claim(ctx)
#endif
static void damage_present_owners(customCfwContext *ctx) {
    ctx->own_q_n = 0;
    uint32_t any = 0;
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) any |= ctx->eng_inst[i].state != DMG_INST_EMPTY && ctx->eng_inst[i].owns;
    if (!any) return;
    if (!DMG_PRESENT_CLAIM(ctx)) { __atomic_add_fetch(&ctx->eng_folds, 1u, __ATOMIC_SEQ_CST); return; }
    uint32_t lens = damage_lens(), n = 0;
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
        const damage_instance *in = &ctx->eng_inst[i];
        if (in->state == DMG_INST_EMPTY || !in->owns) continue;          /* each read once, under the word */
        int32_t b[4];
        damage_own_box(in, lens, b);
        ctx->own_q[n][0] = (uint16_t)b[0]; ctx->own_q[n][1] = (uint16_t)b[1];
        ctx->own_q[n][2] = (uint16_t)(b[2] - b[0]); ctx->own_q[n][3] = (uint16_t)(b[3] - b[1]);
        n++;
    }
    ctx->own_q_n = (uint8_t)n;
    damage_engine_letdown(ctx);
}

/* ==== C3 (FIRMWARE.md §7.3, §7.14; C3-decisions I; C3-F2-facts.md): the one new patch site =========================
 * evenhub_container_list_destroy FUN_00493D02's call of common_image_destroy FUN_004DCA3C at 0x00493DAC — the only way to
 * stock's one free of buffer A (0x004DCB24) — comes here, on the ui_task (a page rebuild or the cleanup of a failed build,
 * the shutdown, the timeout page, the main event handler), r0 the image container's handle; the caller does not read r0
 * after the call (0x00493DB2 writes it). Not a start path (FORK.md §3.1): it runs only when an EvenHub page goes.
 *   - No context, or no owning instance open (each slot's state and owns mark read once without the word, as
 *     present_shadow reads them: only this task makes an owner, so the read is exact): nothing taken, counted or written —
 *     the stock function at once. On a build never armed that is every destroy: C2's, its window between a job's
 *     publication and its copy included (C3-decisions K.2: the site keys on an owner being open, not on EFFECTS).
 *   - An owner open, whatever EFFECTS says (one left by a hand disarm, or by a clear that landed on one lens): the
 *     display gate, taken as FUN_0047381E takes it — FUN_00441C44 with its wait of 1,000 ticks
 *     (0x0047383C), the result read here (FUN_0047381E logs a failure and returns nothing). Then any job still pending is
 *     withdrawn, its stale mark set, so no copy reads the old block — whichever way the take went (V2F E-2): taken, a
 *     job is normally copied already (the display task gives the gate only after its copy hook), but one can still be
 *     pending when the image worker published it after its own take ended without the gate; not taken, the display task
 *     has not run its queue for that long. The withdrawal is safe either way: the display task (priority 45) preempts
 *     this ui_task code (44), and its copy hook does not wait between its first and its last read of the shadow — the
 *     one wait it can make, the settlement's free of the cache inside damage_engine_present (the heap lock, 0x004842AE),
 *     comes after its last read — so a job still pending is either not started (the display task then finds no job and
 *     takes the preserve or stock path) or past its last read of the shadow; no copy reads the old block. Then the
 *     engine word (the ui_task's claim does not fail on the glasses: the display task never blocks holding it;
 *     were it ever to fail, a release point ends every instance), every owning instance ended as a close ends it (the
 *     mark, the stale mark, a drawing one's outcome-1 body), the published shadow pointer withdrawn, the word let down,
 *     the gate given back if this took it, the close bodies sent outside both, and the stock function last — never
 *     skipped, never before the owners are ended. */
typedef void (*dmg_image_destroy_fn)(void *handle);
#define DMG_IMAGE_DESTROY ((dmg_image_destroy_fn)0x004DCA3Du)   /* FUN_004DCA3C common_image_destroy (C3-F2-facts.md 2) */
#define DMG_GATE_WAIT     1000u                                 /* FUN_0047381E's own wait: `mov.w r1, #0x3e8` at 0x0047383C */
void damage_container_destroy(void *handle) {
    customCfwContext *ctx = peekCustomCfwContext();                               /* peek, never get */
    uint32_t owner = 0;
    if (ctx) for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) owner |= ctx->eng_inst[i].state != DMG_INST_EMPTY && ctx->eng_inst[i].owns;
    if (!owner) { DMG_IMAGE_DESTROY(handle); return; }
    uint32_t h = damage_gate_handle();
    uint32_t taken = h != 0u && DMG_GATE_TRY(h, DMG_GATE_WAIT) != 0u;
    if (ctx->direct_pending) {                                                    /* withdrawn: never copied from the old block */
        ctx->direct_pending = 0; ctx->direct_shadow = 0; ctx->own_q_n = 0; ctx->dmg_hint_q_on = 0; ctx->dmg_panel_stale = 1;
    }
    if (damage_engine_claim(ctx)) {
        for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++)
            if (ctx->eng_inst[i].state != DMG_INST_EMPTY && ctx->eng_inst[i].owns) damage_motion_close(ctx, i);
        ctx->eng_live_shadow = 0;
        damage_engine_letdown(ctx);
    } else {
        damage_engine_release_point(ctx, 0);                                     /* a guard: not reached on the glasses */
        ctx->eng_live_shadow = 0;
    }
    if (taken) FW_DISPLAY_SIGNAL();
    damage_motion_send_ui(ctx);
    DMG_IMAGE_DESTROY(handle);
}

/* ---- the copy hook's draw (§5.3) ------------------------------------------------------------------- */

/* Microseconds since the DWT stamp c0, with the calibration the copy hook's own stamp already made
 * (cfw_time_end's conversion, without its context fetch: nothing here may create a context). */
static uint32_t damage_engine_us(const customCfwContext *ctx, uint32_t c0) {
    uint32_t cpm = ctx->cyc_per_ms;
    uint32_t per_us = cpm ? cpm / 1000u : 250u;
    if (per_us == 0u) per_us = 1u;
    return (DMG_DWT_CYCCNT - c0) / per_us;
}

/* A last step drawn (outcome 0, fields 1-11): the body built now, under the word, into the slot's owed
 * record, which a later PLAY into the slot cannot change; a second one before the refresh hook has sent
 * the first replaces it (the phone sees a sequence gap, §5.8). The sequence is taken here. */
static void damage_engine_note_done(customCfwContext *ctx, uint32_t slot, const damage_instance *in) {
    damage_motion_note *n = &ctx->eng_owed[slot];
    n->seq = __atomic_add_fetch(&ctx->eng_seq, 1u, __ATOMIC_SEQ_CST);
    n->slot = (uint8_t)slot; n->tag = in->tag; n->outcome = 0u; n->ordinal = in->ordinal;
    n->drawn = in->drawn; n->folded = in->folded; n->crc = in->end_crc; n->us = in->step_us_max;
    n->reason = 0u; n->uptime = FW_MS_TICK; n->has = 3u;
    ctx->eng_owed_mask = (uint8_t)(ctx->eng_owed_mask | (1u << slot));
}

/* The engine's draw, from display_copy_hook (zlib_glue.c) on each of its paths, before the stock copy:
 *   DMG_PATH_DIRECT    after the phone frame's copy into the framebuffer and before the overlay: every
 *                      drawing instance's step k is drawn over the copied shadow (again when k is the
 *                      step already drawn: the copy just covered it); the hook's FW_FLUSH follows;
 *   DMG_PATH_PRESERVE  the framebuffer still holds the last Damage frame and its last steps: a step is
 *                      drawn only when k > d; then the overlay is drawn again when shown, and the
 *                      framebuffer's data cache is cleaned here (the hook returns without a flush);
 *   DMG_PATH_STOCK     stock content goes to the panel (no live lease, direct_active 0, a failed copy):
 *                      nothing is drawn and every drawing instance turns done, with no notify, so
 *                      nothing plans a step that cannot be drawn — the tail call and the fb == 0 copy.
 * k = min(T, 1 + (now - t0) / P). Steps passed over are folded (notify field 7, telemetry 33); step T is
 * always drawn (a fold of step T leaves it due); d records the last step drawn, which the thread plans
 * from. A present that draws a step returns DMG_PRESENT_DREW: its refresh goes whole. A last step turns
 * the instance done, owes its notify and sets the stale mark (DMG_PRESENT_LAST): the next present goes
 * whole (A.12) — except a local instance's (C2, FIRMWARE.md §6.4): it holds at d = T, drawing, owing nothing. The outstanding mark is cleared on every run, claimed or not. With no PLAY accepted this
 * boot (no thread) nothing can be drawing: one load and compare. */
static __attribute__((noinline)) uint32_t damage_engine_present(customCfwContext *ctx, uint32_t path, const uint8_t *shadow) {
    if (ctx->eng_thread == 0u) return 0;
    ctx->eng_outstanding = 0;
    uint32_t drawing = 0, owning = 0;
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
        uint8_t st = ctx->eng_inst[i].state;
        drawing |= st == DMG_INST_DRAWING;
        owning |= st != DMG_INST_EMPTY && ctx->eng_inst[i].owns;   /* C3: a done owner ends at the stock path (§7.3) */
    }
    if (!drawing && !(owning && path != DMG_PATH_PRESERVE)) return 0;   /* a hint read without the word; re-read under it */
    uint32_t lens = damage_lens();
    uint8_t *fb = FW_DISPLAY_FB;
    if (!damage_engine_claim(ctx)) {                      /* held: the step is folded, nothing waits (§5.11 row 3) */
        __atomic_add_fetch(&ctx->eng_folds, 1u, __ATOMIC_SEQ_CST);
        /* on the direct path the copy just put END where the panel shows step d: a partial refresh would
         * send a mix of the two, so this one goes whole as a drawing present does */
        return path == DMG_PATH_DIRECT ? DMG_PRESENT_DREW : 0u;
    }
    uint32_t r = 0;
    uint8_t st0[DMG_ENG_SLOTS];                           /* C3 F5 (§7.7): the slot states as this present began */
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) st0[i] = ctx->eng_inst[i].state;
    if (path == DMG_PATH_PRESERVE) shadow = ctx->eng_live_shadow;   /* C3 (§7.3): under the word, read once */
    /* the direct path draws only under a live lease (§5.6: "`direct_active` with a live lease"; C1-R1 item
     * 20): a v1 frame (modes 3 and 9 check no lease) after a lapse nothing has noticed is copied as stock
     * copies it, and for the engine its present is the stock path's — every drawing instance turns done,
     * no notify. The test is the preserve path's (display_copy_hook), one read of the deadline. */
    uint32_t deadline = ctx->direct_lease_deadline;
    uint32_t lapsed = path == DMG_PATH_DIRECT && (deadline == 0u || (int32_t)(deadline - FW_MS_TICK) <= 0);
    if (path == DMG_PATH_STOCK || lapsed || fb == 0 || ctx->texture_cache == 0) {
        /* the stock path; a framebuffer or a cache that is not there cannot be drawn into or from either
         * (a drawing instance always has its cache: every release point that takes it ends them all) */
        for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++)
            if (ctx->eng_inst[i].state == DMG_INST_DRAWING) ctx->eng_inst[i].state = DMG_INST_DONE;
        for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) ctx->eng_inst[i].owns = 0;   /* C3 (§7.3): and owns nothing */
        /* the copy just put END where the panel shows step d: this refresh goes whole, as a lost claim's
         * on the direct path does (no hint can reach here on the host: mode 24 settles a lapse first) */
        if (lapsed) r = DMG_PRESENT_DREW;
    } else {
        uint32_t now = FW_MS_TICK, c_all = DMG_DWT_CYCCNT;
        for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
            damage_instance *in = &ctx->eng_inst[i];
            if (in->state != DMG_INST_DRAWING) continue;          /* read once */
            uint32_t P = in->period, T = in->T, d = in->d;
            if (P < DMG_PERIOD_MIN || P > DMG_PERIOD_MAX || T == 0u) continue;   /* only a test door plants one */
            /* C3 F5 (§7.7): a PLAY-AFTER whose t0 is ahead, or whose recorded owner was drawing when this present began, is
             * not due: it draws nothing on any path (the waiting test on the states as the present began) */
            if (in->by_after && ((int32_t)(now - in->t0) < 0 || damage_motion_waits(ctx, in, st0))) continue;
            uint32_t k = 1u + (now - in->t0) / P;
            if (k > T) k = T;
            if (k <= d) {
                if (path == DMG_PATH_PRESERVE) continue;         /* the framebuffer already holds step d */
                if (in->owns) continue;                          /* C3 (§7.3): an owner draws only at k > d, on every path:
                                                                  * its owned rect, left out of the copy, holds step d */
                k = d;
            }
            /* C3 (§7.3): an owner that reads the shadow (`new`, LAND) with no published pointer — none since mode 11 or an
             * armed destroy withdrew it, both of which end every owner first — is not drawn (a guard; no input reaches it) */
            if ((in->pflags & DMG_PROG_READS) && shadow == 0) continue;
            uint32_t c0 = DMG_DWT_CYCCNT;
            if (in->by_after && in->after < DMG_ENG_SLOTS) {
                /* C3 F5 (§7.7): its first drawn step empties the recorded owner when slot `after` still holds that triple
                 * and it was done when the present began — silently (its notify went at its step T) and with no stale mark
                 * (this present draws a step over its owned rect and goes whole); the record is then spent */
                damage_instance *o = &ctx->eng_inst[in->after];
                if (st0[in->after] == DMG_INST_DONE && o->state == DMG_INST_DONE && o->tag == in->after_tag &&
                    o->ordinal == in->after_ordinal) { o->state = DMG_INST_EMPTY; o->owns = 0; }
                in->after = 0xFFu;
            }
            if (in->owns && k == T && (in->pflags & DMG_PROG_LAND)) {
                /* C3 (§7.3): LAND — step T is the shadow copied into this lens's owned rect, in place of its tracks; the
                 * mark ends and the instance is done below (its notify owed, the present whole, the panel stale) */
                int32_t b[4];
                damage_own_box(in, lens, b);
                damage_copy_rect(fb, shadow, b[0], b[1], b[2], b[3]);
                in->owns = 0;
            } else {
                damage_motion_paint(ctx, in, fb, shadow, k, lens, path == DMG_PATH_PRESERVE ? 1 | DMG_PAINT_PRESERVE : 1,
                                    ctx->eng_start[i]);            /* ANIM AF2b: the path, for the decay backdrop (§14.2) */
            }
            uint32_t us = damage_engine_us(ctx, c0);
            if (us > in->step_us_max) in->step_us_max = us;
            r |= DMG_PRESENT_DREW;
            if (k > d) {
                uint32_t passed = k - d - 1u;                     /* steps passed over: folded */
                in->folded = (uint16_t)(in->folded + passed);
                in->drawn = (uint16_t)(in->drawn + 1u);
                in->d = (uint8_t)k;
                if (passed) __atomic_add_fetch(&ctx->eng_folds, passed, __ATOMIC_SEQ_CST);
                /* C2 (FIRMWARE.md §6.8): field 37, the last fire that drew — its hook entry to the end of this
                 * drawing of its first step (step 1, or the first one drawn when step 1 was passed over) */
                if (in->local && d == 0u && in->entry_timed && damage_dwt_running()) {
                    ctx->bind_fire_us = damage_engine_us(ctx, in->entry_dwt); ctx->bind_fire_us_seen = 1;
                } else if (in->local && d == 0u) ctx->bind_fire_us_seen = 0;   /* not timed: 37 omitted (F7) */
                /* HOLD (C2, §6.4): at step T a local instance stays drawing at d = T and owes no 114 — the plan skips it
                 * (d >= T), the preserve path leaves it (k <= d), the direct path redraws it at every phone present */
                if (k == T && !in->local) {
                    damage_engine_note_done(ctx, i, in);
                    in->state = DMG_INST_DONE;
                    r |= DMG_PRESENT_LAST;
                }
            }
        }
        if (r & DMG_PRESENT_DREW) {
            ctx->eng_last_step_us = damage_engine_us(ctx, c_all);   /* field 34 */
            ctx->eng_step_us_seen = 1;
        }
        if (r & DMG_PRESENT_LAST) ctx->dmg_panel_stale = 1;
    }
    damage_engine_letdown(ctx);                           /* every exit; a settlement frees after IDLE */
    if (path == DMG_PATH_PRESERVE && (r & DMG_PRESENT_DREW)) {
        if (!ctx->diag_hide) { cfw_draw_flags(ctx, fb, PANEL_W, PANEL_H); ctx->dmg_overlay_in_fb = 1; }
        uint32_t desc[2] = {(uint32_t)(uintptr_t)fb, PANEL_BYTES};
        FW_FLUSH(desc);
    }
    return r;
}

/* The owed last-step notifies, from damage_refresh_hook after the refresh (the gate given back, outside the
 * word, §5.8): `owed` is the mask it read before its pass-through test; slot order. On LEFT the sender
 * sends nothing (damage_send_package), and the records clear alike. */
static void damage_engine_send_owed(customCfwContext *ctx, uint32_t owed) {
    ctx->eng_owed_mask = (uint8_t)(ctx->eng_owed_mask & ~owed);
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++)
        if (owed & (1u << i)) damage_motion_send(ctx->eng_hook_buf, sizeof ctx->eng_hook_buf, &ctx->eng_owed[i]);
}
