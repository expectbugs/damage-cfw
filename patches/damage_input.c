#include "cfw_context.h"

/*
 * Damage local input — Damage FIRMWARE.md §6 (C2).
 *
 * Context: this repo is the Damage build of the G2 custom firmware for Adam's own glasses
 * (../DAMAGE.md): the published patch method, one appended code block and a short list of
 * redirected call sites. This file holds the contract's §6: a binding table the phone writes
 * (image mode 27), and the input hook — the ui_task event loop's one call to the stock input
 * dispatcher, redirected here — which, when a gesture matches a bound entry on the EvenHub page,
 * opens a LOCAL instance of C1's engine (damage_motion.c) so the scroll's first picture is drawn
 * on the glasses at once, and reports the gesture to the phone (notify field 115). Every gesture
 * is then handed to the stock dispatcher unchanged: the hook never consumes. Display-rendering
 * and input work; nothing runs unless the phone arms BIND.
 *
 * Included in patches_main.c after damage_motion.c, so the engine's statics are in its unit.
 */

/* The event ids with a live entry on this lens, bit n for event id n (bit 0 the tap entry of either
 * form, 4 and 5 the scroll entries); 0 while the table is not live. Telemetry field 39, computed at each
 * read without the word (§6.8: a torn read costs one wrong `tapsLive`). */
static uint32_t damage_bind_ids(const customCfwContext *ctx) {
    if (!ctx->bind_live) return 0;
    uint32_t ids = 0;
    for (uint32_t e = 0; e < DMG_BIND_ENTRIES; e++)
        if (ctx->bind_entry[e].live && ctx->bind_entry[e].eventId < 32u) ids |= 1u << ctx->bind_entry[e].eventId;
    return ids;
}

/* A test door (host only): run while the engine's word is held, at the one place each holder below lets it
 * down, so a host test can land a release point there (host/cfw_host_shim.c `door`). Nothing on the glasses:
 * the glasses build is byte-identical without it. */
#ifdef CFW_HOST
void (*volatile host_word_door)(void);
#define DMG_HOST_DOOR() do { if (host_word_door) host_word_door(); } while (0)
#else
#define DMG_HOST_DOOR() do { } while (0)
#endif

/* ==== image mode 27: lists and bindings (FIRMWARE.md §6.3; the failure envelope is §6.11's rows) ====
 *
 *   [27][0] SET    entry u8 (0..7) · devType u8 · eventId u8 · list u8 (0..3) · step s8 · slot u8 (0..3) ·
 *                  period u8 (16..128) · prog u16 (off4) · 4 × {kind u8 (0..2), arg s16}           (23 B)
 *   [27][1] CLEAR  entry u8 (0..7, 0xFF all)                                                         (3 B)
 *   [27][2] LIST   list u8 (0..3) · items u16 (off4, 0xFFFF none) · count u16 (1..1024) · shift s16 ·
 *                  pitch s16 · mark u8                                                              (12 B)
 *
 * On the image lane, alone or in a batch; refused 8 in a self-test step (the container's list first,
 * zlib_glue.c). Not gated: no display gate, no present of its own, no fid. It claims the engine's word and
 * writes under it; a refusal records its reason (telemetry 23-25) and sends no notify. Every guard is one
 * line of the form tools/mutate.py matches. */
#define DMG_BIND_SET      0u
#define DMG_BIND_CLEAR    1u
#define DMG_BIND_LIST     2u
#define DMG_BIND_SET_LEN  23u
#define DMG_BIND_LIST_LEN 12u
#define DMG_BIND_SHORT    3u          /* CLEAR, and an unknown sub (3..255) */
#define DMG_BIND_ALL      0xFFu
#define DMG_BIND_ANY_DEV  0xFFu       /* a scroll entry's devType: any source */
#define DMG_BIND_RING     4u          /* a tap entry's devType: the ring (RING_TOUCH_SENSOR, §6.1) */
#define DMG_BIND_TAP_ID   0u          /* SINGLE_CLICK */
#define DMG_BIND_UP_ID    4u          /* UPROLL */
#define DMG_BIND_DOWN_ID  5u          /* DOWNROLL */
#define DMG_BIND_COUNT_MAX 1024u
#define DMG_BIND_KINDS    3u          /* 0 arg · 1 the item table · 2 c' × pitch + arg */

