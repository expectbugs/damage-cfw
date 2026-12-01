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

/* AF1 (Damage FIRMWARE.md §12.5): the column map against C3's pixel-at-a-time writer on §7.5's inputs — random areas (odd
 * and even l and Wa), anchors, sizes W(k) <= W(b) <= Wa, a random G and random source and destination rows; a destination
 * row whose 320 bytes differ anywhere is a mismatch. Returns the mismatches, *first the first one's case index (or N), and
 * the cases with an odd l, an odd Wa and an odd edge of the kept span. The same xorshift generator as fastdiff's. */
static uint32_t sdiff_rng;
static uint32_t sdiff_next(void) { sdiff_rng ^= sdiff_rng << 13; sdiff_rng ^= sdiff_rng >> 17; sdiff_rng ^= sdiff_rng << 5; return sdiff_rng; }
static uint32_t sdiff_upto(uint32_t n) { return n ? sdiff_next() % n : 0u; }
static uint8_t sdiff_a[320], sdiff_b[320], sdiff_src[320], sdiff_ck[80], sdiff_cb[80];
static uint16_t sdiff_pos[640];
uint32_t host_shrink_diff(uint32_t seed, uint32_t cases, uint32_t *first, uint32_t *oddl, uint32_t *oddw, uint32_t *odde) {
    sdiff_rng = seed ? seed : 1u;
    uint32_t bad = 0;
    *first = cases; *oddl = 0; *oddw = 0; *odde = 0;
    for (uint32_t n = 0; n < cases; n++) {
        int32_t Wa = 1 + (int32_t)sdiff_upto(sdiff_upto(4u) == 0u ? 640u : 64u), l = (int32_t)sdiff_upto(641u - (uint32_t)Wa);
        int32_t Wb = (int32_t)sdiff_upto((uint32_t)Wa + 1u), Wk = (int32_t)sdiff_upto((uint32_t)Wb + 1u);
        uint32_t anchor = sdiff_upto(3u);
        uint8_t G16[16];
        for (uint32_t i = 0; i < 16u; i++) G16[i] = (uint8_t)sdiff_upto(16u);
        for (uint32_t i = 0; i < 320u; i++) { sdiff_src[i] = (uint8_t)sdiff_next(); sdiff_a[i] = sdiff_b[i] = (uint8_t)sdiff_next(); }
        int32_t k0 = damage_shrink_at(anchor, Wa, Wk), b0 = damage_shrink_at(anchor, Wa, Wb);
        damage_drop_pos((uint32_t)Wa, sdiff_pos);
        damage_drop_mark((uint32_t)Wa, (uint32_t)Wk, sdiff_ck); damage_drop_mark((uint32_t)Wa, (uint32_t)Wb, sdiff_cb);
        damage_shrink_row(sdiff_a, sdiff_src, sdiff_pos, l, Wa, Wk, Wb, k0, b0, G16);
        damage_shrink_row_px(sdiff_b, 0, sdiff_src, sdiff_ck, sdiff_cb, l, Wa, k0, b0, G16);
        uint32_t same = 1;
        for (uint32_t i = 0; i < 320u; i++) same &= sdiff_a[i] == sdiff_b[i];
        if (!same) { if (bad == 0u) *first = n; bad++; }
        *oddl += (uint32_t)l & 1u; *oddw += (uint32_t)Wa & 1u; *odde += (uint32_t)(((l + k0) | (l + k0 + Wk)) & 1);
    }
    return bad;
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

/* C4 F3 (Damage FIRMWARE.md §8.6): Pulse's fields as the context holds them: count, generation, mark, last posted level,
 * has a due time, the due time, posts, T0, period, depth (sign-extended), attack, decay. Returns 0 with no context. */
int host_pulse_state(uint32_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx) return 0;
    out[0] = ctx->pulse_count; out[1] = ctx->pulse_gen; out[2] = ctx->pulse_mark; out[3] = ctx->pulse_last;
    out[4] = ctx->pulse_has_due; out[5] = ctx->pulse_due; out[6] = ctx->pulse_posts; out[7] = ctx->pulse_t0;
    out[8] = ctx->pulse_period; out[9] = (uint32_t)(int32_t)ctx->pulse_depth; out[10] = ctx->pulse_attack;
    out[11] = ctx->pulse_decay;
    return 1;
}

/* The generation byte planted (an odd value: a writer in the middle of its write, as the engine thread would see it). */
void host_pulse_gen(uint32_t v) {
    customCfwContext *ctx = getCustomCfwContext();
    if (ctx) ctx->pulse_gen = (uint8_t)v;
}

