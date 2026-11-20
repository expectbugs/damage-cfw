/*
 * The patch sources as one translation unit, for the x86 host build (host/README.md).
 *
 * Built with -m32 -DCFW_HOST. The firmware addresses the sources call and read are
 * backed by fixed mappings that cfw_host_shim.c sets up before any patch function
 * runs; nothing here runs on, or is sent to, the glasses. The two entry shims
 * written in ARM assembly are left out by their #ifndef CFW_HOST guards.
 *
 * Below the include: small non-static doors into the unit's static functions, so
 * the shim (a separate unit that needs libc headers) can drive the same entry
 * points the firmware uses.
 */
#include "../patches/patches_main.c"

int host_image_worker(void *state, uint8_t *src, uint32_t len) {
    return image_worker(state, src, len);
}

/* The body of sid-0x09 field 101 (['F','C',1,op,nonceLo,nonceHi]), exactly what
 * settings_decode_wrapper hands to the control parser. */
void host_settings_control(const uint8_t *data, uint32_t len) {
    faceclaw_apply_control(data, len);
}

/* Create the context early and give the timing calibration a value, so no
 * measurement spins waiting for a tick the host does not advance. */
void host_context_prime(void) {
    customCfwContext *ctx = getCustomCfwContext();
    if (ctx) ctx->cyc_per_ms = 250000u;
}

/* The sticky diagnostics: out[0..4] = reorder, skip, dup, snapshot overflow,
 * allocation failure. Returns 0 when there is no context yet. */
int host_flags(uint8_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx) return 0;
    out[0] = ctx->f_reorder; out[1] = ctx->f_skip; out[2] = ctx->f_dup;
    out[3] = ctx->f_snap_of; out[4] = (uint8_t)(cfw_alloc_diag() & 1u);
    return 1;
}

/* The Damage extension's state (damage_ext.c), for tests of what the left lens holds
 * but cannot report: flags, the status register, the cache generation and the
 * cache-keep latch, the direct presents and the last transfer stamp, the self-test's
 * step count, last refusal and scratch CRC, whether a texture cache is allocated, and
 * the direct-frame flag (zlib_glue.c direct_active: the physical framebuffer holds a
 * Damage frame that stock repaints must not overwrite while the lease holds). */
void host_damage_state(uint32_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx) return;
    out[0] = ctx->dmg_flags; out[1] = ctx->dmg_status; out[2] = ctx->dmg_cache_gen;
    out[3] = ctx->dmg_cache_keep_latched; out[4] = ctx->dmg_present_seq; out[5] = ctx->dmg_last_transfer_us;
    out[6] = ctx->dmg_st_seq; out[7] = ctx->dmg_st_refused; out[8] = ctx->dmg_st_crc;
    out[9] = ctx->texture_cache != 0;
    out[10] = ctx->direct_active;
    /* Phase 2 (damage_draw.c): the refusal record, the cache's size, the last transfer's path,
     * (out[17] is the shim's partial count) and the save-under slots' bytes */
    out[11] = ctx->dmg_ref_seen; out[12] = ctx->dmg_ref_mode; out[13] = ctx->dmg_ref_reason; out[14] = ctx->dmg_ref_seq;
    out[15] = ctx->texture_cache ? damage_cache_size(ctx) : 0u;
    out[16] = ctx->dmg_last_path;
    out[18] = ctx->dmg_slot_bytes;
    out[19] = ctx->dmg_direct_presented;   /* the F1.3 mark: whose frame the next refresh stamps */
}

/* ---- C1 (Damage FIRMWARE.md §5) ---------------------------------------------------------------- */

/* The engine's busy word (§5.11 row 3), held and let down by a test as the copy hook or the ui_task
 * holds it. Returns 1 when the claim won, 0 when it lost, -1 with no context. */
int host_engine_claim(void) {
    customCfwContext *ctx = peekCustomCfwContext();
    return ctx ? damage_engine_claim(ctx) : -1;
}

