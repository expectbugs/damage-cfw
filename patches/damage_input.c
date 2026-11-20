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
 *   [27][4] LIST-RING  LIST's body · flags u8 (bit 0 RING; bits 1-7 zero)  — C3 F5, FIRMWARE.md §7.8 (13 B)
 *
 * On the image lane, alone or in a batch; refused 8 in a self-test step (the container's list first,
 * zlib_glue.c). Not gated: no display gate, no present of its own, no fid. It claims the engine's word and
 * writes under it; a refusal records its reason (telemetry 23-25) and sends no notify. Every guard is one
 * line of the form tools/mutate.py matches. */
#define DMG_BIND_SET      0u
#define DMG_BIND_CLEAR    1u
#define DMG_BIND_LIST     2u
#define DMG_BIND_LIST_RING 4u         /* C3 F5 (§7.8) */
#define DMG_BIND_SET_LEN  23u
#define DMG_BIND_LIST_LEN 12u
#define DMG_BIND_LIST_RING_LEN 13u
#define DMG_BIND_SHORT    3u          /* CLEAR, and an unknown sub (3..255) */
#define DMG_BIND_ALL      0xFFu
#define DMG_BIND_ANY_DEV  0xFFu       /* a scroll entry's devType: any source */
#define DMG_BIND_RING     4u          /* a tap entry's devType: the ring (RING_TOUCH_SENSOR, §6.1) */
#define DMG_BIND_TAP_ID   0u          /* SINGLE_CLICK */
#define DMG_BIND_UP_ID    4u          /* UPROLL */
#define DMG_BIND_DOWN_ID  5u          /* DOWNROLL */
#define DMG_BIND_COUNT_MAX 1024u
#define DMG_BIND_KINDS    3u          /* 0 arg · 1 the item table · 2 c' × pitch + arg; C3 F5 (§7.8): 3 cursor + arg, with EFFECTS */

/* C3 F5 (§7.8): a mod n, Euclidean (never negative), n >= 1 */
static int32_t damage_euclid(int32_t a, int32_t n) {
    int32_t r = a % n;
    return r < 0 ? r + n : r;
}

static uint32_t damage_bind_need(const uint8_t *src, uint32_t srclen) {
    if (srclen < 2u) return 2u;
    if (src[1] == DMG_BIND_SET) return DMG_BIND_SET_LEN;
    if (src[1] == DMG_BIND_LIST) return DMG_BIND_LIST_LEN;
    if (src[1] == DMG_BIND_LIST_RING) return DMG_BIND_LIST_RING_LEN;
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
 * bytes — and no `self`, on a record inside the cache. What the parameters decide is a fire's (§6.2 step 10).
 * C3 (§7.2): and what a version-2 record's own bytes decide — a version-2 record only with EFFECTS armed (`effects`, the
 * flags mode 27 read once), no OWN, no `new` (and, with F3, no PIECES kind 0 or SHRINK): the walk without
 * DMG_WALK_OWN_OK. */
static int damage_bind_prog_ok(customCfwContext *ctx, uint32_t prog4, uint32_t effects) {
    damage_instance probe;
    bzero((uint8_t *)&probe, sizeof probe);
    probe.prog4 = (uint16_t)prog4;
    if (!damage_motion_walk_as(ctx, &probe, effects ? DMG_WALK_EFFECTS : 0u)) return 0;
    return !damage_motion_has_self(ctx, &probe);
}

/* Under the word, in §6.3's order: DRAW2 (9) -> ENGINE (15) -> BIND (15) -> (C3, LIST-RING only) EFFECTS (15) -> values (12)
 * -> LIST's item table (5)
 * -> SET's program (5) (ENGINE named between DRAW2 and BIND as ruled on the vector stage's report, 2026-11-18).
 * Reads the flags once. */
