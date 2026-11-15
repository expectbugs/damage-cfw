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
 * Built so far (the build's first piece, F1): the engine's busy word, its release points and the
 * two hooks the cache writes call. Mode 26 itself (the validator, PLAY / RETARGET / CLOSE, the
 * captures, END, close-on-meet) and the engine's thread and drawing are the build's later pieces;
 * until then mode 26 is "a mode this build has no handler for" (8) and close-on-meet has nothing to
 * close (no instance can be open).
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

/* A cache write (modes 12, 19, 25) whose entry [lo, hi) meets an open instance's read ranges closes
 * that instance first, under the word (§5.6). No instance can be open in this piece of the build. */
static void damage_motion_close_meeting_range(customCfwContext *ctx, uint32_t lo, uint32_t hi) {
    (void)ctx; (void)lo; (void)hi;
}

/* Mode 26 (§5.5): not handled in this piece of the build — a mode with no handler (8). */
static int damage_op_motion(uint8_t *state, const uint8_t *src, uint32_t srclen, int present, void *rl) {
    (void)state; (void)srclen; (void)present; (void)rl;
    damage_refuse(src, DMG_REF_MODE);
    return -1;
}