void host_engine_letdown(void) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (ctx) damage_engine_letdown(ctx);
}

/* Every slot set DRAWING, as open instances would be (no mode 26 in this piece of the build): what a
 * release point and a settlement must end. */
void host_engine_plant(void) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (ctx) for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) ctx->eng_inst[i].state = DMG_INST_DRAWING;
}

/* out: the word, the owed byte, a cache allocated, how many slots are not EMPTY. */
void host_engine_state(uint32_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx) return;
    out[0] = ctx->eng_busy; out[1] = ctx->eng_cache_owed; out[2] = ctx->texture_cache != 0;
    uint32_t open = 0;
    for (uint32_t i = 0; i < DMG_ENG_SLOTS; i++) open += ctx->eng_inst[i].state != DMG_INST_EMPTY;
    out[3] = open;
}

/* The context-survival check (§5.9): plant `rec` as the live context's record, then ask peek, its
 * twin and get. out: peek answered, the twin answered, get returned the same block, the old block's
 * bytes unchanged by the get, the record of the context get returned. A new context is primed as
 * host_context_prime primes the first. Returns 0 with no context. */
int host_survival(uint32_t rec, uint32_t *out) {
    customCfwContext *old = *(customCfwContext **)CFW_CTX_SLOT;   /* the slot's block, whatever peek says of it */
    if (!old || old->magic != CFW_CTX_MAGIC) return 0;
    old->dmg_alive_tick = rec;
    uint32_t before = damage_crc32((const uint8_t *)old, sizeof *old);
    out[0] = peekCustomCfwContext() != 0;
    out[1] = faceclaw_context_if_valid() != 0;
    customCfwContext *now = getCustomCfwContext();
    out[2] = now == old;
    out[3] = damage_crc32((const uint8_t *)old, sizeof *old) == before;
    out[4] = now ? now->dmg_alive_tick : 0xFFFFFFFFu;
    if (now && now != old) now->cyc_per_ms = 250000u;
    return 1;
}

/* A package that cannot fit its buffer (A.19): what the sticky field-11 bit 5 records. */
void host_send_toolong(void) {
    unsigned char buf[8], body[16];
    for (unsigned i = 0; i < sizeof body; i++) body[i] = 0;
    damage_send_package(buf, sizeof buf, 111u, body, sizeof body);
}

/* C1 (F2a): engine slot n as `inst` prints it — state, T, d, ordinal, t0, the first read range, the
 * capture range, the END CRC, tag, period, prog4, tracks, the notify sequence, the ui_task's capture mask,
 * then each track's cap4. Returns the count of values (0 with no context or a slot past 3). */
uint32_t host_motion_inst(uint32_t n, uint32_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx || n >= DMG_ENG_SLOTS) return 0;
    const damage_instance *in = &ctx->eng_inst[n];
    uint32_t k = 0;
    out[k++] = in->state; out[k++] = in->T; out[k++] = in->d; out[k++] = in->ordinal; out[k++] = in->t0;
    out[k++] = in->first_lo; out[k++] = in->first_hi; out[k++] = in->cap_lo; out[k++] = in->cap_hi;
    out[k++] = in->end_crc; out[k++] = in->tag; out[k++] = in->period; out[k++] = in->prog4; out[k++] = in->tracks;
    out[k++] = ctx->eng_seq; out[k++] = ctx->eng_ui_mask;
    for (uint32_t t = 0; t < in->tracks && t < DMG_ENG_TRACKS; t++) out[k++] = in->track[t].cap4;
    return k;
}

/* C1 (F2a): the texture cache and its size, for `cachehex`. */
const uint8_t *host_cache(uint32_t *size) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx || !ctx->texture_cache) { *size = 0; return 0; }
    *size = damage_cache_size(ctx);
    return ctx->texture_cache;
}

