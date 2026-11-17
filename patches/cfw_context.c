#include "cfw_context.h"

/* Is the slot's pointer a context of THIS boot? The range and the magic as before, then the
 * context-survival check (Damage FIRMWARE.md §5.9, C1): getCustomCfwContext records the OS tick in
 * the context, and a context whose record is ahead of the tick was written by a boot that has since
 * restarted (the tick restarts at 0; the reserved slot word and the old block keep their bytes). Such
 * a context is refused: it would hand the engine a thread handle, a cache and flags from the last
 * boot. The record is read BEFORE the tick (both volatile, so the order holds), so a later record
 * written by another task in between cannot make a live context look stale. Reads only: peek runs
 * from boot on every stock refresh (the copy hook), and after a restart the old block may already
 * belong to stock's allocator. The miss, as §5.9 states it: a context survives when the new boot's
 * first check comes later than the previous boot's last record (a short previous boot). If the
 * engine's busy word was held when that restart came (a fault inside a held section), the adopted
 * context keeps it held, and nothing in the new boot lets it down: every cache write (modes 12, 19,
 * 25) and every keyframe over an open slot is refused 14, as is every mode 26 (PLAY, RETARGET,
 * CLOSE); every release point only marks the word PENDING, so the cache is never withdrawn and op 5
 * answers ALLOCATED; all of it until the glasses restart (C1-R5 A-S1, C1-R6 A6-4). A
 * live context whose last get is 2^31 ticks (~24 days) back would also read as ahead — a get comes
 * with every lease message and every wear event, so that takes 2^31 ticks with neither — and a new
 * context is then made beside it: the old one's cache (up to 256 KiB) and the new session's must each
 * fit heap 13's arena as one block, or the new session's cache writes are refused 11 until a restart,
 * and the old context's slots and scratch stay allocated (C1-R5 A-N4). Shared by peek and by
 * settings_ext.c's faceclaw_context_if_valid, its twin. */
static inline int cfw_context_live(const customCfwContext *ctx) {
    if (((uintptr_t)ctx & 3) != 0 || (uintptr_t)ctx - 0x20000000u >= 0x00800000u ||
        ctx->magic != CFW_CTX_MAGIC)
        return 0;
    uint32_t rec = ctx->dmg_alive_tick;          /* the record first ... */
    uint32_t now = FW_MS_TICK;                   /* ... then the tick */
    return (int32_t)(rec - now) <= 0;
}

/* Return the singleton only if it already exists and passes the slot/magic and survival checks.
 * Ordinary stock refreshes pass through display_copy_hook, so that hook must never
 * allocate CFW state, and never writes it here. */
static customCfwContext *peekCustomCfwContext(void) {
    customCfwContext *ctx = *(customCfwContext **)CFW_CTX_SLOT;
    return cfw_context_live(ctx) ? ctx : 0;
}

/* Fetch (or lazily create) the CFW singleton context. Its pointer lives in the
 * explicitly reserved primary-TLSF tail (CFW_CTX_SLOT); we only ever touch that
 * word through this helper (image traffic or the private settings lease). The
 * slot ptr is range-checked to SRAM and the struct's magic verified before
 * trusting it, so warm-reset garbage can't be mistaken for a live context.
 * Returns 0 if the one-time struct malloc fails. */
/* The one-time creation, kept OUT of line. getCustomCfwContext is inlined at two dozen call
 * sites, and with the body here clang expanded the struct's zeroing into every one of them —
 * 5.7 KB of the image, and a size that moved whenever a field was added (2026-09-16 review,
 * measured: the struct grew 8 bytes and the image grew 5,716). Out of line it is one copy. */
static __attribute__((noinline)) customCfwContext *cfw_context_create(void) {
    customCfwContext *ctx = (customCfwContext *)cfw_malloc(sizeof(customCfwContext));
    if (ctx) {
        bzero((uint8_t *)ctx, sizeof(customCfwContext));
        ctx->magic = CFW_CTX_MAGIC;
        ctx->dmg_alive_tick = FW_MS_TICK;   /* this boot's record from the start: with 0 a context made at an
                                             * uptime of 2^31 ticks or more read as ahead at the next peek, and
                                             * every get made another (C1 F2a, the correction of F1's create) */
        ctx->diag_hide = 1;    /* overlay off by default; mode 7 sub 2 turns it on */
        for (uint32_t i = 0; i < CFW_FID_RING; i++) ctx->recent_fids[i] = 0xffff;  /* sentinel */
    }
    *(customCfwContext **)CFW_CTX_SLOT = ctx;      /* 0 on OOM: retried next message */
    return ctx;
}

/* A live context gets this boot's record (§5.9); a refused one is left as it is — a new context is
 * created and the slot word repointed, and nothing is written into the old block, nor is it freed
 * (it may be stock's by now). A new context gets its record at its creation (cfw_context_create). */
static customCfwContext *getCustomCfwContext(void) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (ctx == 0) return cfw_context_create();
    ctx->dmg_alive_tick = FW_MS_TICK;
    return ctx;
}
