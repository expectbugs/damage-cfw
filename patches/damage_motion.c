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
 * ui_task's notify captures and their send, a live mode 6's closes — and the paint every step uses.
 * The engine's thread, its plan and the copy hook's drawing are the build's next piece (F2b): until
 * then an instance opens, holds END in the shadow and stays drawing.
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
 * (tools/verify.py disassembles it). The holder's settlement runs inside the same masked section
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
}

/* Every lease release point and mode 11 (C1-decisions A.7): every instance ends, nothing is drawn
 * after, no notify is sent; the cache goes when `cache_goes` (texture_cache.c's old release, now
 * this). Two release points in a row free the cache once: the pointer is taken by one exchange. */
static void damage_engine_release_point(customCfwContext *ctx, int cache_goes) {
    if (ctx == 0) return;
    uint8_t *cache = damage_engine_decide(ctx, cache_goes ? DMG_ENG_CACHE : DMG_ENG_KEEP);
    if (cache) cfw_heap13_free(cache);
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
#define DMG_MOTION_ALL         0xFFu
#define DMG_MOTION_FIELD       114u            /* notify field 114 DamageMotion (§5.8) */
#define DMG_MOTION_PLAY_LEN    18u
#define DMG_MOTION_RETARGET_LEN 11u
#define DMG_MOTION_CLOSE_LEN   3u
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

/* The thread's body is the build's next piece (F2b: the plan, the gate try, the queue). Until then it
 * waits on its flag and does nothing with it. */
static void damage_engine_thread(void *arg) {
    customCfwContext *ctx = (customCfwContext *)arg;
    for (;;) DMG_OS_FLAGS_WAIT(ctx->eng_flags, DMG_ENG_FLAG_BIT, 0u, DMG_OS_WAIT_FOREVER);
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
 * tag go in when the message held them: a slot byte for the three subs, a tag for a PLAY long enough. */
static void damage_motion_refused(customCfwContext *ctx, const uint8_t *src, uint32_t srclen) {
    if (ctx == 0 || src == 0) return;
    damage_motion_note *n = &ctx->eng_ui[DMG_UI_REFUSAL];
    uint32_t sub = srclen >= 2u ? src[1] : 0xFFu;
    n->seq = __atomic_add_fetch(&ctx->eng_seq, 1u, __ATOMIC_SEQ_CST);
    n->outcome = 2u; n->reason = ctx->dmg_ref_reason; n->uptime = FW_MS_TICK;
    n->has = 0u; n->slot = 0u; n->tag = 0u;
    n->ordinal = 0u; n->drawn = 0u; n->folded = 0u; n->crc = 0u; n->us = 0u;
    if (srclen >= 3u && sub <= DMG_MOTION_CLOSE) { n->has |= 1u; n->slot = src[2]; }
    if (srclen >= 8u && sub == DMG_MOTION_PLAY) { n->has |= 2u; n->tag = (uint16_t)rd16(src + 6); }
    ctx->eng_ui_mask |= (uint8_t)(1u << DMG_UI_REFUSAL);
}

/* The ui_task's captures, at the end of image_worker — after the present is queued or the gate given
 * back, outside the engine word: slot order, then the refusal (A.2). */
static void damage_motion_send_ui(customCfwContext *ctx) {
    if (ctx == 0) return;
    uint8_t mask = ctx->eng_ui_mask;
    ctx->eng_ui_mask = 0;
    for (uint32_t i = 0; i <= DMG_UI_REFUSAL; i++)
        if (mask & (1u << i)) damage_motion_send(ctx->eng_ui_buf, sizeof ctx->eng_ui_buf, &ctx->eng_ui[i]);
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

/* ---- a segment, decoded with its parameters substituted (§5.4) ----------------------------------- */

typedef struct {
    uint8_t  verb, steps, ease, kind, lvl0, lvl1, opt, z0, anchor, z1, bad;
    uint16_t src, table, h0, h1;
    int32_t  x[2], y, dx[2], dy;   /* per lens: [0] LEFT (xL, dxL), [1] RIGHT (xR, dxR) */
} damage_seg;

/* Substitution first: pref bit 7 = used, bits 0-1 the parameter, bits 2-6 the field (0 src · 1 xL · 2 xR ·
 * 3 xL and xR · 4 y · 5 dxL · 6 dxR · 7 dxL and dxR · 8 dy · 9 lvl0 · 10 lvl1 · 11 h0 · 12 h1 · 13 steps);
 * u8 fields take the low byte; pref0 then pref1. A field past 13 is malformed (`bad`, 5). A track that is
 * not per lens uses xL / dxL on both lenses. */
static void damage_motion_seg(const uint8_t *s, const int16_t *P, uint32_t perlens, damage_seg *g) {
    g->verb = s[0]; g->steps = s[1]; g->ease = s[2]; g->kind = s[3];
    g->src = (uint16_t)rd16(s + 4);
    g->x[0] = (int16_t)rd16(s + 6); g->x[1] = (int16_t)rd16(s + 8); g->y = (int16_t)rd16(s + 10);
    g->dx[0] = (int16_t)rd16(s + 12); g->dx[1] = (int16_t)rd16(s + 14); g->dy = (int16_t)rd16(s + 16);
    g->lvl0 = s[18]; g->lvl1 = s[19]; g->opt = s[20]; g->z0 = s[21];
    g->table = (uint16_t)rd16(s + 22); g->h0 = (uint16_t)rd16(s + 24); g->h1 = (uint16_t)rd16(s + 26);
    g->anchor = s[28]; g->z1 = s[29]; g->bad = 0;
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
    return (int32_t)(int16_t)rd16(cache + (uint32_t)g->table * 4u + 2u + 2u * (j - 1u));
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

/* A v2 image record named by a segment: valid, and its bytes [off, off + 4 + RLE) folded into the range. */
static int damage_motion_name_record(customCfwContext *ctx, uint32_t off, uint32_t *lo, uint32_t *hi) {
    damage_image2 img;
    if (!damage_image2_at(ctx, off, &img)) return 0;
    if (off < *lo) *lo = off;
    if (off + 4u + img.rle_len > *hi) *hi = off + 4u + img.rle_len;
    return 1;
}

/* The program record and every record and table it names, inside the cache and well formed (5). Fills
 * each track's shape and area and the first read range [lowest, highest) (§5.6). */
static int damage_motion_walk(customCfwContext *ctx, damage_instance *in) {
    if (ctx->texture_cache == 0) return 0;
    uint32_t size = damage_cache_size(ctx);
    uint32_t off = (uint32_t)in->prog4 * 4u;
    if (off > size || size - off < 4u) return 0;
    const uint8_t *rec = ctx->texture_cache + off;
    uint32_t tracks = rec[1], len = rd16(rec + 2);
    if (rec[0] != 1u || tracks < 1u || tracks > DMG_ENG_TRACKS) return 0;
    if (len < 4u || len > size - off) return 0;
    uint32_t lo = off, hi = off + len, pos = 4u;
    in->tracks = (uint8_t)tracks;
    for (uint32_t t = 0; t < tracks; t++) {
        damage_track *tr = &in->track[t];
        if (len - pos < 12u) return 0;
        const uint8_t *h = rec + pos;
        uint32_t segs = h[0], back = h[1], pl = h[2];
        if (segs < 1u || segs > 8u) return 0;
        if (!(back <= 15u || back == DMG_BACK_SELF || back == DMG_BACK_NONE)) return 0;
        if (pl > 1u || h[3] != 0u) return 0;
        uint32_t hs = pl ? 20u : 12u;
        if (len - pos < hs) return 0;
        for (uint32_t l = 0; l < 2u; l++)
            for (uint32_t f = 0; f < 4u; f++) tr->area[l][f] = (uint16_t)rd16(h + 4u + (pl ? 8u * l : 0u) + 2u * f);
        tr->backdrop = (uint8_t)back; tr->segs = (uint8_t)segs; tr->perlens = (uint8_t)pl;
        pos += hs;
        tr->seg_off = (uint16_t)pos;
        if ((len - pos) / DMG_SEG_BYTES < segs) return 0;
        for (uint32_t s = 0; s < segs; s++, pos += DMG_SEG_BYTES) {
            damage_seg g;
            damage_motion_seg(rec + pos, in->param, pl, &g);
            if (g.bad || g.verb > DMG_VERB_REVEAL || g.ease > DMG_EASE_TABLE) return 0;
            if (g.z0 != 0u || g.z1 != 0u || g.anchor != 0u) return 0;       /* reserved bytes and anchor: 0 in C1 */
            if ((g.verb == DMG_VERB_WAIT || g.verb == DMG_VERB_FILL) && g.opt != 0u) return 0;
            if (g.verb == DMG_VERB_DRAW && ((g.opt & ~DMG_OPT_DRAW) || (g.kind != DMG_SRC_RECORD && g.kind != DMG_SRC_SELF))) return 0;
            if (g.verb == DMG_VERB_REVEAL && ((g.opt & ~DMG_OPT_REVEAL) || g.kind == 1u || g.kind > DMG_SRC_LEVEL)) return 0;
            if ((g.verb == DMG_VERB_DRAW || g.verb == DMG_VERB_REVEAL) && g.kind == DMG_SRC_RECORD &&
                !damage_motion_name_record(ctx, (uint32_t)g.src * 4u, &lo, &hi)) return 0;
            if (g.ease == DMG_EASE_TABLE) {
                uint32_t to = (uint32_t)g.table * 4u;
                if (to > size || size - to < 2u) return 0;
                const uint8_t *tb = ctx->texture_cache + to;
                uint32_t n = tb[0];
                if (n < 1u || tb[1] != 0u || size - to - 2u < 2u * n) return 0;
                if (n != g.steps || rd16(tb + 2u * n) != 4096u) return 0;      /* E[n] at 2 + 2(n-1) */
                if (to < lo) lo = to;
                if (to + 2u + 2u * n > hi) hi = to + 2u + 2u * n;
            }
        }
    }
    if (pos != len) return 0;
    in->first_lo = lo; in->first_hi = hi;
    return 1;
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

/* A `none` backdrop's area (both rects) inside one earlier track's area whose backdrop is not `none` (2). */
static int damage_motion_backdrops(const damage_instance *in) {
    for (uint32_t t = 0; t < in->tracks; t++) {
        if (in->track[t].backdrop != DMG_BACK_NONE) continue;
        int held = 0;
        for (uint32_t e = 0; e < t && !held; e++)
            held = in->track[e].backdrop != DMG_BACK_NONE &&
                   damage_rect_inside(in->track[t].area[0], in->track[e].area[0]) &&
                   damage_rect_inside(in->track[t].area[1], in->track[e].area[1]);
        if (!held) return 0;
    }
    return 1;
}

/* A REVEAL's source size: a record's, the area's (`self`), or a level source's dxL x dy. */
static void damage_motion_source_size(customCfwContext *ctx, const damage_track *tr, const damage_seg *g,
                                      int32_t *w, int32_t *h) {
    if (g->kind == DMG_SRC_RECORD) {
        damage_image2 img;
        if (damage_image2_at(ctx, (uint32_t)g->src * 4u, &img)) { *w = (int32_t)img.width; *h = (int32_t)img.height; return; }
        *w = 0; *h = 0;
        return;
    }
    if (g->kind == DMG_SRC_SELF) { *w = tr->area[0][2]; *h = tr->area[0][3]; return; }
    *w = g->dx[0]; *h = g->dy;
}

/* Every step's values in range after substitution (12; A.9): steps 1..255, a FILL's level and a level
 * source's 0..15 with its width and height > 0, a DRAW's eased level 0..15 and a REVEAL's eased extent
 * 0..F at every j = 0..n, h0 = h1 = 0, T <= 255. A RETARGET's program: at most one non-WAIT segment after
 * an optional leading WAIT per track. Sets T. */
static int damage_motion_values(customCfwContext *ctx, damage_instance *in, int retarget) {
    const uint8_t *rec = damage_motion_prog(ctx, in);
    uint32_t T = 0;
    for (uint32_t t = 0; t < in->tracks; t++) {
        const damage_track *tr = &in->track[t];
        uint32_t total = 0, moving = 0;
        for (uint32_t s = 0; s < tr->segs; s++) {
            damage_seg g;
            damage_motion_seg(rec + tr->seg_off + s * DMG_SEG_BYTES, in->param, tr->perlens, &g);
            if (g.steps == 0u || g.h0 != 0u || g.h1 != 0u) return 0;
            total += g.steps;
            if (retarget && (g.verb != DMG_VERB_WAIT ? moving++ != 0u : (s != 0u))) return 0;
            if (g.verb == DMG_VERB_FILL && g.kind > 15u) return 0;
            if (g.verb == DMG_VERB_DRAW)
                for (uint32_t j = 0; j <= g.steps; j++) {
                    int32_t v = damage_motion_ease(g.lvl0, (int32_t)g.lvl1 - (int32_t)g.lvl0, damage_motion_E(ctx->texture_cache, &g, j));
                    if (v < 0 || v > 15) return 0;
                }
            if (g.verb == DMG_VERB_REVEAL) {
                if (g.kind == DMG_SRC_LEVEL && (g.src > 15u || g.dx[0] <= 0 || g.dy <= 0)) return 0;
                int32_t w, h;
                damage_motion_source_size(ctx, tr, &g, &w, &h);
                int32_t F = (g.opt & 3u) < 2u ? h : w;
                for (uint32_t j = 0; j <= g.steps; j++) {
                    int32_t e = damage_motion_ease(0, F, damage_motion_E(ctx->texture_cache, &g, j));
                    if (e < 0 || e > F) return 0;
                }
            }
        }
        if (total > T) T = total;
    }
    if (T > DMG_STEPS_MAX) return 0;
    in->T = (uint8_t)T;
    return 1;
}

/* The `self` captures (C1-decisions A.5): only the tracks whose backdrop or any segment is `self`, in
 * track order, each starting 4-byte aligned at `cap`; the capture range [cap·4, the end of the last)
 * inside the cache and not meeting this PLAY's own first range (5). Sets each track's cap4. */
static int damage_motion_captures(customCfwContext *ctx, damage_instance *in) {
    const uint8_t *rec = damage_motion_prog(ctx, in);
    uint32_t at = (uint32_t)in->cap4 * 4u, end = at, any = 0;
    for (uint32_t t = 0; t < in->tracks; t++) {
        damage_track *tr = &in->track[t];
        uint32_t self = tr->backdrop == DMG_BACK_SELF;
        for (uint32_t s = 0; s < tr->segs; s++) {
            const uint8_t *sp = rec + tr->seg_off + s * DMG_SEG_BYTES;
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

typedef struct {
    damage_seg g;           /* the segment whose state is painted */
    int32_t x[2], y, lvl, ext, F, sw, sh;
} damage_eval;

/* The values of segment `s` (non-WAIT) at local step j. A retargeted instance (ordinal > 0) whose track
 * holds a `from` state moves from it to the new final state (§5.5; its program has one moving segment). */
static void damage_motion_value(customCfwContext *ctx, const damage_instance *in, uint32_t t, uint32_t s,
                                uint32_t j, int use_from, damage_eval *e) {
    const damage_track *tr = &in->track[t];
    const uint8_t *rec = damage_motion_prog(ctx, in);
    damage_motion_seg(rec + tr->seg_off + s * DMG_SEG_BYTES, in->param, tr->perlens, &e->g);
    const damage_seg *g = &e->g;
    int32_t E = damage_motion_E(ctx->texture_cache, g, j);
    int from = use_from && in->ordinal != 0u && tr->from.set;
    const damage_track_state *f = &tr->from;
    e->lvl = 15; e->ext = 0; e->F = 0; e->sw = 0; e->sh = 0;
    if (g->verb == DMG_VERB_DRAW) {
        for (uint32_t l = 0; l < 2u; l++)
            e->x[l] = from ? damage_motion_ease(f->x[l], g->x[l] + g->dx[l] - f->x[l], E) : damage_motion_ease(g->x[l], g->dx[l], E);
        e->y = from ? damage_motion_ease(f->y, g->y + g->dy - f->y, E) : damage_motion_ease(g->y, g->dy, E);
        e->lvl = from ? damage_motion_ease(f->lvl, (int32_t)g->lvl1 - f->lvl, E)
                      : damage_motion_ease(g->lvl0, (int32_t)g->lvl1 - (int32_t)g->lvl0, E);
        if (g->kind == DMG_SRC_SELF) { e->sw = tr->area[0][2]; e->sh = tr->area[0][3]; }
    } else {
        e->x[0] = g->x[0]; e->x[1] = g->x[1]; e->y = g->y;
        if (g->verb == DMG_VERB_REVEAL) {
            damage_motion_source_size(ctx, tr, g, &e->sw, &e->sh);
            e->F = (g->opt & 3u) < 2u ? e->sh : e->sw;
            e->ext = from ? damage_motion_ease(f->ext, e->F - f->ext, E) : damage_motion_ease(0, e->F, E);
        }
    }
    /* reachable only on a retargeted path whose table leaves 0..4096: the program's own values were
     * checked (12), a restart from a drawn state is not, and a level or an extent past its range would
     * read past the source */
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
    uint32_t segs = tr->segs, acc = 0, cur = segs - 1u, j = 0;
    for (uint32_t s = 0; s < segs; s++) {
        uint32_t n = damage_motion_seg_steps(sp + s * DMG_SEG_BYTES, in->param);
        if (s == segs - 1u) j = n;                        /* past the end: the last segment's final step */
        if (k <= acc + n) { cur = s; j = k - acc; break; }
        acc += n;
    }
    if (sp[cur * DMG_SEG_BYTES] != DMG_VERB_WAIT) { damage_motion_value(ctx, in, t, cur, j, 1, e); return 1; }
    for (uint32_t b = cur; b-- > 0u; )
        if (sp[b * DMG_SEG_BYTES] != DMG_VERB_WAIT) {
            damage_motion_value(ctx, in, t, b, damage_motion_seg_steps(sp + b * DMG_SEG_BYTES, in->param), 1, e);
            return 1;
        }
    for (uint32_t f = cur + 1u; f < segs; f++)
        if (sp[f * DMG_SEG_BYTES] != DMG_VERB_WAIT) { damage_motion_value(ctx, in, t, f, 0, 1, e); return 1; }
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
        if (x < r && (x & 1)) { damage_put_nibble(buf, DMG_STRIDE, x, y, level); x++; }
        uint8_t *row = buf + (uint32_t)y * DMG_STRIDE;
        while (x + 1 < r) { row[(uint32_t)x >> 1] = pair; x += 2; }
        if (x < r) damage_put_nibble(buf, DMG_STRIDE, x, y, level);
    }
}

/* Tight packed rows (w+1)/2 bytes, high nibble first, drawn at (x0, y0) inside `c`: through `lut`
 * (0 = as stored), the transparency tested on the source nibble. The `self` source and backdrop. */
static void damage_motion_blit(uint8_t *buf, const damage_clip *c, int32_t x0, int32_t y0, const uint8_t *rows,
                               uint32_t w, uint32_t h, const uint8_t *lut, int transparent) {
    uint32_t rb = (w + 1u) >> 1;
    for (uint32_t r = 0; r < h; r++) {
        int32_t py = y0 + (int32_t)r;
        if (py < c->t || py >= c->b) continue;
        const uint8_t *row = rows + r * rb;
        for (uint32_t q = 0; q < w; q++) {
            int32_t px = x0 + (int32_t)q;
            if (px < c->l || px >= c->r) continue;
            uint8_t v = (q & 1u) ? (uint8_t)(row[q >> 1] & 0x0fu) : (uint8_t)(row[q >> 1] >> 4);
            if (transparent && v == 0u) continue;
            damage_put_nibble(buf, DMG_STRIDE, px, py, lut ? lut[v] : v);
        }
    }
}

/* One source (a record, the capture, a level) at (x, y) inside `c`. */
static void damage_motion_source(customCfwContext *ctx, const damage_track *tr, const damage_eval *e, uint8_t *buf,
                                 const damage_clip *c, int32_t x, int32_t y, const uint8_t *lut, int transparent) {
    const damage_seg *g = &e->g;
    if (g->kind == DMG_SRC_RECORD) {
        damage_image2 img;
        if (!damage_image2_at(ctx, (uint32_t)g->src * 4u, &img)) return;   /* validated, and closed if overwritten */
        damage_render_runs(buf, DMG_STRIDE, c, x, y, img.rle, img.rle_len, img.width, img.height, lut, transparent);
    } else if (g->kind == DMG_SRC_SELF) {
        damage_motion_blit(buf, c, x, y, ctx->texture_cache + (uint32_t)tr->cap4 * 4u, tr->area[0][2], tr->area[0][3],
                           lut, transparent);
    } else {
        damage_motion_fill(buf, c, x, y, x + e->sw, y + e->sh, (uint8_t)g->src);
    }
}

/* Paint instance `in` at step k (1..T; END is k = T) into `buf` (the shadow, or the framebuffer over the
 * copied shadow), this lens's areas. Each track paints its whole area: its backdrop (a level · the
 * capture · nothing), then its state clipped to the area. With `record`, each track's drawn state is
 * kept (`last`, the copy hook's; a RETARGET restarts from it). */
static void damage_motion_paint(customCfwContext *ctx, damage_instance *in, uint8_t *buf, uint32_t k, uint32_t lens, int record) {
    for (uint32_t t = 0; t < in->tracks; t++) {
        damage_track *tr = &in->track[t];
        const uint16_t *a = tr->area[lens];
        damage_clip c;
        c.l = a[0]; c.t = a[1]; c.r = (int32_t)a[0] + a[2]; c.b = (int32_t)a[1] + a[3];
        if (tr->backdrop <= 15u) damage_motion_fill(buf, &c, c.l, c.t, c.r, c.b, tr->backdrop);
        else if (tr->backdrop == DMG_BACK_SELF)
            damage_motion_blit(buf, &c, c.l, c.t, ctx->texture_cache + (uint32_t)tr->cap4 * 4u, a[2], a[3], 0, 0);
        damage_eval e;
        if (!damage_motion_eval(ctx, in, t, k, &e)) continue;
        const damage_seg *g = &e.g;
        int32_t x = e.x[lens], y = e.y;
        if (g->verb == DMG_VERB_FILL) {
            damage_motion_fill(buf, &c, c.l, c.t, c.r, c.b, g->kind);
        } else if (g->verb == DMG_VERB_DRAW) {
            uint8_t lut[16];
            cfw_texture_make_lut((uint8_t)((g->opt & DMG_OPT_DRAW) | (uint32_t)e.lvl), lut);
            damage_motion_source(ctx, tr, &e, buf, &c, x, y, lut, (g->opt & CFW_TEXTURE_OPT_TRANSPARENT) != 0);
        } else {
            /* REVEAL: wipe — the source at rest, visible in the e rows or columns at its edge; slide — moved
             * in from the edge by F - e, visible in the same window */
            uint32_t edge = g->opt & 3u;
            int32_t F = e.F, ex = e.ext, gap = (g->opt & 4u) ? F - ex : 0;
            damage_clip w = c;
            int32_t lo, hi;
            if (edge == 0u)      { y -= gap; lo = e.y;              hi = e.y + ex; }
            else if (edge == 1u) { y += gap; lo = e.y + e.sh - ex; hi = e.y + e.sh; }
            else if (edge == 2u) { x -= gap; lo = e.x[lens];        hi = e.x[lens] + ex; }
            else                 { x += gap; lo = e.x[lens] + e.sw - ex; hi = e.x[lens] + e.sw; }
            if (edge < 2u) { if (lo > w.t) w.t = lo; if (hi < w.b) w.b = hi; }
            else           { if (lo > w.l) w.l = lo; if (hi < w.r) w.r = hi; }
            uint8_t ident[16];
            cfw_texture_make_lut(0x0fu, ident);           /* the source as stored: REVEAL has no level (§5.4) */
            if (w.l < w.r && w.t < w.b) damage_motion_source(ctx, tr, &e, buf, &w, x, y, ident, 0);
        }
        if (record) {
            tr->last.x[0] = e.x[0]; tr->last.x[1] = e.x[1]; tr->last.y = e.y;
            tr->last.lvl = (uint8_t)e.lvl; tr->last.ext = e.ext; tr->last.set = 1;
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

/* "Meets" (§5.5): the bounding boxes of two tracks' pairs intersect — one decision on both lenses. */
static int damage_motion_areas_meet(const damage_instance *a, const damage_instance *b) {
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
    const uint8_t *sp = damage_motion_prog(ctx, in) + tr->seg_off;
    st->set = 0;
    for (uint32_t s = 0; s < tr->segs; s++) {
        if (sp[s * DMG_SEG_BYTES] == DMG_VERB_WAIT) continue;
        damage_eval e;
        damage_motion_value(ctx, in, t, s, 0, 0, &e);
        st->x[0] = e.x[0]; st->x[1] = e.x[1]; st->y = e.y; st->lvl = (uint8_t)e.lvl; st->ext = e.ext; st->set = 1;
        return;
    }
}

/* ---- mode 26 -------------------------------------------------------------------------------------- */

typedef struct {
    uint32_t sub, slot;
    damage_instance cand;     /* PLAY: the instance to open; RETARGET: the slot's, walked with its new P */
} damage_motion_msg;

static uint32_t damage_motion_need(const uint8_t *src, uint32_t srclen) {
    if (srclen < 2u) return 2u;
    if (src[1] == DMG_MOTION_PLAY) return DMG_MOTION_PLAY_LEN;
    if (src[1] == DMG_MOTION_RETARGET) return DMG_MOTION_RETARGET_LEN;
    if (src[1] == DMG_MOTION_CLOSE) return DMG_MOTION_CLOSE_LEN;
    return srclen;                                       /* an unknown sub: refused for its value below (12) */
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
    } else {
        damage_motion_copy(c, &ctx->eng_inst[m->slot], sizeof *c);
        for (uint32_t i = 0; i < 4u; i++) c->param[i] = (int16_t)rd16(src + 3u + 2u * i);
    }
}

/* Under the word: DRAW2 (9) -> ENGINE (15) -> slot, period (12; an unknown sub too; no range on P0..P3,
 * A.10) -> RETARGET of an empty slot (16) -> the record walk (5) -> areas (2) -> `none` backdrops (2) ->
 * the values after substitution (12) -> a PLAY's capture range (5) / a RETARGET's new first range
 * against the capture range (5) -> the thread and its flags at first use (11). Only then is anything
 * closed, captured or written. */
static int damage_motion_check(customCfwContext *ctx, const uint8_t *src, damage_motion_msg *m) {
    uint32_t flags = ctx->dmg_flags;                     /* read once per message (§5.8) */
    if (!(flags & DMG_FLAG_DRAW2)) { damage_refuse(src, DMG_REF_DRAW2); return -1; }
    if (!(flags & DMG_FLAG_ENGINE)) { damage_refuse(src, DMG_REF_FLAG); return -1; }
    if (m->sub > DMG_MOTION_CLOSE) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (m->sub == DMG_MOTION_CLOSE && m->slot >= DMG_ENG_SLOTS && m->slot != DMG_MOTION_ALL) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (m->sub == DMG_MOTION_CLOSE) return 0;
    if (m->slot >= DMG_ENG_SLOTS) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (m->sub == DMG_MOTION_PLAY && (src[3] < DMG_PERIOD_MIN || src[3] > DMG_PERIOD_MAX)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (m->sub == DMG_MOTION_RETARGET && ctx->eng_inst[m->slot].state == DMG_INST_EMPTY) { damage_refuse(src, DMG_REF_NO_INSTANCE); return -1; }
    damage_motion_prepare(ctx, src, m);
    if (!damage_motion_walk(ctx, &m->cand)) { damage_refuse(src, DMG_REF_RECORD); return -1; }
    if (!damage_motion_areas(&m->cand)) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }
    if (!damage_motion_backdrops(&m->cand)) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }
    if (!damage_motion_values(ctx, &m->cand, m->sub == DMG_MOTION_RETARGET)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (m->sub == DMG_MOTION_PLAY && !damage_motion_captures(ctx, &m->cand)) { damage_refuse(src, DMG_REF_RECORD); return -1; }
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
    if (m->sub == DMG_MOTION_PLAY) {
        for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
            damage_instance *o = &ctx->eng_inst[i];
            if (o->state == DMG_INST_EMPTY) continue;
            if (i == m->slot || damage_motion_areas_meet(o, c) ||
                damage_ranges_meet(c->cap_lo, c->cap_hi, o->first_lo, o->first_hi) ||
                damage_ranges_meet(c->cap_lo, c->cap_hi, o->cap_lo, o->cap_hi))
                damage_motion_close(ctx, i);
        }
        damage_motion_capture(ctx, shadow, c, lens);
        c->ordinal = 0;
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
    damage_motion_paint(ctx, c, shadow, c->T, lens, 0);          /* END, into the shadow */
    c->end_crc = damage_motion_end_crc(shadow, c, lens);
    c->t0 = FW_MS_TICK;
    in->state = DMG_INST_EMPTY;
    damage_motion_copy(in, c, sizeof *in);
    in->state = DMG_INST_DRAWING;
    for (uint32_t t = 0; t < c->tracks; t++)
        rl_add(rl, c->track[t].area[lens][0], c->track[t].area[lens][1], c->track[t].area[lens][2], c->track[t].area[lens][3]);
}

/* Mode 26 (§5.5), from image_dispatch: `present` 1 at the top level, 0 inside a batch (the batch then
 * presents). A PLAY or RETARGET presents its END (step 1 is drawn by that present's copy hook, F2b);
 * a CLOSE does not present — the next present shows the shadow, whole. Every refusal records its
 * reason and captures an outcome-2 notify; every exit after the claim lets the word down, and the word
 * goes down before any present is queued. The notifies go at the end of image_worker. */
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
    damage_motion_apply(ctx, shadow, &m, rl);
    damage_engine_letdown(ctx);
    if (m.sub == DMG_MOTION_CLOSE) return 0;
    /* the thread replans whether or not this message's own present is queued (§5.2); from a task the
     * set does not go through a queue and cannot fail for one (V, §5.2) */
    DMG_OS_FLAGS_SET(ctx->eng_flags, DMG_ENG_FLAG_BIT);
    if (present) present_shadow(state, PANEL_W, PANEL_H, rl);
    return 0;
}