static uint32_t damage_bind_need(const uint8_t *src, uint32_t srclen) {
    if (srclen < 2u) return 2u;
    if (src[1] == DMG_BIND_SET) return DMG_BIND_SET_LEN;
    if (src[1] == DMG_BIND_LIST) return DMG_BIND_LIST_LEN;
    return DMG_BIND_SHORT;
}

/* The two entry shapes (§6.3): a scroll entry (eventId 4 or 5, devType any, step not 0) and a tap entry
 * (eventId 0, the ring, step 0). */
static int damage_bind_is_scroll(uint32_t dev, uint32_t id, int32_t step) {
    return (id == DMG_BIND_UP_ID || id == DMG_BIND_DOWN_ID) && dev == DMG_BIND_ANY_DEV && step != 0;
}
static int damage_bind_is_tap(uint32_t dev, uint32_t id, int32_t step) {
    return id == DMG_BIND_TAP_ID && dev == DMG_BIND_RING && step == 0;
}

/* One slot per list (§6.3): another live entry binding the same list to a different slot (a tap entry shares
 * its list's slot). With the table not live every entry is about to be emptied, so none counts. */
static int damage_bind_slot_taken(const customCfwContext *ctx, uint32_t entry, uint32_t list, uint32_t slot) {
    if (!ctx->bind_live) return 0;
    for (uint32_t e = 0; e < DMG_BIND_ENTRIES; e++) {
        const damage_bind_entry *o = &ctx->bind_entry[e];
        if (e != entry && o->live && o->list == list && o->slot != slot) return 1;
    }
    return 0;
}

/* SET's own check of the program (5): §5.4's structure — header, tracks, segments, enumerations, reserved
 * bytes — and no `self`, on a record inside the cache. What the parameters decide is a fire's (§6.2 step 10). */
static int damage_bind_prog_ok(customCfwContext *ctx, uint32_t prog4) {
    damage_instance probe;
    bzero((uint8_t *)&probe, sizeof probe);
    probe.prog4 = (uint16_t)prog4;
    if (!damage_motion_walk_as(ctx, &probe, 0u)) return 0;
    return !damage_motion_has_self(ctx, &probe);
}

/* Under the word, in §6.3's order: DRAW2 (9) -> BIND (15) -> values (12) -> LIST's item table (5) -> SET's
 * program (5). Reads the flags once. */