/* ---- C1 F2b: the engine's clock (Damage FIRMWARE.md §5.2, §5.3, §5.8) ---------------------------------- */

/* One iteration of the engine thread (its wait is not run: the shim prints the planned wait instead).
 * Returns the wait in ticks (0xFFFFFFFF for ever); 0xFFFFFFFE with no context. */
uint32_t host_engine_wake(void) {
    customCfwContext *ctx = peekCustomCfwContext();
    return ctx ? damage_engine_wake(ctx) : 0xFFFFFFFEu;
}

/* The plan, a pure function, over the context's slots and outstanding mark at `now`: out = act, wait,
 * period. Returns 0 with no context. */
int host_engine_plan(uint32_t now, uint32_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx) return 0;
    damage_plan_in in;
    damage_plan_out o;
    damage_engine_snapshot(ctx, &in);
    damage_engine_plan(&in, now, &o);
    out[0] = o.act; out[1] = o.wait; out[2] = o.period;
    return 1;
}

/* A slot planted as the thread reads it (state, t0, P, T, d), for the plan's table; nothing else of the
 * slot is written. */
void host_engine_slot(uint32_t n, uint32_t state, uint32_t t0, uint32_t period, uint32_t T, uint32_t d) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx || n >= DMG_ENG_SLOTS) return;
    damage_instance *in = &ctx->eng_inst[n];
    in->state = (uint8_t)state; in->t0 = t0; in->period = (uint8_t)period; in->T = (uint8_t)T; in->d = (uint8_t)d;
}

void host_engine_outstanding(uint32_t v) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (ctx) ctx->eng_outstanding = (uint8_t)v;
}

/* out: the outstanding mark, field 32, field 33, the notify sequence, the owed mask, field 34 and whether
 * it is sent, the stale mark, the hint latched for the next refresh. */
void host_engine_stat(uint32_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx) return;
    out[0] = ctx->eng_outstanding; out[1] = ctx->eng_frames; out[2] = ctx->eng_folds; out[3] = ctx->eng_seq;
    out[4] = ctx->eng_owed_mask; out[5] = ctx->eng_last_step_us; out[6] = ctx->eng_step_us_seen;
    out[7] = ctx->dmg_panel_stale; out[8] = ctx->dmg_hint_r_on;
}

/* Instance n's drawn and folded steps (notify fields 6 and 7), for `inst` tests of a step's count. */
void host_engine_counts(uint32_t n, uint32_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx || n >= DMG_ENG_SLOTS) return;
    out[0] = ctx->eng_inst[n].drawn; out[1] = ctx->eng_inst[n].folded;
}

/* The slot word hidden (0) and restored (1): with it hidden peek answers 0, as with no context at all, so a
 * stock refresh takes the hook's no-context path; the context's own bytes stay as they were. */
static customCfwContext *host_hidden_ctx;
void host_ctx_slot(int show) {
    customCfwContext **slot = (customCfwContext **)CFW_CTX_SLOT;
    if (!show) { if (*slot) { host_hidden_ctx = *slot; *slot = 0; } }
    else if (host_hidden_ctx) { *slot = host_hidden_ctx; host_hidden_ctx = 0; }
}

/* One wake of the thread whose context the survival check now refuses (its record planted ahead of the
 * tick for the call, then put back): the thread a later boot's context replaced. */
uint32_t host_engine_wake_stale(void) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx) return 0xFFFFFFFEu;
    uint32_t rec = ctx->dmg_alive_tick;
    ctx->dmg_alive_tick = FW_MS_TICK + 1000u;
    uint32_t w = damage_engine_wake(ctx);
    ctx->dmg_alive_tick = rec;
    return w;
}

/* ---- C1 F3: the runner's features key ------------------------------------------------------------------ */

/* The DamageCaps feature bits this build reports (field 110's field 3, damage_ext.c DMG_FEATURES). */
uint32_t host_features(void) {
    return DMG_FEATURES;
}