/* Telemetry 43's count planted (its u32 wrap). */
void host_pulse_posts(uint32_t v) {
    customCfwContext *ctx = getCustomCfwContext();
    if (ctx) ctx->pulse_posts = v;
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

/* C3 F5: slot n's kept step budget cost C (`cost N`), 64-bit */
unsigned long long host_cost(uint32_t n) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx || n >= DMG_ENG_SLOTS) return 0ull;
    return (unsigned long long)ctx->eng_inst[n].cost[0] | ((unsigned long long)ctx->eng_inst[n].cost[1] << 32);
}

/* C3 F5: list n's RING flag (`ring N`); 0xFF for no such list */
uint32_t host_bind_ring(uint32_t n) {
    customCfwContext *ctx = peekCustomCfwContext();
    return ctx && n < DMG_BIND_LISTS ? ctx->bind_list[n].ring : 0xFFu;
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
    out[8] = in->fast;                                   /* C3 F2: the path bit */
    return 9;
}

/* C3 F2: a CRC-32 of the whole context block (the destroy site's EFFECTS-clear pin: nothing written) */
uint32_t host_ctx_crc(void) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx) return 0;
    const uint8_t *b = (const uint8_t *)ctx;
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t i = 0; i < sizeof *ctx; i++) {
        crc ^= b[i];
        for (int k = 0; k < 8; k++) crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}

/* C3 F2: slot N's (4: the candidate row) kept start for track T, segment S: pos, len, passed, row */
uint32_t host_keep(uint32_t n, uint32_t t, uint32_t s, uint32_t *out) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (!ctx || n > DMG_ENG_SLOTS || t >= DMG_ENG_TRACKS || s >= 8u) return 0;
    const damage_seg_start *k = &ctx->eng_start[n][t * 8u + s];
    out[0] = k->pos; out[1] = k->len; out[2] = k->passed; out[3] = k->row;
    return 4;
}

/* C3 F2 (Damage FIRMWARE.md §7.12): the differential test of the fast DRAW path against the installed renderers. Each case:
 * a random record (w 1..640, h 1..2048, runs of random length, levels 0..15 with long and short runs), a random clip inside
 * the panel, offsets that may be negative or past the panel, unscaled or scaled to H 1..2048, a random level ramp (0..15,
 * inverse or not), transparency or not, and a kept start at a random row at or above the first row the draw shows (0, the
 * row itself, or between). C2's renderer (damage_render_runs / damage_render_scaled, the whole stream) draws into one
 * framebuffer, the fast one (damage_fast_draw from the start damage_rle_keep kept) into a copy of it; any byte that
 * differs is a mismatch. Returns the mismatches, *first the first one's case index (or N), *scaled the scaled cases,
 * *rows the cases whose start was not row 0. A xorshift generator: the same seed, the same cases. */