static int damage_bind_check(customCfwContext *ctx, const uint8_t *src) {
    uint32_t flags = ctx->dmg_flags;
    uint32_t sub = src[1];
    if (!(flags & DMG_FLAG_DRAW2)) { damage_refuse(src, DMG_REF_DRAW2); return -1; }
    if (!(flags & DMG_FLAG_ENGINE)) { damage_refuse(src, DMG_REF_FLAG); return -1; }
    if (!(flags & DMG_FLAG_BIND)) { damage_refuse(src, DMG_REF_FLAG); return -1; }
    if (sub == DMG_BIND_LIST_RING && !(flags & DMG_FLAG_EFFECTS)) { damage_refuse(src, DMG_REF_FLAG); return -1; }   /* C3 (§6.3's order, X1): EFFECTS (15) */
    if (sub > DMG_BIND_LIST && sub != DMG_BIND_LIST_RING) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (sub == DMG_BIND_CLEAR && src[2] >= DMG_BIND_ENTRIES && src[2] != DMG_BIND_ALL) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (sub == DMG_BIND_CLEAR) return 0;
    if (sub == DMG_BIND_LIST || sub == DMG_BIND_LIST_RING) {
        uint32_t items = rd16(src + 3), count = rd16(src + 5);
        if (src[2] >= DMG_BIND_LISTS) { damage_refuse(src, DMG_REF_VALUE); return -1; }
        if (count < 1u || count > DMG_BIND_COUNT_MAX) { damage_refuse(src, DMG_REF_VALUE); return -1; }
        if (sub == DMG_BIND_LIST_RING && (src[12] & 0xFEu) != 0u) { damage_refuse(src, DMG_REF_VALUE); return -1; }   /* C3 F5: flags bits 1-7 */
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
    uint32_t kinds = DMG_BIND_KINDS + ((flags & DMG_FLAG_EFFECTS) ? 1u : 0u);   /* C3 F5 (§7.8): kind 3 while EFFECTS is armed, else 12 */
    if (src[11] >= kinds || src[14] >= kinds || src[17] >= kinds || src[20] >= kinds) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (!tap && !damage_bind_is_scroll(dev, id, step)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (damage_bind_slot_taken(ctx, entry, list, slot)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    /* a scroll entry naming 0xFFFF walks too, and no program fits there (5); a tap entry naming it is report-only */
    if (!(tap && prog4 == DMG_BIND_NONE) && !damage_bind_prog_ok(ctx, prog4, flags & DMG_FLAG_EFFECTS)) { damage_refuse(src, DMG_REF_RECORD); return -1; }
    return 0;
}

/* The empty table (§6.3): every entry gone, every list count 0, cursor 0, mark 0, no newest S. */
static void damage_bind_empty(customCfwContext *ctx) {
    for (uint32_t e = 0; e < DMG_BIND_ENTRIES; e++) ctx->bind_entry[e].live = 0;
    for (uint32_t l = 0; l < DMG_BIND_LISTS; l++) {
        damage_bind_list *L = &ctx->bind_list[l];
        L->items = DMG_BIND_NONE; L->count = 0; L->cursor = 0; L->pitch = 0; L->mark = 0; L->ring = 0;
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
    } else if (sub == DMG_BIND_LIST || sub == DMG_BIND_LIST_RING) {
        damage_bind_list *L = &ctx->bind_list[src[2]];
        uint32_t old = L->cursor, count = rd16(src + 5);
        int32_t moved = (int32_t)old + (int16_t)rd16(src + 7);
        L->items = (uint16_t)rd16(src + 3); L->count = (uint16_t)count;
        L->pitch = (int16_t)rd16(src + 9); L->mark = src[11];
        L->ring = (uint8_t)(sub == DMG_BIND_LIST_RING ? (src[12] & 1u) : 0u);   /* C3 F5 (§7.8): a plain LIST clears it */
        if (L->ring && old != DMG_BIND_LOST) moved = damage_euclid(moved, (int32_t)count);   /* modulo the count, never lost */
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
 * length (1) -> the lease (3) -> the word (14) -> the checks above. A self-test step refuses mode 27 (8) before it gets
 * here: the step's own list for its top level (damage_ext.c), image_dispatch's re-check of the dispatching byte for a
 * batch inside it (zlib_glue.c); the copy of that re-check this function held could not be reached and was removed (the
 * fork's first review pass, F8). Every exit after the claim lets the word down. */
static int damage_op_bind(uint8_t *state, const uint8_t *src, uint32_t srclen, int present, void *rl) {
    (void)state; (void)present; (void)rl;
    customCfwContext *ctx = getCustomCfwContext();
    if (ctx == 0 || src == 0 || srclen < 1u) return -1;
    if (srclen != damage_bind_need(src, srclen)) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
    if (!cfw_fb_lease_active()) { damage_refuse(src, DMG_REF_NO_LEASE); return -1; }
    if (!damage_engine_claim(ctx)) { damage_refuse(src, DMG_REF_BUSY); return -1; }
    int r = damage_bind_check(ctx, src);
    if (r == 0) damage_bind_apply(ctx, src);
    DMG_HOST_DOOR();
    damage_engine_letdown(ctx);
    return r;
}

/* ==== the input hook and the fire (FIRMWARE.md §6.1, §6.2; the failure envelope is §6.11's rows) ====
 *
 * The site: `bl 0x00442D86` at 0x00443FB0, the ui_task event loop's only call to the stock input dispatcher
 * (FUN_004437E0: `ldrb r0,[r7]; cmp r0,#7; bne …; ldr r1,[r7,#8]; ldr.w r0,[pc,#0x4f4]` = the record
 * 0x2034DC30, then the call; research/fwread.py dis 0x443fa4 0x443fb4 and calls 0x442d86, which finds that one
 * site — read for F1 2026-11-18). The record is {u16 devType @0, u32 eventId @2, u32 value @6} (§6.1; the
 * dispatcher reads exactly these ten bytes at 0x00442D8C-0x00442DBE). The loop refills the record for every
 * message, so the hook copies its ten bytes and keeps no pointer.
 *
 * The hook never consumes: its one return is the stock dispatcher called with the unchanged record and length,
 * as a tail call returning its result, after its own work — so the stock path, the phone's scroll message and
 * its click stay as they are. It finds the context with peek, never get. Before BIND is armed it costs a
 * lookup, a flag test and the stock call. */
typedef int (*dmg_dispatch_fn)(const uint8_t *record, uint32_t len);
#define DMG_INPUT_DISPATCH ((dmg_dispatch_fn)0x00442D87u)   /* FUN_00442D86, the stock input dispatcher (V, §6.1) */
/* The EvenHub page test the inherited ring_release makes (gesture_fwd.c 76-79, V-src): FUN_0045F8E6 on the
 * foreground UI context word 0x200744D0 (FUN_00442D86 loads it through the literal at 0x00443750), mode 0xE0. */
typedef int *(*dmg_ui_mode_fn)(void *g);
#define DMG_UI_MODE      ((dmg_ui_mode_fn)0x0045F8E7u)
#define DMG_UI_CTX       (*(void *volatile *)0x200744D0u)
#define DMG_APP_EVENHUB  0xE0
#define DMG_RECORD_BYTES 10u
#define DMG_APPLIED_FIELD 115u                             /* notify field 115 DamageApplied (§6.5) */
#define DMG_FIRE_EDGE    0x100u                            /* the fire's result: the staged edge (outcome 1) */

_Static_assert(DMG_APPLIED_BODY_MAX + DMG_PACKAGE_OVERHEAD <= sizeof(((customCfwContext *)0)->bind_send_buf),
               "a notify-115 package must fit the ui_task's buffer");

/* One report (§6.5) before it is encoded. `full` 0: refused 3 or 14, decided before the reads under the word
 * (fields 1, 2, 3, 5, 6, 15 only); `params` 1: fields 10-14 (outcome drew, and reasons 17 and (C3, §7.3) 19, of an
 * entry with a program). */
typedef struct {
    uint32_t event_id, uptime, us;
    uint16_t seq, dev, cursor, prog4;
    int16_t  P[4];
    uint8_t  entry, outcome, reason, list, slot, mark, full, params, timed;   /* timed: field 16 measured (F7) */
    uint8_t  wrapped;                                    /* C3 F5 (§7.8): field 18, the ring's v differed from c' */
    uint16_t next;                                       /* C3 F5: the cursor the fire sets, c' */
} damage_applied;

static unsigned damage_applied_encode(const damage_applied *a, unsigned char *b) {
    unsigned k = damage_put_varint_field(b, 1, a->seq);
    k += damage_put_varint_field(b + k, 2, a->dev);
    k += damage_put_varint_field(b + k, 3, a->event_id);
    if (a->full) k += damage_put_varint_field(b + k, 4, a->entry);
    k += damage_put_varint_field(b + k, 5, a->outcome);
    k += damage_put_varint_field(b + k, 6, a->reason);
    if (a->full) {
        k += damage_put_varint_field(b + k, 7, a->list);
        k += damage_put_varint_field(b + k, 8, a->cursor);
        k += damage_put_varint_field(b + k, 9, a->slot);
        if (a->params) {
            for (uint32_t i = 0; i < 4u; i++) k += damage_put_varint_field(b + k, 10u + i, (uint16_t)a->P[i]);
            k += damage_put_varint_field(b + k, 14, a->prog4);
        }
    }
    k += damage_put_varint_field(b + k, 15, a->uptime);
    if (a->full && a->timed) k += damage_put_varint_field(b + k, 16, a->us);   /* omitted when the counter did not run */
    if (a->full) k += damage_put_varint_field(b + k, 17, a->mark);
    if (a->full && a->outcome == 0u && a->wrapped) k += damage_put_varint_field(b + k, 18, 1u);   /* C3 F5: drew only */
    return k;
}

/* The report, through the stock sender (RIGHT only; LEFT's sends nothing): a non-zero result adds 1 to field
 * 38, and nothing is retried (§6.2 step 15). */
static void damage_applied_send(customCfwContext *ctx, const damage_applied *a) {
    unsigned char body[DMG_APPLIED_BODY_MAX];
    unsigned len = damage_applied_encode(a, body);
    if (damage_send_package(ctx->bind_send_buf, sizeof ctx->bind_send_buf, DMG_APPLIED_FIELD, body, len) != 0)
        ctx->bind_send_fails++;
}

/* Step 2's match, without the word: the lowest-numbered live entry — id 4 or 5 against a scroll entry (any
 * devType), id 0 with devType 4 against a tap entry (SET admits no other shape). */
static int damage_input_match(const customCfwContext *ctx, uint32_t dev, uint32_t id) {
    for (uint32_t e = 0; e < DMG_BIND_ENTRIES; e++) {
        const damage_bind_entry *en = &ctx->bind_entry[e];
        if (en->live && en->eventId == id && (en->devType == DMG_BIND_ANY_DEV || en->devType == dev)) return (int)e;
    }
    return -1;
}

/* A local instance in the close set (§6.2 step 11): the slot's instance and every open instance whose areas
 * meet the fire's — drawing, holding or done (a present on the stock path turns one done and leaves its flag,
 * D1). `c` 0: the slot only (the report-only entry's test). */
static int damage_input_local_in(const customCfwContext *ctx, uint32_t slot, const damage_instance *c) {
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
        const damage_instance *o = &ctx->eng_inst[i];
        if (o->state == DMG_INST_EMPTY || !o->local) continue;
        if (i == slot || (c != 0 && damage_motion_areas_meet(o, c))) return 1;
    }
    return 0;
}

/* C3 (FIRMWARE.md §7.3, §6.2 step 11): an owning instance in the close set — the slot's instance and every open instance
 * whose areas meet the fire's (an owner by its owned rect, damage_motion_areas_meet). Drawing, waiting or done alike. */
static int damage_input_owner_in(const customCfwContext *ctx, uint32_t slot, const damage_instance *c) {
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
        const damage_instance *o = &ctx->eng_inst[i];
        if (o->state == DMG_INST_EMPTY || !o->owns) continue;
        if (i == slot || damage_motion_areas_meet(o, c)) return 1;
    }
    return 0;
}

/* The close set closed, in slot order: a local instance of the fire's own slot silently whatever its state
 * (this fire's report names the slot; nothing waits on its body), every other one as any close — a drawing
 * one's outcome-1 body captured for the send after the let-down, a done one silently. Each sets the stale mark. */
static void damage_input_close_set(customCfwContext *ctx, uint32_t slot, const damage_instance *c) {
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) {
        damage_instance *o = &ctx->eng_inst[i];
        if (o->state == DMG_INST_EMPTY) continue;
        if (i == slot && o->local) { o->state = DMG_INST_EMPTY; ctx->dmg_panel_stale = 1; }
        else if (i == slot || damage_motion_areas_meet(o, c)) damage_motion_close(ctx, i);
    }
}

/* Step 9's parameters at the new cursor cn: kind 0 the arg; kind 1 the item table's entry at cn + arg (no table,
 * or outside the list: the edge); kind 2 cn × pitch + arg in s32, outside s16 refused 12. In parameter order,
 * the first that fails decides. The item table is inside the cache (LIST checked it, and every release point
 * that takes the cache makes the table not live); the bound below is a guard on that, 5. */
static uint32_t damage_input_params(customCfwContext *ctx, const damage_bind_entry *en, const damage_bind_list *L,
                                    int32_t cn, int16_t *P) {
    for (uint32_t i = 0; i < 4u; i++) {
        int32_t v = en->arg[i];
        if (en->kind[i] == 1u) {
            int32_t at = cn + en->arg[i];
            if (L->ring && L->items != DMG_BIND_NONE) at = damage_euclid(at, (int32_t)L->count);   /* C3 F5: (v + arg) mod count */
            if (L->items == DMG_BIND_NONE || at < 0 || at >= (int32_t)L->count) return DMG_FIRE_EDGE;
            uint32_t off = (uint32_t)L->items * 4u + 2u * (uint32_t)at;
            if (ctx->texture_cache == 0 || off + 2u > damage_cache_size(ctx)) return DMG_REF_RECORD;
            v = (int16_t)rd16(ctx->texture_cache + off);
        } else if (en->kind[i] == 2u) {
            v = cn * (int32_t)L->pitch + en->arg[i];
            if (v < -32768 || v > 32767) return DMG_REF_VALUE;
        } else if (en->kind[i] == 3u) {                   /* C3 F5 (§7.8): the cursor before the move + arg, in s32 */
            v = (int32_t)L->cursor + en->arg[i];
            if (v < -32768 || v > 32767) return DMG_REF_VALUE;
        }
        P[i] = (int16_t)v;
    }
    return 0;
}

/* Steps 7-11 under the word, in §6.2's order. 0: the fire may draw (or, for a report-only entry, report);
 * DMG_FIRE_EDGE: the staged edge; else the reason. Reads the flags and `bind_live` once; the entry and its list
 * were read by the caller under the word. Each check is one line. */
static uint32_t damage_input_decide(customCfwContext *ctx, const damage_bind_entry *en, const damage_bind_list *L,
                                    damage_instance *c, damage_applied *a) {
    uint32_t flags = ctx->dmg_flags;
    if (!(flags & DMG_FLAG_DRAW2) || !(flags & DMG_FLAG_ENGINE) || !(flags & DMG_FLAG_BIND) || !ctx->bind_live) return DMG_REF_FLAG;
    /* C3 F5 (§7.8, step 7): a RING list, or an entry with a kind-3 parameter, needs EFFECTS (15) */
    uint32_t k3 = en->kind[0] == 3u || en->kind[1] == 3u || en->kind[2] == 3u || en->kind[3] == 3u;
    if ((L->ring || k3) && !(flags & DMG_FLAG_EFFECTS)) return DMG_REF_FLAG;
    if (L->cursor == DMG_BIND_LOST) return DMG_REF_LOST;
    if (en->prog4 == DMG_BIND_NONE && damage_input_local_in(ctx, en->slot, 0)) return DMG_REF_TAP_LOCAL;   /* report-only: step 11's test */
    if (en->prog4 == DMG_BIND_NONE) return 0;
    int32_t cn = (int32_t)L->cursor + en->step;          /* the virtual cursor v (a RING list's, unwrapped) */
    if (L->ring && L->count == 1u && en->step != 0) return DMG_FIRE_EDGE;   /* C3 F5: a one-item ring's scroll; its tap is not */
    if (!L->ring && (cn < 0 || cn >= (int32_t)L->count)) return DMG_FIRE_EDGE;
    a->next = (uint16_t)(L->ring ? damage_euclid(cn, (int32_t)L->count) : cn);   /* c' */
    a->wrapped = (uint8_t)(cn != (int32_t)a->next);
    uint32_t r = damage_input_params(ctx, en, L, cn, a->P);
    if (r != 0) return r;
    bzero((uint8_t *)c, sizeof *c);
    c->period = en->period; c->prog4 = en->prog4; c->cap4 = DMG_NO_CAPTURE;
    for (uint32_t i = 0; i < 4u; i++) c->param[i] = a->P[i];
    c->fast = (uint8_t)DMG_FAST_CHOICE((flags & DMG_FLAG_EFFECTS) != 0u);   /* C3 F2 (§7.12): the path, by the EFFECTS this fire read */
    if (!damage_motion_walk_as(ctx, c, DMG_WALK_NAMES | DMG_WALK_KEEP | ((flags & DMG_FLAG_EFFECTS) ? DMG_WALK_EFFECTS : 0u))) return DMG_REF_RECORD;   /* C3: no OWN, version 2 with EFFECTS (§7.2) */
    if (damage_motion_has_self(ctx, c)) return DMG_REF_RECORD;
    if (!damage_motion_areas(c)) return DMG_REF_BOUNDS;
    if (!damage_motion_backdrops(ctx, c)) return DMG_REF_BOUNDS;
    if (!damage_motion_values(ctx, c)) return DMG_REF_VALUE;
    /* C3 F5 (§7.12): the step budget after the values (12) — the close set the fire leaves (no capture range) */
    if (!damage_budget_ok(ctx, c, en->slot, damage_motion_closes(ctx, c, en->slot, DMG_MOTION_ALL))) return DMG_REF_VALUE;
    if (!damage_engine_start(ctx)) return DMG_REF_NO_MEMORY;
    a->params = 1;                                       /* computed: a drew, a 17 or (C3) a 19 report carries 10-14 */
    if (damage_input_owner_in(ctx, en->slot, c)) return DMG_REF_OWNED;   /* C3 (§7.3): step 11, before 17's test */
    if (en->step == 0 && damage_input_local_in(ctx, en->slot, c)) return DMG_REF_TAP_LOCAL;
    return 0;
}

/* Step 12: the local instance (§6.4) — tag S, t0 now, d 0, the entry's period, the program's T, its first read
 * range from the walk, no capture range, the hook's entry stamp; END is not written, the shadow is not touched. */
static void damage_input_open(customCfwContext *ctx, uint32_t slot, damage_instance *c, uint32_t seq, uint32_t c0,
                              uint32_t timed) {
    damage_instance *in = &ctx->eng_inst[slot];
    for (uint32_t t = 0; t < c->tracks; t++) { c->track[t].cap4 = DMG_NO_CAPTURE; c->track[t].last.set = 0; }
    c->cap_lo = 0; c->cap_hi = 0;
    c->tag = (uint16_t)seq; c->ordinal = 0; c->end_crc = 0; c->d = 0; c->drawn = 0; c->folded = 0; c->step_us_max = 0;
    c->local = 1; c->entry_dwt = c0; c->entry_timed = (uint8_t)timed;
    c->state = DMG_INST_EMPTY;
    c->t0 = FW_MS_TICK;
    in->state = DMG_INST_EMPTY;
    damage_motion_copy(in, c, sizeof *in);
    if (c->fast) damage_motion_copy(ctx->eng_start[slot], ctx->eng_start[DMG_KEEP_CAND], sizeof ctx->eng_start[0]);   /* C3 F2 */
    in->state = DMG_INST_DRAWING;
}

/* The fire (§6.2 steps 2-15) on this lens's ui_task, inside the hook. Every exit after the claim lets the word
 * down before any send and before the stock call; no send, allocation or free while the word is held. */
static __attribute__((noinline)) void damage_input_fire(customCfwContext *ctx, const uint8_t *record) {
    uint8_t rec[DMG_RECORD_BYTES];
    damage_motion_copy(rec, record, DMG_RECORD_BYTES);
    uint32_t dev = (uint32_t)rec[0] | (uint32_t)rec[1] << 8;
    uint32_t id = (uint32_t)rec[2] | (uint32_t)rec[3] << 8 | (uint32_t)rec[4] << 16 | (uint32_t)rec[5] << 24;
    if (!(ctx->dmg_flags & DMG_FLAG_BIND) || !ctx->bind_live) return;          /* step 2: the hint, without the word */
    int e = damage_input_match(ctx, dev, id);
    if (e < 0) return;
    /* a matched entry: the cycle counter turned on as upstream's cfw_time_start turns it on at every timed present (stock
     * clears TRCENA in a power path), then the fire's entry stamp for fields 16 and 37; nothing is written on a touch
     * that matches no entry (C2-decisions R.1). A counter found stopped at the interval's end still leaves the figure out. */
    cfw_dwt_enable();
    uint32_t c0 = DMG_DWT_CYCCNT, timed = damage_dwt_running();
    int *page = DMG_UI_MODE(DMG_UI_CTX);                                        /* step 3: the EvenHub page in front */
    if (page == 0 || *page != DMG_APP_EVENHUB) return;
    damage_applied a;
    bzero((uint8_t *)&a, sizeof a);
    a.seq = __atomic_add_fetch(&ctx->bind_seq, (uint16_t)1u, __ATOMIC_SEQ_CST);   /* step 4: S, whatever follows */
    a.uptime = FW_MS_TICK;
    a.dev = (uint16_t)dev; a.event_id = id; a.entry = (uint8_t)e;
    ctx->bind_matched++;                                                        /* field 35 (the ui_task's alone) */
    uint32_t opened = 0;
    if (!cfw_fb_lease_active()) {                                               /* step 5 (a lapse noticed is a release point) */
        a.outcome = 2; a.reason = DMG_REF_NO_LEASE;
    } else if (!damage_engine_claim(ctx)) {                                     /* step 6 */
        a.outcome = 2; a.reason = DMG_REF_BUSY;
    } else {
        damage_bind_entry en = ctx->bind_entry[e];                              /* step 7: each read once, under the word */
        damage_bind_list *L = &ctx->bind_list[en.list];
        damage_instance c;
        uint32_t r = damage_input_decide(ctx, &en, L, &c, &a);
        if (r == 0 && en.prog4 != DMG_BIND_NONE) {                              /* steps 11-12: close, open */
            damage_input_close_set(ctx, en.slot, &c);
            damage_input_open(ctx, en.slot, &c, a.seq, c0, timed);
            L->newest = a.seq; L->has_newest = 1;
            L->cursor = a.next;                                                   /* c' (C3 F5: a RING list's, wrapped) */
            opened = 1;
        }
        a.full = 1;
        a.outcome = r == 0 ? 0u : r == DMG_FIRE_EDGE ? 1u : 2u;
        a.reason = (uint8_t)(a.outcome == 2u ? r : 0u);
        a.params = (uint8_t)(a.params && (r == 0 || r == DMG_REF_TAP_LOCAL || r == DMG_REF_OWNED));
        a.list = en.list; a.slot = en.slot; a.cursor = L->cursor; a.mark = L->mark; a.prog4 = en.prog4;
        DMG_HOST_DOOR();
        damage_engine_letdown(ctx);                                             /* step 13 */
        a.timed = (uint8_t)(timed && damage_dwt_running());                     /* field 16 only when the counter ran */
        a.us = damage_engine_us(ctx, c0);                                       /* field 16: entry to the let-down */
    }
    if (opened) DMG_OS_FLAGS_SET(ctx->eng_flags, DMG_ENG_FLAG_BIT);             /* step 14: the thread draws step 1 */
    damage_motion_send_ui(ctx);                                                 /* step 15: the captured 114 bodies, */
    damage_applied_send(ctx, &a);                                               /* then the report */
}

/* The hook (§6.2), from the patched site. One return: the stock dispatcher with the unchanged record and length. With
 * no context it is the peek and the stock call, nothing before them; the fire's entry stamp (fields 16, 37) is taken at
 * a matched entry, after the counter is turned on (C2-decisions R.1). */
int damage_input_hook(const uint8_t *record, uint32_t len) {
    customCfwContext *ctx = peekCustomCfwContext();                             /* step 1: peek, never get */
    if (ctx != 0) damage_input_fire(ctx, record);
    return DMG_INPUT_DISPATCH(record, len);                                     /* step 16 */
}