static int damage_bind_check(customCfwContext *ctx, const uint8_t *src) {
    uint32_t flags = ctx->dmg_flags;
    uint32_t sub = src[1];
    if (!(flags & DMG_FLAG_DRAW2)) { damage_refuse(src, DMG_REF_DRAW2); return -1; }
    if (!(flags & DMG_FLAG_BIND)) { damage_refuse(src, DMG_REF_FLAG); return -1; }
    if (sub > DMG_BIND_LIST) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (sub == DMG_BIND_CLEAR && src[2] >= DMG_BIND_ENTRIES && src[2] != DMG_BIND_ALL) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (sub == DMG_BIND_CLEAR) return 0;
    if (sub == DMG_BIND_LIST) {
        uint32_t items = rd16(src + 3), count = rd16(src + 5);
        if (src[2] >= DMG_BIND_LISTS) { damage_refuse(src, DMG_REF_VALUE); return -1; }
        if (count < 1u || count > DMG_BIND_COUNT_MAX) { damage_refuse(src, DMG_REF_VALUE); return -1; }
        if (items != DMG_BIND_NONE && (ctx->texture_cache == 0 || items * 4u + 2u * count > damage_cache_size(ctx))) { damage_refuse(src, DMG_REF_RECORD); return -1; }
        return 0;
    }
    uint32_t entry = src[2], dev = src[3], id = src[4], list = src[5], slot = src[7], period = src[8];
    int32_t step = (int8_t)src[6];
    uint32_t prog4 = rd16(src + 9);
    int tap = damage_bind_is_tap(dev, id, step);
    if (entry >= DMG_BIND_ENTRIES) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (list >= DMG_BIND_LISTS) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (slot >= DMG_ENG_SLOTS) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (period < DMG_PERIOD_MIN || period > DMG_PERIOD_MAX) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (src[11] >= DMG_BIND_KINDS || src[14] >= DMG_BIND_KINDS || src[17] >= DMG_BIND_KINDS || src[20] >= DMG_BIND_KINDS) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (!tap && !damage_bind_is_scroll(dev, id, step)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (damage_bind_slot_taken(ctx, entry, list, slot)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    /* a scroll entry naming 0xFFFF walks too, and no program fits there (5); a tap entry naming it is report-only */
    if (!(tap && prog4 == DMG_BIND_NONE) && !damage_bind_prog_ok(ctx, prog4)) { damage_refuse(src, DMG_REF_RECORD); return -1; }
    return 0;
}

/* The empty table (§6.3): every entry gone, every list count 0, cursor 0, mark 0, no newest S. */
static void damage_bind_empty(customCfwContext *ctx) {
    for (uint32_t e = 0; e < DMG_BIND_ENTRIES; e++) ctx->bind_entry[e].live = 0;
    for (uint32_t l = 0; l < DMG_BIND_LISTS; l++) {
        damage_bind_list *L = &ctx->bind_list[l];
        L->items = DMG_BIND_NONE; L->count = 0; L->cursor = 0; L->pitch = 0; L->mark = 0;
        L->newest = 0; L->has_newest = 0;
    }
}

/* Accepted, under the word. The first mode 27 accepted while the table is not live empties it first; then the
 * sub applies; then the table is live. LIST is always applied: the cursor moves by `shift` when that lands
 * inside the new count, else it is lost (0xFFFF), and a lost cursor stays lost; the newest S is not touched. */
static void damage_bind_apply(customCfwContext *ctx, const uint8_t *src) {
    uint32_t sub = src[1];
    if (!ctx->bind_live) damage_bind_empty(ctx);
    if (sub == DMG_BIND_CLEAR) {
        for (uint32_t e = 0; e < DMG_BIND_ENTRIES; e++)
            if (src[2] == DMG_BIND_ALL || src[2] == e) ctx->bind_entry[e].live = 0;
    } else if (sub == DMG_BIND_LIST) {
        damage_bind_list *L = &ctx->bind_list[src[2]];
        uint32_t old = L->cursor, count = rd16(src + 5);
        int32_t moved = (int32_t)old + (int16_t)rd16(src + 7);
        L->items = (uint16_t)rd16(src + 3); L->count = (uint16_t)count;
        L->pitch = (int16_t)rd16(src + 9); L->mark = src[11];
        L->cursor = (old == DMG_BIND_LOST || moved < 0 || moved >= (int32_t)count) ? (uint16_t)DMG_BIND_LOST : (uint16_t)moved;
    } else {
        damage_bind_entry *en = &ctx->bind_entry[src[2]];
        en->devType = src[3]; en->eventId = src[4]; en->list = src[5]; en->step = (int8_t)src[6];
        en->slot = src[7]; en->period = src[8]; en->prog4 = (uint16_t)rd16(src + 9);
        for (uint32_t i = 0; i < 4u; i++) {
            en->kind[i] = src[11u + 3u * i];
            en->arg[i] = (int16_t)rd16(src + 12u + 3u * i);
        }
        en->live = 1;
    }
    ctx->bind_live = 1;
}

/* Mode 27, from image_dispatch: no shadow needed, nothing presented (in a batch the batch presents). Order:
 * length (1) -> a self-test step (8, the re-check on the byte that dispatches, as mode 26's) -> the lease (3)
 * -> the word (14) -> the checks above. Every exit after the claim lets the word down. */
static int damage_op_bind(uint8_t *state, const uint8_t *src, uint32_t srclen, int present, void *rl) {
    (void)state; (void)present; (void)rl;
    customCfwContext *ctx = getCustomCfwContext();
    if (ctx == 0 || src == 0 || srclen < 1u) return -1;
    if (srclen != damage_bind_need(src, srclen)) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
    if (ctx->dmg_st_active) { damage_refuse(src, DMG_REF_MODE); return -1; }
    if (!cfw_fb_lease_active()) { damage_refuse(src, DMG_REF_NO_LEASE); return -1; }
    if (!damage_engine_claim(ctx)) { damage_refuse(src, DMG_REF_BUSY); return -1; }
    int r = damage_bind_check(ctx, src);
    if (r == 0) damage_bind_apply(ctx, src);
    DMG_HOST_DOOR();
    damage_engine_letdown(ctx);
    return r;
}