static uint32_t diff_rng;
static uint32_t diff_next(void) { diff_rng ^= diff_rng << 13; diff_rng ^= diff_rng >> 17; diff_rng ^= diff_rng << 5; return diff_rng; }
static uint32_t diff_upto(uint32_t n) { return n ? diff_next() % n : 0u; }
static uint8_t diff_rec[4u * 640u * 2048u];              /* room for any stream the generator writes (a token per 1+ pixels) */
static uint8_t diff_fb_a[153600], diff_fb_b[153600];
uint32_t host_fast_diff(uint32_t seed, uint32_t cases, uint32_t *first, uint32_t *scaled, uint32_t *rows) {
    diff_rng = seed ? seed : 1u;
    uint32_t bad = 0;
    *first = cases; *scaled = 0; *rows = 0;
    for (uint32_t n = 0; n < cases; n++) {
        uint32_t w = 1u + diff_upto(diff_upto(4u) == 0u ? 640u : 64u);
        uint32_t h = 1u + diff_upto(diff_upto(4u) == 0u ? 2048u : 96u);
        uint32_t total = w * h, idx = 0, pos = 0, cap = sizeof diff_rec - 8u;
        uint8_t level = (uint8_t)diff_upto(16u);
        while (idx < total && pos + 4u <= cap) {
            uint32_t left = total - idx, run;
            uint32_t form = diff_upto(10u);
            if (form < 5u) run = 1u + diff_upto(15u);                 /* a 1-byte token */
            else if (form < 8u) run = 16u + diff_upto(240u);          /* a 2-byte token */
            else run = 256u + diff_upto(3000u);                       /* a 4-byte token */
            if (run > left) run = left;
            if (diff_upto(3u)) level = (uint8_t)diff_upto(16u);
            if (run < 16u) { diff_rec[pos++] = (uint8_t)((run << 4) | level); }
            else if (run < 256u) { diff_rec[pos++] = level; diff_rec[pos++] = (uint8_t)run; }
            else { diff_rec[pos++] = level; diff_rec[pos++] = 0; diff_rec[pos++] = (uint8_t)run; diff_rec[pos++] = (uint8_t)(run >> 8); }
            idx += run;
        }
        if (idx < total) { h = idx / w; if (h == 0u) { n--; continue; } total = w * h; }   /* the cap hit: a shorter record */
        /* re-walk to the stream's exact length for w x h (the cap may have cut a run) */
        damage_seg_start full;
        uint32_t len, span;
        if (!damage_rle_keep(diff_rec, pos, w, h, 0u, &full, &len, 0u, 0u, &span)) { n--; continue; }
        damage_clip c;
        int32_t cl = (int32_t)diff_upto(640u), ct = (int32_t)diff_upto(480u);
        c.l = cl; c.t = ct; c.r = cl + 1 + (int32_t)diff_upto(640u - (uint32_t)cl); c.b = ct + 1 + (int32_t)diff_upto(480u - (uint32_t)ct);
        uint32_t H = diff_upto(2u) ? 0u : 1u + diff_upto(diff_upto(3u) ? 2048u : 64u);
        int32_t outH = (int32_t)(H ? H : h);
        int32_t x0 = (int32_t)diff_upto(640u + w + 40u) - (int32_t)w - 20;
        int32_t y0 = (int32_t)diff_upto(480u + (uint32_t)outH + 40u) - outH - 20;
        uint8_t lut[16], bt[256];
        cfw_texture_make_lut((uint8_t)(diff_upto(16u) | (diff_upto(2u) ? CFW_TEXTURE_OPT_INVERSE : 0u)), lut);
        for (uint32_t i = 0; i < 256u; i++) bt[i] = (uint8_t)((lut[i >> 4] << 4) | lut[i & 15u]);
        int transparent = (int)diff_upto(2u);
        /* the kept start: a row at or above the first source row shown (if any) */
        int32_t r0 = c.t - y0 > 0 ? c.t - y0 : 0, r1 = c.b - y0 < outH ? c.b - y0 : outH;
        uint32_t firstrow = r0 < r1 ? (H ? damage_scale_row((uint32_t)r0, h, H) : (uint32_t)r0) : h;
        uint32_t pick = diff_upto(3u), R = pick == 0u ? 0u : pick == 1u ? firstrow : diff_upto(firstrow + 1u);
        damage_seg_start keep;
        damage_rle_keep(diff_rec, len, w, h, R, &keep, &len, 0u, 0u, &span);
        for (uint32_t i = 0; i < sizeof diff_fb_a; i++) diff_fb_a[i] = (uint8_t)diff_next();
        for (uint32_t i = 0; i < sizeof diff_fb_a; i++) diff_fb_b[i] = diff_fb_a[i];
        if (H) damage_render_scaled(diff_fb_a, 320u, &c, x0, y0, diff_rec, len, w, h, H, lut, transparent);
        else damage_render_runs(diff_fb_a, 320u, &c, x0, y0, diff_rec, len, w, h, lut, transparent);
        uint8_t rowbuf[320];
        damage_fast_draw(diff_fb_b, 320u, &c, x0, y0, diff_rec, &keep, w, h, 0u, H, 0u, lut, bt, rowbuf, transparent);
        int same = 1;
        for (uint32_t i = 0; i < sizeof diff_fb_a && same; i++) same = diff_fb_a[i] == diff_fb_b[i];
        if (!same) { if (bad == 0u) *first = n; bad++; }
        if (H) (*scaled)++;
        if (R) (*rows)++;
    }
    return bad;
}

/* C4 F1 (Damage FIRMWARE.md §8.8): the differential test of the tighter glyph walk against C3's. Each case: a glyph of
 * v1 size (w, h 1..255, mostly small) or, one case in four, of v2 size (w 1..640, h 1..2048: ROWS' PIECE); a stream of
 * random tokens (the 1-, 2- and 4-byte forms, level 0 often), which may end short of w x h pixels or run past them; the
 * bytes the walk may read the stream's own, cut shorter, or longer with random bytes after; a random clip inside the panel
 * (now and then the whole panel or an empty one); offsets above, below, left of and right of it; a random LUT. C3's walk
 * draws into one framebuffer, the new one into a copy of it; any byte that differs is a mismatch. Returns the mismatches,
 * *first the first one's case index (or N), *big the v2-sized cases, *above the cases with rows above the clip, *below the
 * cases with rows at or below its bottom. The same xorshift generator as `fastdiff`. */