/* ---- C2: local input (Damage FIRMWARE.md §6) ------------------------------------------------------------ */

/* out: the table live, the lens's S, field 35, field 38, field 39, field 37 and whether it is sent. */
void host_bind_state(uint32_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx) return;
    out[0] = ctx->bind_live; out[1] = ctx->bind_seq; out[2] = ctx->bind_matched; out[3] = ctx->bind_send_fails;
    out[4] = damage_bind_ids(ctx); out[5] = ctx->bind_fire_us; out[6] = ctx->bind_fire_us_seen;
}

/* List n as `blist` prints it: items, count, cursor, pitch (as u16), mark, newest S, whether it has one.
 * Returns the count of values (0 with no context or a list past 3). */
uint32_t host_bind_list(uint32_t n, uint32_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx || n >= DMG_BIND_LISTS) return 0;
    const damage_bind_list *L = &ctx->bind_list[n];
    out[0] = L->items; out[1] = L->count; out[2] = L->cursor; out[3] = (uint16_t)L->pitch; out[4] = L->mark;
    out[5] = L->newest; out[6] = L->has_newest;
    return 7;
}

/* Entry n as `bentry` prints it: live, devType, eventId, list, step (as u8), slot, period, prog, then the four
 * {kind, arg (as u16)}. Returns the count of values. */
uint32_t host_bind_entry(uint32_t n, uint32_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx || n >= DMG_BIND_ENTRIES) return 0;
    const damage_bind_entry *e = &ctx->bind_entry[n];
    uint32_t k = 0;
    out[k++] = e->live; out[k++] = e->devType; out[k++] = e->eventId; out[k++] = e->list; out[k++] = (uint8_t)e->step;
    out[k++] = e->slot; out[k++] = e->period; out[k++] = e->prog4;
    for (uint32_t i = 0; i < 4u; i++) { out[k++] = e->kind[i]; out[k++] = (uint16_t)e->arg[i]; }
    return k;
}

/* The engine's busy word (0xFF with no context): the send and dispatch stubs read it at each call. */
uint32_t host_engine_word(void) {
    customCfwContext *ctx = peekCustomCfwContext();
    return ctx ? ctx->eng_busy : 0xFFu;
}

/* Slot n's C2 state as `loc` prints it: state, the local flag, d, T, tag. Returns the count of values. */
uint32_t host_local(uint32_t n, uint32_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx || n >= DMG_ENG_SLOTS) return 0;
    const damage_instance *in = &ctx->eng_inst[n];
    out[0] = in->state; out[1] = in->local; out[2] = in->d; out[3] = in->T; out[4] = in->tag;
    return 5;
}

/* C3 (Damage FIRMWARE.md §7.3): slot N's state, owns mark, record version and flags, and this lens's owned rect (l, t, r, b,
 * the bounding box of its tracks' rects); the queued job's rect count as present_shadow last left it. */
uint32_t host_own(uint32_t n, uint32_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx || n >= DMG_ENG_SLOTS) return 0;
    const damage_instance *in = &ctx->eng_inst[n];
    int32_t b[4];
    damage_own_box(in, damage_lens(), b);
    out[0] = in->state; out[1] = in->owns; out[2] = in->version; out[3] = in->pflags;
    out[4] = (uint32_t)b[0]; out[5] = (uint32_t)b[1]; out[6] = (uint32_t)b[2]; out[7] = (uint32_t)b[3];
    return 8;
}

/* The context's slot word holds a block (whatever peek says of it): did a get make one? */
uint32_t host_ctx_present(void) {
    return *(customCfwContext **)CFW_CTX_SLOT != 0;
}

/* S planted (`bindseq N`): the lens's sequence as a long session leaves it, so the 16-bit wrap is reached
 * without 65,536 gestures. A planted state, as `cachepoke` is. */
void host_bind_seq(uint32_t v) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (ctx) ctx->bind_seq = (uint16_t)v;
}