uint32_t host_glyph_rand(uint32_t seed, uint32_t cases, uint32_t *first, uint32_t *big, uint32_t *above, uint32_t *below) {
    diff_rng = seed ? seed : 1u;
    uint32_t bad = 0;
    *first = cases; *big = 0; *above = 0; *below = 0;
    for (uint32_t n = 0; n < cases; n++) {
        uint32_t v2 = diff_upto(4u) == 0u, w, h;
        if (v2) { w = 1u + diff_upto(diff_upto(3u) ? 64u : 640u); h = 1u + diff_upto(diff_upto(3u) ? 96u : 2048u); }
        else { w = 1u + diff_upto(diff_upto(4u) ? 24u : 255u); h = 1u + diff_upto(diff_upto(4u) ? 32u : 255u); }
        uint32_t total = w * h, want = diff_upto(4u) == 0u ? total - diff_upto(total) : total + (diff_upto(4u) ? 0u : diff_upto(40u));
        uint32_t idx = 0, pos = 0, cap = sizeof diff_rec - 64u;
        uint8_t level = (uint8_t)diff_upto(16u);
        while (idx < want && pos + 4u <= cap) {
            uint32_t run, form = diff_upto(10u);
            if (form < 6u) run = 1u + diff_upto(15u);
            else if (form < 9u) run = 16u + diff_upto(240u);
            else run = 256u + diff_upto(3000u);
            if (run > want - idx && diff_upto(2u)) run = want - idx;
            level = diff_upto(3u) == 0u ? 0u : diff_upto(2u) ? (uint8_t)diff_upto(16u) : level;
            if (run < 16u) diff_rec[pos++] = (uint8_t)((run << 4) | level);
            else if (run < 256u) { diff_rec[pos++] = level; diff_rec[pos++] = (uint8_t)run; }
            else { diff_rec[pos++] = level; diff_rec[pos++] = 0; diff_rec[pos++] = (uint8_t)run; diff_rec[pos++] = (uint8_t)(run >> 8); }
            idx += run;
        }
        uint32_t len = pos, how = diff_upto(5u);
        if (how == 0u) len = diff_upto(pos + 1u);                                   /* cut shorter */
        else if (how == 1u) { uint32_t k = diff_upto(48u); for (uint32_t i = 0; i < k; i++) diff_rec[pos + i] = (uint8_t)diff_next(); len = pos + k; }
        damage_clip c;
        uint32_t ck = diff_upto(12u);
        if (ck == 0u) { c.l = 0; c.t = 0; c.r = 640; c.b = 480; }
        else {
            int32_t cl = (int32_t)diff_upto(640u), ct = (int32_t)diff_upto(480u);
            c.l = cl; c.t = ct; c.r = cl + 1 + (int32_t)diff_upto(640u - (uint32_t)cl); c.b = ct + 1 + (int32_t)diff_upto(480u - (uint32_t)ct);
            if (ck == 1u) c.b = c.t;
            if (ck == 2u) c.r = c.l;
        }
        int32_t x = (int32_t)diff_upto(640u + w + 40u) - (int32_t)w - 20, y;
        uint32_t yk = diff_upto(4u);
        if (yk == 0u) y = c.t - (int32_t)diff_upto(h + 2u);                       /* straddling the clip's top */
        else if (yk == 1u) y = c.b - (int32_t)diff_upto(h + 2u);                  /* straddling its bottom */
        else y = (int32_t)diff_upto(480u + h + 40u) - (int32_t)h - 20;
        uint8_t lut[16];
        for (uint32_t i = 0; i < 16u; i++) lut[i] = (uint8_t)diff_upto(16u);
        for (uint32_t i = 0; i < sizeof diff_fb_a; i++) diff_fb_a[i] = (uint8_t)diff_next();
        for (uint32_t i = 0; i < sizeof diff_fb_a; i++) diff_fb_b[i] = diff_fb_a[i];
        damage_glyph_draw_c3(diff_fb_a, &c, x, y, diff_rec, len, w, h, lut);
        damage_glyph_draw(diff_fb_b, &c, x, y, diff_rec, len, w, h, lut);
        int same = 1;
        for (uint32_t i = 0; i < sizeof diff_fb_a && same; i++) same = diff_fb_a[i] == diff_fb_b[i];
        if (!same) { if (bad == 0u) *first = n; bad++; }
        *big += v2;
        *above += y < c.t;
        *below += (int64_t)y + h > c.b;
    }
    return bad;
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
