#include "cfw_context.h"
#include "debug.h"

/*
 * Damage drawing contract v2 — Damage FIRMWARE.md §4 (Phase 2).
 *
 * Context: this repo is the Damage build of the G2 custom firmware for Adam's own
 * glasses (../DAMAGE.md). This file adds image-lane modes 17–24 next to upstream's
 * 3–15, all off until the phone arms flag bit 2 (DRAW2) for the session, and records
 * the reason of every image-lane refusal (v1 modes included) in the telemetry record.
 * Nothing here runs unless a message asks for it; a phone that is gone leaves stock
 * behaviour behind when its lease lapses. Display-rendering work.
 *
 *   17  image draw       [17|80][off4 u16][x s16 (or xL s16 · xR s16)][y s16][options u8]
 *                        a v2 image record at (x, y), clipped to the panel and the batch's clip;
 *                        negative x and y are allowed
 *   18  string draw      [18|80][font off4 u16][x s16 (or xL · xR)][y s16][options u8][len u8][bytes]
 *                        mode 14 over a 224-entry table (codes 32..255, entry code−32, entries
 *                        off4 u16); glyphs are v1 records; bytes 1..31 adjust x by b−11; 0 refused
 *   19  cache write v2   [19]{[off4 u16][len u16][data]}…   mode 12 with 4-byte-unit offsets over
 *                        the session's cache size (op 5); validated whole; bumps the generation
 *   20  clip             [20|80][rect (or rectL · rectR)]   inside a batch only: the v2 draws,
 *                        fills and LUTs after it in the same batch stay inside it
 *   21  fill             [21|80][rect (or pair)][level u8]  nibble-exact fill, no fid, no zlib
 *   22  LUT              [22|80][rect (or pair)][lut 8 B]   every pixel p becomes lut[p]; entry i is
 *                        nibble i of the 8 bytes (high nibble first, as the packed rows)
 *   23  save-under       [23|80][sub u8][slot u8][rect (or pair)] for sub 0 capture;
 *                        [23][1][slot] restore at the captured rect; [23][2][slot] free
 *   24  present hint     [24][y0 u16][y1 u16]  inside a batch only: the batch's present transfers
 *                        rows y0..y1 (inclusive) through the JBD4010's per-row partial entry
 *                        instead of the full refresh (damage_ext.c damage_refresh_hook)
 *   28  scaled draw      [28|80][off4 u16][x s16 (or xL · xR)][y s16][options u8][H u16]   (C2, Damage
 *                        FIRMWARE.md §6.6) mode 17's record drawn H rows tall (1..2048): output row r
 *                        takes source row (2r + 1)·h / (2H), columns as they are; gated, in a batch
 *                        and in a self-test step as mode 17
 *
 * The high bit of the mode byte means "lenses differ" exactly as modes 3 and 9: the left
 * lens takes the first rect or x, the right lens the second, one payload. A rect on the
 * wire is [l u16][t u16][w u16][h u16], unquantized, inside the panel. Cache offsets are
 * u16 in 4-byte units (off4). A v2 image record is [w u16][h u16][RLE of w·h pixels], w
 * 1..640, h 1..2048, the v1 token format, no row pad, bounded by the cache's size.
 *
 * Every op validates its whole message before a byte of the shadow, a slot or the cache
 * changes, and a refusal records its reason (damage_refuse). The order of the checks is
 * part of the contract, since the reason is: length (1) → not in a batch (10) → the lease
 * (3) → DRAW2 (9) → the op's own (bounds 2, record 5, code 6, scratch 7, value 12, no
 * memory 11). Damage's simulator (GlassFirmwareSim, Kotlin, written from the contract
 * text) makes the same decisions in the same order; the conformance vectors prove it.
 */

#define DMG_MODE_IMAGE2    17u
#define DMG_MODE_STRING2   18u
#define DMG_MODE_CACHE2    19u
#define DMG_MODE_CLIP      20u
#define DMG_MODE_FILL      21u
#define DMG_MODE_LUT       22u
#define DMG_MODE_SAVE      23u
#define DMG_MODE_HINT      24u
#define DMG_MODE_VSCALE    28u              /* C2 (FIRMWARE.md §6.6) */

#define DMG_SAVE_BUDGET    (48u * 1024u)   /* the save-under pool, budget A (FIRMWARE.md §4) */
#define DMG_CACHE_MIN      CFW_TEXTURE_CACHE_SIZE   /* modes 12/13/14 address the first 64 KiB of any cache */
#define DMG_IMAGE2_MAX_W   640u
#define DMG_IMAGE2_MAX_H   2048u
#define DMG_FONT2_CHARS    224u             /* codes 32..255 */
#define DMG_FONT2_BYTES    (DMG_FONT2_CHARS * 2u)

/* ---- the refusal record (fields 23-25) ------------------------------------------------ */

/* The record is written on the image lane and read by the settings task for telemetry: the
 * write count goes odd before the fields change and even after, and the reader takes the
 * fields only from an even count that did not move under it (damage_ext.c). */
void damage_refuse(const uint8_t *src, unsigned reason) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (ctx == 0) return;
    ctx->dmg_ref_gen++;
    ctx->dmg_ref_seen = 1;
    ctx->dmg_ref_mode = src ? src[0] : 0xffu;
    ctx->dmg_ref_reason = (uint8_t)reason;
    ctx->dmg_ref_seq = ctx->dmg_present_seq;
    ctx->dmg_ref_gen++;
}

void damage_clear_refusal(customCfwContext *ctx) {
    if (ctx == 0) return;
    ctx->dmg_ref_gen++;
    ctx->dmg_ref_seen = 0;
    ctx->dmg_ref_mode = 0;
    ctx->dmg_ref_reason = 0;
    ctx->dmg_ref_seq = 0;
    ctx->dmg_ref_gen++;
}

/* ---- the cache's size and the flag ------------------------------------------------------ */

/* With the cache up: its allocated size (every bound). Without: the size its first write will
 * allocate — op 5's, never below the 64 KiB the v1 modes' own bounds assume. */
uint32_t damage_cache_size(customCfwContext *ctx) {
    if (ctx == 0) return CFW_TEXTURE_CACHE_SIZE;
    if (ctx->texture_cache && ctx->dmg_cache_bytes) return ctx->dmg_cache_bytes;
    uint32_t req = ctx->dmg_cache_req;
    return req >= DMG_CACHE_MIN ? req : CFW_TEXTURE_CACHE_SIZE;
}

int damage_draw2_armed(customCfwContext *ctx) {
    return ctx != 0 && (ctx->dmg_flags & DMG_FLAG_DRAW2) != 0;
}

/* ---- records in the cache --------------------------------------------------------------- */

/* A v2 image record at byte offset `off`: [w u16][h u16][RLE of w*h pixels], bounded by the
 * session's cache size. Validated whole (every token) before anything draws. */
typedef struct {
    const uint8_t *rle;
    uint32_t rle_len;
    uint32_t width;
    uint32_t height;
} damage_image2;

static int damage_image2_at(customCfwContext *ctx, uint32_t off, damage_image2 *out) {
    if (ctx == 0 || ctx->texture_cache == 0) return 0;
    uint32_t size = damage_cache_size(ctx);
    if (off > size || size - off < 4u) return 0;
    const uint8_t *rec = ctx->texture_cache + off;
    uint32_t width = rd16(rec);
    uint32_t height = rd16(rec + 2);
    if (width == 0 || height == 0 || width > DMG_IMAGE2_MAX_W || height > DMG_IMAGE2_MAX_H) return 0;
    const uint8_t *p = rec + 4;
    uint32_t available = size - off - 4u;
    uint32_t pos = 0;
    uint32_t left = width * height;
    while (left) {
        uint32_t used, count;
        uint8_t color;
        if (!cfw_texture_rle_token(p + pos, available - pos, &used, &count, &color) || count > left)
            return 0;
        pos += used;
        left -= count;
    }
    out->rle = p;
    out->rle_len = pos;
    out->width = width;
    out->height = height;
    return 1;
}

/* A v1 record ([w u8][h u8][RLE]) at byte offset `off`, bounded by the session's cache size
 * rather than the v1 64 KiB window: the v2 string draw's glyphs. */
static int damage_image1_at(customCfwContext *ctx, uint32_t off, cfw_cached_image *out) {
    if (ctx == 0 || ctx->texture_cache == 0) return 0;
    uint32_t size = damage_cache_size(ctx);
    if (off > size || size - off < 2u) return 0;
    const uint8_t *image = ctx->texture_cache + off;
    uint32_t width = image[0];
    uint32_t height = image[1];
    if (width == 0 || height == 0) return 0;
    const uint8_t *p = image + 2;
    uint32_t available = size - off - 2u;
    uint32_t pos = 0;
    uint32_t left = width * height;
    while (left) {
        uint32_t used, count;
        uint8_t color;
        if (!cfw_texture_rle_token(p + pos, available - pos, &used, &count, &color) || count > left)
            return 0;
        pos += used;
        left -= count;
    }
    out->rle = p;
    out->rle_len = pos;
    out->width = width;
    out->height = height;
    return 1;
}

/* ---- the clip and the rendering --------------------------------------------------------- */

/* C3 (Damage FIRMWARE.md §7.12): every renderer clips its output rect to its area before it walks it. A host-only door
 * counts the output pixels each renderer visits (`visits`), so a host pin can show that a draw larger than its area
 * visits none outside it. Nothing on the glasses: the glasses build is byte-identical without it. */
#ifdef CFW_HOST
volatile uint32_t host_visits;
#define DMG_HOST_VISIT(n) (host_visits += (uint32_t)(n))
#else
#define DMG_HOST_VISIT(n) ((void)0)
#endif

/* The area a v2 draw may touch: the panel, cut down by the batch's clip when one is set.
 * Right and bottom are exclusive. */
typedef struct { int32_t l, t, r, b; } damage_clip;

static damage_clip damage_clip_of(const cfw_rectlist *rl, uint32_t panel_w, uint32_t panel_h) {
    damage_clip c;
    c.l = 0; c.t = 0; c.r = (int32_t)panel_w; c.b = (int32_t)panel_h;
    if (rl && rl->clip_on) {
        if ((int32_t)rl->clip_l > c.l) c.l = rl->clip_l;
        if ((int32_t)rl->clip_t > c.t) c.t = rl->clip_t;
        if ((int32_t)rl->clip_r < c.r) c.r = rl->clip_r;
        if ((int32_t)rl->clip_b < c.b) c.b = rl->clip_b;
    }
    return c;
}

static void damage_put_nibble(uint8_t *shadow, uint32_t stride, int32_t x, int32_t y, uint8_t v) {
    uint8_t *b = shadow + (uint32_t)y * stride + ((uint32_t)x >> 1);
    if (x & 1) *b = (uint8_t)((*b & 0xf0u) | v);
    else       *b = (uint8_t)((*b & 0x0fu) | (uint8_t)(v << 4));
}

static uint8_t damage_get_nibble(const uint8_t *shadow, uint32_t stride, int32_t x, int32_t y) {
    uint8_t b = shadow[(uint32_t)y * stride + ((uint32_t)x >> 1)];
    return (x & 1) ? (uint8_t)(b & 0x0fu) : (uint8_t)(b >> 4);
}

/* Render a validated run stream of `width` x `height` pixels at (x0, y0), clipped to `c`.
 * Transparency tests the source level before the LUT, as the v1 renderer does. Runs that
 * fall outside the clip are skipped a row at a time; C3 (§7.12): each run is cut to the clip's columns before its
 * pixels are written, so no output pixel outside the clip is visited. */
static void damage_render_runs(uint8_t *shadow, uint32_t stride, const damage_clip *c,
                               int32_t x0, int32_t y0, const uint8_t *rle, uint32_t rle_len,
                               uint32_t width, uint32_t height, const uint8_t *lut, int transparent) {
    (void)height;
    uint32_t pos = 0;
    int32_t x = 0, y = 0;                    /* the cursor inside the image */
    while (pos < rle_len) {
        uint32_t used, count;
        uint8_t color;
        if (!cfw_texture_rle_token(rle + pos, rle_len - pos, &used, &count, &color)) return;   /* validated: never */
        pos += used;
        int skip = transparent && color == 0;
        uint8_t mapped = lut[color];
        while (count) {
            int32_t py = y0 + y;
            uint32_t room = width - (uint32_t)x;         /* pixels left in this image row */
            uint32_t take = count < room ? count : room;
            if (!skip && py >= c->t && py < c->b) {
                int32_t px = x0 + x, lo = px > c->l ? px : c->l, hi = px + (int32_t)take < c->r ? px + (int32_t)take : c->r;
                if (lo < hi) DMG_HOST_VISIT(hi - lo);
                for (int32_t q = lo; q < hi; q++) damage_put_nibble(shadow, stride, q, py, mapped);
            }
            count -= take;
            x += (int32_t)take;
            if ((uint32_t)x >= width) { x = 0; y++; }
        }
    }
}

/* C2 (FIRMWARE.md §6.6): output row r of a source h rows tall drawn H rows tall takes source row
 * ⌊(2r + 1)·h / (2H)⌋ — in u32, which holds it for r < 2048 and h < 65,536. Mode 28 and DRAW's h0/h1 share it. */
static uint32_t damage_scale_row(uint32_t r, uint32_t h, uint32_t H) {
    return ((2u * r + 1u) * h) / (2u * H);
}

/* A validated run stream of `width` x `height` pixels drawn H rows tall at (x0, y0), clipped to `c`, columns as
 * stored, transparency on the source level before the LUT as damage_render_runs. The stream is read front to back
 * once: a source row no output row takes is passed over, and one that several take is read again from its start
 * for each. No row buffer, so the copy hook's stack (the engine's scaled DRAW) does not grow by a row. C3 (§7.12): the
 * output rows are cut to the clip's rows and each run to its columns before they are walked — no output pixel outside
 * the clip is visited, whatever H. */
static void damage_render_scaled(uint8_t *shadow, uint32_t stride, const damage_clip *c,
                                 int32_t x0, int32_t y0, const uint8_t *rle, uint32_t rle_len,
                                 uint32_t width, uint32_t height, uint32_t H, const uint8_t *lut, int transparent) {
    uint32_t pos = 0, left = 0, sy = 0;      /* source row sy starts with `left` pixels of the token before pos */
    uint8_t color = 0;
    uint32_t r0 = y0 < c->t ? (uint32_t)(c->t - y0) : 0u, r1 = H;      /* the output rows inside the clip */
    if (y0 + (int32_t)H > c->b) r1 = c->b > y0 ? (uint32_t)(c->b - y0) : 0u;
    for (uint32_t r = r0; r < r1; r++) {
        int32_t py = y0 + (int32_t)r;
        uint32_t want = damage_scale_row(r, height, H);
        uint32_t skip = (want - sy) * width;   /* the rows before it (the map never goes back) */
        while (skip) {
            if (left == 0) {
                uint32_t used;
                if (!cfw_texture_rle_token(rle + pos, rle_len - pos, &used, &left, &color)) return;   /* validated: never */
                pos += used;
                continue;
            }
            uint32_t take = left < skip ? left : skip;
            left -= take;
            skip -= take;
        }
        sy = want;
        uint32_t p = pos, l = left, x = 0;
        uint8_t col = color;
        while (x < width) {
            if (l == 0) {
                uint32_t used;
                if (!cfw_texture_rle_token(rle + p, rle_len - p, &used, &l, &col)) return;   /* validated: never */
                p += used;
                continue;
            }
            uint32_t take = l < width - x ? l : width - x;
            if (!(transparent && col == 0)) {
                uint8_t mapped = lut[col];
                int32_t px = x0 + (int32_t)x, lo = px > c->l ? px : c->l, hi = px + (int32_t)take < c->r ? px + (int32_t)take : c->r;
                if (lo < hi) DMG_HOST_VISIT(hi - lo);
                for (int32_t q = lo; q < hi; q++) damage_put_nibble(shadow, stride, q, py, mapped);
            }
            x += take;
            l -= take;
        }
    }
}

/* ==== C3 F2 (FIRMWARE.md §7.12): the fast DRAW path's renderers ======================================================
 * The same pixels as damage_render_runs / damage_render_scaled (the host differential test, host_fast_diff, compares them
 * on random records, clips, offsets, scales, levels, transparency and inversion), reached differently:
 *   - no walk of the record at a step: the stream is read from the segment's kept start (a byte offset, the pixels of
 *     that token passed, the source row it begins — kept by the walk that opened the instance) and only inside the kept
 *     length; a stream that runs out ends the draw, never a read past it or a write outside the clip;
 *   - an early stop after the last source row the output inside the clip takes;
 *   - an unscaled draw writes each run of one level as whole bytes, a nibble at each odd end, through the LUT, its
 *     transparency tested once per run; a scaled draw decodes each source row it shows once into a 320-B row buffer (the
 *     columns inside the clip only) and writes every output row that takes it from there, two pixels a byte through the
 *     byte table, transparency by a mask from the source byte. */
#ifdef CFW_HOST
volatile uint32_t host_walked;           /* bytes of RLE tokens the fast renderers read (a counting door) */
volatile uint32_t host_fast_force;       /* the twice-run's door: 1 every opening walk chooses the fast path, 2 C2's */
volatile uint32_t host_keep_cut;         /* a kept length cut to this many bytes at the keep (0: none) */
volatile uint32_t host_fast_fallbacks;   /* draws that found the kept start below their first row (the keep's defect) */
#define DMG_HOST_WALKED(n) (host_walked += (uint32_t)(n))
#define DMG_FAST_CHOICE(effects) (host_fast_force == 1u ? 1u : host_fast_force == 2u ? 0u : (effects))
#else
#define DMG_HOST_WALKED(n) ((void)0)
#define DMG_FAST_CHOICE(effects) (effects)
#endif

/* Pixels [x0, x1) of one packed row set to level v: whole bytes, a nibble at each odd edge. */
static void damage_run_fill(uint8_t *row, int32_t x0, int32_t x1, uint8_t v) {
    if (x0 >= x1) return;
    if (x0 & 1) { uint32_t i = (uint32_t)x0 >> 1; row[i] = (uint8_t)((row[i] & 0xF0u) | v); x0++; }
    uint8_t pair = (uint8_t)(v * 0x11u);
    for (; x0 + 1 < x1; x0 += 2) row[(uint32_t)x0 >> 1] = pair;
    if (x0 < x1) { uint32_t i = (uint32_t)x0 >> 1; row[i] = (uint8_t)((row[i] & 0x0Fu) | (uint8_t)(v << 4)); }
}

/* One packed source row drawn into one packed output row over output columns [X0, X1): the source column of output column
 * X is X + off. Two pixels a byte through the byte table `bt` (0: as stored), transparency by a mask from the source byte
 * (a source pixel of 0 not drawn), an odd offset by combining two source bytes, a nibble at each odd edge through the
 * table's low half (bt[v] & 15 is the LUT's v). The source `new` (damage_motion.c) and the scaled fast draw's row buffer. */
static void damage_blit_pixel(uint8_t *d, const uint8_t *s, int32_t X, int32_t sx, const uint8_t *bt, int transparent) {
    uint8_t v = (sx & 1) ? (uint8_t)(s[(uint32_t)sx >> 1] & 0x0Fu) : (uint8_t)(s[(uint32_t)sx >> 1] >> 4);
    if (transparent && v == 0u) return;
    uint8_t m = bt ? (uint8_t)(bt[v] & 0x0Fu) : v;
    uint32_t i = (uint32_t)X >> 1;
    d[i] = (X & 1) ? (uint8_t)((d[i] & 0xF0u) | m) : (uint8_t)((d[i] & 0x0Fu) | (uint8_t)(m << 4));
}
static void damage_row_blit(uint8_t *d, const uint8_t *s, int32_t X0, int32_t X1, int32_t off, const uint8_t *bt, int transparent) {
    int32_t X = X0;
    if (X0 < X1) DMG_HOST_VISIT(X1 - X0);
    if (X < X1 && (X & 1)) { damage_blit_pixel(d, s, X, X + off, bt, transparent); X++; }
    for (; X + 1 < X1; X += 2) {
        uint32_t sx = (uint32_t)(X + off);
        uint8_t sb = (sx & 1u) ? (uint8_t)((s[sx >> 1] << 4) | (s[(sx + 1u) >> 1] >> 4)) : s[sx >> 1];
        uint8_t v = bt ? bt[sb] : sb;
        if (transparent) {
            uint8_t m = (uint8_t)(((sb & 0xF0u) ? 0xF0u : 0u) | ((sb & 0x0Fu) ? 0x0Fu : 0u));
            v = (uint8_t)((v & m) | (d[(uint32_t)X >> 1] & (uint8_t)~m));
        }
        d[(uint32_t)X >> 1] = v;
    }
    if (X < X1) damage_blit_pixel(d, s, X, X + off, bt, transparent);
}

/* A cursor in a kept stream: the token before `pos` with `left` of its pixels not yet passed. Every read is inside [0, len). */
typedef struct {
    const uint8_t *rle;
    uint32_t len, pos, left;
    uint8_t  color;
} damage_rle_cur;

static int damage_cur_next(damage_rle_cur *k) {
    uint32_t used, count;
    uint8_t color;
    if (k->pos >= k->len || !cfw_texture_rle_token(k->rle + k->pos, k->len - k->pos, &used, &count, &color)) return 0;
    DMG_HOST_WALKED(used);
    k->pos += used; k->left = count; k->color = color;
    return 1;
}

static int damage_cur_skip(damage_rle_cur *k, uint32_t n) {           /* 0: the stream ran out */
    while (n) {
        if (k->left == 0 && !damage_cur_next(k)) return 0;
        uint32_t t = k->left < n ? k->left : n;
        k->left -= t; n -= t;
    }
    return 1;
}

/* The next source row (w pixels): each run's part inside columns [ca, cb) written at column + dx of `dst` as whole bytes
 * at its level (`lut`: through it; 0: the source level), a run of 0 skipped when transparent. 0: the stream ran out. */
static int damage_cur_row(damage_rle_cur *k, uint32_t w, int32_t ca, int32_t cb, uint8_t *dst, int32_t dx,
                          const uint8_t *lut, int transparent) {
    uint32_t x = 0;
    while (x < w) {
        if (k->left == 0 && !damage_cur_next(k)) return 0;
        uint32_t t = k->left < w - x ? k->left : w - x;
        int32_t lo = (int32_t)x > ca ? (int32_t)x : ca, hi = (int32_t)(x + t) < cb ? (int32_t)(x + t) : cb;
        if (lo < hi && !(transparent && k->color == 0u)) {
            if (lut) DMG_HOST_VISIT(hi - lo);
            damage_run_fill(dst, lo + dx, hi + dx, lut ? lut[k->color] : k->color);
        }
        k->left -= t; x += t;
    }
    return 1;
}

/* A record's stream (its bytes [0, len) at `rle`) validated whole as damage_image2_at does — every token, no count past
 * the pixels left, exactly w × h pixels — and, on the way, the position where source row R begins kept in `k` (R = h:
 * the stream's end, nothing kept to show; `k` 0: nothing kept) and (C3 F5, §7.12's L) the bytes of the tokens that hold a
 * pixel of source rows [s0, s1) in `*span`. The walk that keeps it is the instance's one walk (or a RETARGET's). */
static int damage_rle_keep(const uint8_t *p, uint32_t available, uint32_t w, uint32_t h, uint32_t R, damage_seg_start *k,
                           uint32_t *rle_len, uint32_t s0, uint32_t s1, uint32_t *span) {
    uint32_t pos = 0, idx = 0, total = w * h, mark = R * w, marked = 0, m0 = s0 * w, m1 = s1 * w, sp = 0;
    while (idx < total) {
        uint32_t used, count;
        uint8_t color;
        if (!cfw_texture_rle_token(p + pos, available - pos, &used, &count, &color) || count > total - idx) return 0;
        if (k && !marked && mark < idx + count) { k->pos = pos; k->passed = (uint16_t)(mark - idx); marked = 1; }
        if (idx < m1 && idx + count > m0) sp += used;
        pos += used;
        idx += count;
    }
    *rle_len = pos;
    *span = sp;
    if (!k) return 1;
    if (!marked) { k->pos = pos; k->passed = 0; }
    k->row = (uint16_t)R;
    k->len = pos;
#ifdef CFW_HOST
    if (host_keep_cut && k->len > host_keep_cut) k->len = host_keep_cut;
#endif
    return 1;
}

/* The fast draw of a record's kept stream (w columns at `rle`; its rows wrow .. wrow + h - 1 the source — C3 F5's window,
 * §7.5; wrow 0 and h the record's height without one) at (x0, y0) inside `c`, H rows tall (0: unscaled) and W columns wide
 * (0: unscaled; output column c takes source column ⌊(2c + 1)·w / (2W)⌋, the row map's form), its level ramp `lut` (and
 * its byte table `bt` when either axis scales), transparency on the source level. `rowbuf` is the 320-B row buffer (the
 * context's scratch). The keep's row is at or above every source row any step of its segment shows (the keep's
 * construction); were it below this step's first, the stream is read from its beginning — the same pixels. */
static void damage_fast_draw(uint8_t *buf, uint32_t stride, const damage_clip *c, int32_t x0, int32_t y0, const uint8_t *rle,
                             const damage_seg_start *keep, uint32_t w, uint32_t h, uint32_t wrow, uint32_t H, uint32_t W,
                             const uint8_t *lut, const uint8_t *bt, uint8_t *rowbuf, int transparent) {
    int32_t outW = (int32_t)(W ? W : w), outH = (int32_t)(H ? H : h);
    int32_t X0 = x0 > c->l ? x0 : c->l, X1 = x0 + outW < c->r ? x0 + outW : c->r;     /* the output columns inside */
    int32_t r0 = c->t - y0 > 0 ? c->t - y0 : 0, r1 = c->b - y0 < outH ? c->b - y0 : outH;
    if (X0 >= X1 || r0 >= r1) return;
    int32_t ca = X0 - x0, cb = X1 - x0;                       /* the source columns they take */
    if (W) { ca = (int32_t)damage_scale_row((uint32_t)ca, w, W); cb = (int32_t)damage_scale_row((uint32_t)(cb - 1), w, W) + 1; }
    uint32_t sa = H ? damage_scale_row((uint32_t)r0, h, H) : (uint32_t)r0;
    uint32_t sb = H ? damage_scale_row((uint32_t)(r1 - 1), h, H) : (uint32_t)(r1 - 1);
    damage_rle_cur k = {rle, keep->len, keep->pos, 0, 0};
    uint32_t row = keep->row;
    if (row > wrow + sa) {                                    /* not reached by the keep's construction: from the start */
#ifdef CFW_HOST
        host_fast_fallbacks++;
#endif
        k.pos = 0; row = 0;
    }
    else {
        if (!damage_cur_next(&k)) return;
        if (keep->passed > k.left) return;
        k.left -= keep->passed;
    }
    if (!damage_cur_skip(&k, (wrow + sa - row) * w)) return;
    if (H == 0u && W == 0u) {                                 /* runs, as whole bytes */
        for (uint32_t s = sa; s <= sb; s++)
            if (!damage_cur_row(&k, w, ca, cb, buf + (uint32_t)(y0 + (int32_t)s) * stride, x0, lut, transparent)) return;
        return;
    }
    uint32_t r = (uint32_t)r0;
    for (uint32_t s = sa; s <= sb; s++) {                     /* each source row shown decoded once */
        if ((H ? damage_scale_row(r, h, H) : r) != s) { if (!damage_cur_skip(&k, w)) return; continue; }
        if (!damage_cur_row(&k, w, ca, cb, rowbuf, 0, 0, 0)) return;
        for (; r < (uint32_t)r1 && (H ? damage_scale_row(r, h, H) : r) == s; r++) {
            uint8_t *d = buf + (uint32_t)(y0 + (int32_t)r) * stride;
            if (W == 0u) { damage_row_blit(d, rowbuf, X0, X1, -x0, bt, transparent); continue; }
            DMG_HOST_VISIT(X1 - X0);                          /* a width that scales: a pixel at a time, the column map */
            for (int32_t X = X0; X < X1; X++)
                damage_blit_pixel(d, rowbuf, X, (int32_t)damage_scale_row((uint32_t)(X - x0), w, W), bt, transparent);
        }
    }
}

/* The rect list entry a v2 draw contributes: its box cut to the clip (empty = nothing). */
static void damage_add_rect(cfw_rectlist *rl, const damage_clip *c, int32_t x, int32_t y,
                            uint32_t w, uint32_t h) {
    int32_t l = x < c->l ? c->l : x;
    int32_t t = y < c->t ? c->t : y;
    int32_t r = x + (int32_t)w; if (r > c->r) r = c->r;
    int32_t b = y + (int32_t)h; if (b > c->b) b = c->b;
    if (l < r && t < b) rl_add(rl, (uint32_t)l, (uint32_t)t, (uint32_t)(r - l), (uint32_t)(b - t));
}

/* Read a wire rect; 1 when it is inside the panel and not empty. */
static int damage_read_rect(const uint8_t *p, uint32_t panel_w, uint32_t panel_h,
                            uint32_t *l, uint32_t *t, uint32_t *w, uint32_t *h) {
    *l = rd16(p); *t = rd16(p + 2); *w = rd16(p + 4); *h = rd16(p + 6);
    if (*w == 0 || *h == 0 || *l + *w > panel_w || *t + *h > panel_h) return 0;
    return 1;
}

/* The rect this lens takes at `p`: a plain rect, or under the high bit a per-lens pair checked
 * WHOLE on both lenses first — both rects inside the panel and not empty, one size — so the two
 * lenses cannot decide the same message differently (the left lens cannot report). 1 when good. */
static int damage_read_lens_rect(const uint8_t *p, int lenses_differ, uint32_t panel_w, uint32_t panel_h,
                                 uint32_t *l, uint32_t *t, uint32_t *w, uint32_t *h) {
    if (!lenses_differ) return damage_read_rect(p, panel_w, panel_h, l, t, w, h);
    uint32_t l0, t0, w0, h0, l1, t1, w1, h1;
    if (!damage_read_rect(p, panel_w, panel_h, &l0, &t0, &w0, &h0)) return 0;
    if (!damage_read_rect(p + 8, panel_w, panel_h, &l1, &t1, &w1, &h1)) return 0;
    if (w0 != w1 || h0 != h1) return 0;
    if (FW_SIDE() == 2) { *l = l0; *t = t0; } else { *l = l1; *t = t1; }
    *w = w0; *h = h0;
    return 1;
}

/* ---- save-under slots -------------------------------------------------------------------- */

static void damage_slot_free(damage_slot *s, uint32_t *bytes) {
    /* Claim the pointer, then free it: the release points run on three tasks (the settings task,
     * the input thread, the image worker through mode 11), and a plain load-check-store let two
     * of them take the same buffer and free it twice (2026-09-15, the third review). The exchange
     * is one LDREX/STREX pair on this part; whoever wins does the free, the loser sees 0. */
    uint8_t *buf = __atomic_exchange_n(&s->buf, (uint8_t *)0, __ATOMIC_SEQ_CST);
    if (buf == 0) return;
    if (*bytes >= s->bytes) *bytes -= s->bytes; else *bytes = 0;
    s->bytes = 0;
    cfw_heap13_free(buf);
}

void damage_slots_free(damage_slot *slots, uint32_t *bytes) {
    for (uint32_t i = 0; i < DMG_SLOTS; i++) damage_slot_free(&slots[i], bytes);
    *bytes = 0;
}

/* The live slots are freed at lease release points, which run on the settings task and the
 * input thread, while mode 23 uses them on the image worker. The worker marks them busy
 * around every access (2026-09-15, second review: without the mark both tasks could free the
 * same buffer, and a restore could read one that had been freed under it); a release that
 * lands during the mark is deferred to the epilogue below, as a self-test step defers the
 * scratch's. The fields are volatile so the mark-then-access and the check-then-free keep
 * their program order. */
static void damage_slots_enter(customCfwContext *ctx) {
    __atomic_store_n(&ctx->dmg_slots_active, (uint8_t)DMG_BUSY_ACTIVE, __ATOMIC_SEQ_CST);
}

static void damage_slots_leave(customCfwContext *ctx) {
    /* One exchange takes the mark down and reads what it held (cfw_context.h, DMG_BUSY_*): a
     * release point that arrived during the op left PENDING and is honoured here; one that
     * arrives after this instant finds the mark down and frees on its own task. The free claims
     * each slot's pointer with its own exchange, so neither can hand a block back twice
     * (2026-09-15, the third review, and 2026-09-16 for the window between the two flags). */
    uint8_t seen = __atomic_exchange_n(&ctx->dmg_slots_active, (uint8_t)DMG_BUSY_IDLE, __ATOMIC_SEQ_CST);
    if (seen == DMG_BUSY_PENDING) damage_slots_free(ctx->dmg_slots, &ctx->dmg_slot_bytes);
}


/* ---- the ops ------------------------------------------------------------------------------ */

/* Mode 17. Payload after the mode byte: 7 (one x) or 9 (two x). With `scaled`, mode 28 (C2, FIRMWARE.md §6.6): the
 * same with H u16 after the options, the record drawn H rows tall; its order no shadow (4, the door's) -> length (1)
 * -> the lease (3) -> DRAW2 (9) -> H (12) -> the record (5). */
static int damage_op_image(customCfwContext *ctx, uint8_t *shadow, uint32_t stride,
                           uint32_t panel_w, uint32_t panel_h, const uint8_t *src, uint32_t srclen,
                           cfw_rectlist *rl, int lenses_differ, int scaled) {
    uint32_t need = (lenses_differ ? 10u : 8u) + (scaled ? 2u : 0u);
    if (srclen != need) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
    if (!cfw_fb_lease_active()) { damage_refuse(src, DMG_REF_NO_LEASE); return -1; }
    if (!damage_draw2_armed(ctx)) { damage_refuse(src, DMG_REF_DRAW2); return -1; }
    uint32_t off = rd16(src + 1) * 4u;
    const uint8_t *p = src + 3;
    int32_t x;
    if (lenses_differ) {
        x = (int32_t)(int16_t)rd16(FW_SIDE() == 2 ? p : p + 2);
        p += 4;
    } else {
        x = (int32_t)(int16_t)rd16(p);
        p += 2;
    }
    int32_t y = (int32_t)(int16_t)rd16(p);
    uint8_t options = p[2];
    uint32_t H = scaled ? rd16(p + 3) : 0u;
    if (scaled && (H < 1u || H > DMG_IMAGE2_MAX_H)) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    damage_image2 img;
    if (!damage_image2_at(ctx, off, &img)) { damage_refuse(src, DMG_REF_RECORD); return -1; }
    uint8_t lut[16];
    cfw_texture_make_lut(options, lut);
    damage_clip c = damage_clip_of(rl, panel_w, panel_h);
    int transparent = (options & CFW_TEXTURE_OPT_TRANSPARENT) != 0;
    if (scaled) damage_render_scaled(shadow, stride, &c, x, y, img.rle, img.rle_len, img.width, img.height, H, lut, transparent);
    else damage_render_runs(shadow, stride, &c, x, y, img.rle, img.rle_len, img.width, img.height, lut, transparent);
    damage_add_rect(rl, &c, x, y, img.width, scaled ? H : img.height);
    return 0;
}

/* Mode 18. Payload after the mode byte: 8 + len (one x) or 10 + len (two x). */
static int damage_op_string(customCfwContext *ctx, uint8_t *shadow, uint32_t stride,
                            uint32_t panel_w, uint32_t panel_h, const uint8_t *src, uint32_t srclen,
                            cfw_rectlist *rl, int lenses_differ) {
    uint32_t head = lenses_differ ? 11u : 9u;              /* mode byte + header */
    if (srclen < head) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
    uint32_t string_len = src[head - 1];
    if (srclen != head + string_len) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
    if (!cfw_fb_lease_active()) { damage_refuse(src, DMG_REF_NO_LEASE); return -1; }
    if (!damage_draw2_armed(ctx)) { damage_refuse(src, DMG_REF_DRAW2); return -1; }
    uint32_t font = rd16(src + 1) * 4u;
    const uint8_t *p = src + 3;
    int32_t x;
    if (lenses_differ) {
        x = (int32_t)(int16_t)rd16(FW_SIDE() == 2 ? p : p + 2);
        p += 4;
    } else {
        x = (int32_t)(int16_t)rd16(p);
        p += 2;
    }
    int32_t y = (int32_t)(int16_t)rd16(p);
    uint8_t options = p[2];
    const uint8_t *string = src + head;
    uint32_t size = damage_cache_size(ctx);
    if (ctx->texture_cache == 0 || font > size || size - font < DMG_FONT2_BYTES) {
        damage_refuse(src, DMG_REF_RECORD); return -1;
    }
    const uint8_t *table = ctx->texture_cache + font;
    /* validate every byte, table entry and glyph record before a pixel */
    for (uint32_t i = 0; i < string_len; i++) {
        uint32_t ch = string[i];
        if (ch >= 1u && ch <= 31u) continue;
        if (ch < 32u) { damage_refuse(src, DMG_REF_CODE); return -1; }
        cfw_cached_image g;
        if (!damage_image1_at(ctx, rd16(table + (ch - 32u) * 2u) * 4u, &g)) {
            damage_refuse(src, DMG_REF_RECORD); return -1;
        }
    }
    uint8_t lut[16];
    cfw_texture_make_lut(options, lut);
    int transparent = (options & CFW_TEXTURE_OPT_TRANSPARENT) != 0;
    damage_clip c = damage_clip_of(rl, panel_w, panel_h);
    for (uint32_t i = 0; i < string_len; i++) {
        uint32_t ch = string[i];
        /* the first pass's classification, re-made on the byte this pass reads: a 0 byte is
         * refused there and must not draw as an adjust here (2026-09-16 review) */
        if (ch >= 1u && ch <= 31u) { x += (int32_t)ch - 11; continue; }
        if (ch < 32u) { damage_refuse(src, DMG_REF_CODE); return -1; }
        cfw_cached_image g;
        /* the table pointer is re-derived from the published one, not carried from before the
         * first pass: a release point on another task can free the cache between the two passes,
         * and the 2-byte entry read must not go through the stale pointer (2026-09-15, the third
         * review). The refusal is recorded like any other. */
        if (ctx->texture_cache == 0) { damage_refuse(src, DMG_REF_RECORD); return -1; }
        const uint8_t *tbl = ctx->texture_cache + font;
        if (!damage_image1_at(ctx, rd16(tbl + (ch - 32u) * 2u) * 4u, &g)) {
            damage_refuse(src, DMG_REF_RECORD); return -1;
        }
        damage_render_runs(shadow, stride, &c, x, y, g.rle, g.rle_len, g.width, g.height, lut, transparent);
        damage_add_rect(rl, &c, x, y, g.width, g.height);
        x += (int32_t)g.width;
    }
    return 0;
}

/* Mode 19's checks and semantics on an entry list {[off4 u16][len u16][data]}… over the session's
 * cache size — mode 19's own list (zwrite = 0) and mode 25's inflated one (zwrite = 1: mode 25 checked
 * the lease, DRAW2 and ZWRITE before its inflate, Damage FIRMWARE.md §5.9, and checks all three again
 * here). One function, not a copy (§5.11 row "mode 25's inflate"). The lease is checked here for both
 * (C1-R2 A-N1), then DRAW2 for both and ZWRITE for mode 25 (C1-R5 A-N8), in §5.9's order: a release point
 * clears both flags, and one followed by a fresh acquire during mode 25's inflate passes the lease
 * check with a session that armed nothing, which the flags then refuse (9, then 15). A release point can land
 * during mode 25's inflate, a lapse noticed on another task or an FB_RELEASE, and take the cache; the
 * write below would then allocate a new cache with no lease, kept until the next fresh acquire. With
 * the check here mode 25 has the window modes 12 and 19 have, not the inflate's: between this check
 * and the pointer's publication sit, on a session's first (allocating) write, heap 13's malloc,
 * which takes the heap's mutex with no time limit, and the zeroing of the whole cache — about the
 * inflate's length for a 256 KiB cache (modeled, C1-R5 A-N3) — and the entries' check pass on every
 * write. A release point there leaves a cache with no lease until the next fresh acquire, mode 11 or
 * a restart; a release and a fresh acquire both inside the window publish the cache into the new session
 * (the old session's size and write; its op 5 answers ALLOCATED) until its next release point (C1-R6
 * A6-4); under CACHE_KEEP the next acquire carries it, holding exactly the write the phone sent.
 * One after the publication takes the new pointer, and the loop's `cache == 0` test refuses the
 * write (5). `msg` is the message whose mode byte a refusal records. Like mode 12 the
 * whole list is checked first and an all-empty list is a no-op; the cache is allocated at the
 * session's size on the first write that carries data. C1 (§5.6, §5.11 row 3): the writes run under
 * the engine's busy word — allocated before the claim (heap 13's lock is never taken while the word
 * is held), each entry closes the open instances whose read ranges it meets before it lands, one
 * bump per message, and every exit after the claim lets the word down. */
static int damage_cache_write_list(customCfwContext *ctx, const uint8_t *msg, const uint8_t *list, uint32_t listlen,
                                   int zwrite) {
    /* the contract's order: every entry's shape (1), the lease (3), DRAW2 (9), for mode 25 ZWRITE (15),
     * every entry inside the session's cache (5); a list with no data is then accepted and writes nothing */
    uint32_t pos = 0;
    while (pos < listlen) {
        if (listlen - pos < 4u) { damage_refuse(msg, DMG_REF_LENGTH); return -1; }
        uint32_t len = rd16(list + pos + 2u);
        pos += 4u;
        if (len > listlen - pos) { damage_refuse(msg, DMG_REF_LENGTH); return -1; }
        pos += len;
    }
    if (!cfw_fb_lease_active()) { damage_refuse(msg, DMG_REF_NO_LEASE); return -1; }   /* mode 25: again, after its inflate */
    uint32_t flags = ctx->dmg_flags;             /* after the lease check; mode 25: again, after its inflate (A-N8) */
    if (!(flags & DMG_FLAG_DRAW2)) { damage_refuse(msg, DMG_REF_DRAW2); return -1; }
    if (zwrite && !(flags & DMG_FLAG_ZWRITE)) { damage_refuse(msg, DMG_REF_FLAG); return -1; }
    uint32_t size = damage_cache_size(ctx);      /* read after the lease check: a lapse it settled took the size */
    int has_data = 0;
    pos = 0;
    while (pos < listlen) {
        uint32_t off = rd16(list + pos) * 4u;
        uint32_t len = rd16(list + pos + 2u);
        pos += 4u;
        if (off > size || len > size - off) { damage_refuse(msg, DMG_REF_RECORD); return -1; }
        if (len) has_data = 1;
        pos += len;
    }
    if (!has_data) return 0;
    if (ctx->texture_cache == 0) {
        uint8_t *cache = (uint8_t *)cfw_heap13_malloc(size);
        if (cache == 0) { damage_refuse(msg, DMG_REF_NO_MEMORY); return -1; }
        bzero(cache, size);
        ctx->dmg_cache_bytes = size;             /* the allocated size (field 18), before the pointer is published */
        ctx->texture_cache = cache;
    }
    /* the ui_task's claim cannot fail on the glasses (the copy hook, the only other holder, runs at a
     * higher priority and never blocks while it holds the word); refused whole if it ever does */
    if (!damage_engine_claim(ctx)) { damage_refuse(msg, DMG_REF_BUSY); return -1; }
    pos = 0;
    while (pos < listlen) {
        if (listlen - pos < 4u) { damage_engine_letdown(ctx); damage_refuse(msg, DMG_REF_LENGTH); return -1; }
        uint32_t off = rd16(list + pos) * 4u;
        uint32_t len = rd16(list + pos + 2u);
        pos += 4u;
        /* the bounds are re-read here, not carried from the pass above: mode 19's list sits in the
         * receiver's buffer, which a later message can reach (the snapshot tail), so the bytes this
         * loop indexes with are the bytes it writes with. The SOURCE bound goes with the cache bound
         * (2026-09-15, the third review): without it a len that grew under the loop kept the write
         * inside the cache but read past the end of the message. */
        if (len > listlen - pos) { damage_engine_letdown(ctx); damage_refuse(msg, DMG_REF_LENGTH); return -1; }
        if (off > size || len > size - off) { damage_engine_letdown(ctx); damage_refuse(msg, DMG_REF_RECORD); return -1; }
        /* and the pointer, tested rather than dereferenced through (2026-09-16 review). Under the
         * engine's word (C1) a release point no longer frees under the loop — it marks the word
         * PENDING and the let-down settles — so the test now catches one that took the pointer
         * before the claim */
        uint8_t *cache = ctx->texture_cache;
        if (cache == 0) { damage_engine_letdown(ctx); damage_refuse(msg, DMG_REF_RECORD); return -1; }
        damage_motion_close_meeting_range(ctx, off, off + len);   /* the same bytes it writes with */
        for (uint32_t i = 0; i < len; i++) cache[off + i] = list[pos + i];
        pos += len;
    }
    ctx->dmg_cache_gen++;
    damage_engine_letdown(ctx);
    return 0;
}

/* Mode 19: [19]{[off4 u16][len u16][data]}… over the session's cache size. */
static int damage_op_cache_write(customCfwContext *ctx, const uint8_t *src, uint32_t srclen) {
    return damage_cache_write_list(ctx, src, src + 1, srclen - 1u, 0);
}

/* ---- mode 25, the deflated cache write (Damage FIRMWARE.md §5.9, C1) ----------------------------
 * [25][zlib stream], inflating to exactly a mode-19 entry list (no mode byte), at most 16,384 B.
 * Order: length >= 3 (1) -> not in a batch or a step (8) -> the lease (3) -> DRAW2 (9) -> ZWRITE
 * (15) -> the inflate: its state and the 16 KiB output from arena 13 (11), a stream that does not
 * end cleanly or runs past 16,384 B (13) -> then mode 19's own checks and semantics on the list
 * (damage_cache_write_list: the entries' shape (1), the lease again (3, C1-R2 A-N1), DRAW2 and ZWRITE
 * again (9, 15, C1-R5 A-N8), the entries inside the cache (5); an empty list writes nothing and does
 * not bump; one bump per message).
 * The top level only, not gated (a cache write, as 12 and 19). A batch or a self-test step refuses
 * it before it gets here (their allow-lists, zlib_glue.c, record 8 as they do for 19, §4); the (8)
 * below is the re-check on the byte that dispatches. Bytes after the stream's end are not read, as
 * for modes 3 and 6. Everything is allocated and freed outside the engine's word. */
#define DMG_MODE_ZWRITE  25u
#define DMG_ZWRITE_MAX   16384u
#define DMG_Z_OK          0
#define DMG_Z_STREAM_END  1
#define DMG_Z_MEM_ERROR  (-4)

/* The inflate into a 16 KiB output from arena 13. Returns the output (the caller frees it) and its
 * length, or 0 and the reason: 11 when the output or the inflate's state could not be allocated, 13
 * when the stream does not end cleanly or would give more than 16,384 B. */
static uint8_t *damage_zwrite_inflate(const uint8_t *z, uint32_t zlen, uint32_t *got, unsigned *why) {
    uint8_t *out = (uint8_t *)cfw_heap13_malloc(DMG_ZWRITE_MAX);
    if (out == 0) { *why = DMG_REF_NO_MEMORY; return 0; }
    uint8_t strm[ZS_SIZE];
    for (uint32_t i = 0; i < ZS_SIZE; i++) strm[i] = 0;
    *(const uint8_t **)(strm + ZS_NEXT_IN) = z;
    *(uint32_t *)(strm + ZS_AVAIL_IN) = zlen;
    *(uint8_t **)(strm + ZS_NEXT_OUT) = out;
    *(uint32_t *)(strm + ZS_AVAIL_OUT) = DMG_ZWRITE_MAX;
    *(uint32_t *)(strm + ZS_ZALLOC) = (uint32_t)(uintptr_t)&zwrap_alloc;
    *(uint32_t *)(strm + ZS_ZFREE) = (uint32_t)(uintptr_t)&zwrap_free;
    *(uint32_t *)(strm + ZS_OPAQUE) = 0;
    /* inflateInit2 with constant arguments fails only for its state (the firmware's zlib 1.1.4
     * allocates the state and the window there) */
    if (FW_INIT2(strm, 15, ZLIB_VER, ZS_SIZE) != DMG_Z_OK) {
        FW_END(strm); cfw_heap13_free(out); *why = DMG_REF_NO_MEMORY; return 0;
    }
    unsigned reason = DMG_REF_STREAM;
    int ok = 0;
    for (;;) {
        uint32_t in_before = *(uint32_t *)(strm + ZS_AVAIL_IN);
        uint32_t out_before = *(uint32_t *)(strm + ZS_AVAIL_OUT);
        int r = FW_INFLATE(strm, 0);                     /* Z_NO_FLUSH: the whole stream is present */
        if (r == DMG_Z_STREAM_END) { ok = 1; break; }    /* ended cleanly inside 16,384 B */
        if (r == DMG_Z_MEM_ERROR) { reason = DMG_REF_NO_MEMORY; break; }   /* a newer zlib's lazy window */
        if (r != DMG_Z_OK) break;                        /* a data error, or no progress (a truncated stream) */
        if (*(uint32_t *)(strm + ZS_AVAIL_OUT) == 0) {
            /* the output is full: the stream must end here with nothing more to give. One more call
             * into a 1-byte buffer tells the two apart (zlib 1.1.4 can report the end one call late) */
            uint8_t extra;
            *(uint8_t **)(strm + ZS_NEXT_OUT) = &extra;
            *(uint32_t *)(strm + ZS_AVAIL_OUT) = 1u;
            r = FW_INFLATE(strm, 0);
            ok = r == DMG_Z_STREAM_END && *(uint32_t *)(strm + ZS_AVAIL_OUT) == 1u;
            if (r == DMG_Z_MEM_ERROR) reason = DMG_REF_NO_MEMORY;
            *(uint32_t *)(strm + ZS_AVAIL_OUT) = 0;      /* the output's own count: all 16,384 used */
            break;
        }
        if (*(uint32_t *)(strm + ZS_AVAIL_IN) == in_before && *(uint32_t *)(strm + ZS_AVAIL_OUT) == out_before)
            break;                                       /* no progress */
    }
    uint32_t left = *(uint32_t *)(strm + ZS_AVAIL_OUT);
    FW_END(strm);
    if (!ok) { cfw_heap13_free(out); *why = reason; return 0; }
    *got = DMG_ZWRITE_MAX - left;
    return out;
}

static int damage_op_zwrite(customCfwContext *ctx, const uint8_t *src, uint32_t srclen, int present) {
    if (srclen < 3u) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
    if (!present || ctx->dmg_st_active) { damage_refuse(src, DMG_REF_MODE); return -1; }
    if (!cfw_fb_lease_active()) { damage_refuse(src, DMG_REF_NO_LEASE); return -1; }
    uint32_t flags = ctx->dmg_flags;                     /* read once here; mode 25 reads them again after its inflate (C1-R5 A-N8) */
    if (!(flags & DMG_FLAG_DRAW2)) { damage_refuse(src, DMG_REF_DRAW2); return -1; }
    if (!(flags & DMG_FLAG_ZWRITE)) { damage_refuse(src, DMG_REF_FLAG); return -1; }
    uint32_t got = 0;
    unsigned why = DMG_REF_STREAM;
    uint8_t *list = damage_zwrite_inflate(src + 1, srclen - 1u, &got, &why);
    if (list == 0) { damage_refuse(src, why); return -1; }
    int r = damage_cache_write_list(ctx, src, list, got, 1);
    cfw_heap13_free(list);                               /* after the let-down: outside the word */
    return r;
}

/* Mode 20: [20|80][rect (or rectL · rectR)], inside a batch only. */
static int damage_op_clip(customCfwContext *ctx, uint32_t panel_w, uint32_t panel_h,
                          const uint8_t *src, uint32_t srclen, int present, cfw_rectlist *rl,
                          int lenses_differ) {
    uint32_t need = lenses_differ ? 17u : 9u;
    if (srclen != need) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
    if (present) { damage_refuse(src, DMG_REF_NO_BATCH); return -1; }
    if (!cfw_fb_lease_active()) { damage_refuse(src, DMG_REF_NO_LEASE); return -1; }
    if (!damage_draw2_armed(ctx)) { damage_refuse(src, DMG_REF_DRAW2); return -1; }
    uint32_t l, t, w, h;
    if (!damage_read_lens_rect(src + 1, lenses_differ, panel_w, panel_h, &l, &t, &w, &h)) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }
    rl->clip_on = 1;
    rl->clip_l = (uint16_t)l; rl->clip_t = (uint16_t)t;
    rl->clip_r = (uint16_t)(l + w); rl->clip_b = (uint16_t)(t + h);
    return 0;
}

/* Mode 21: [21|80][rect (or pair)][level u8]. */
static int damage_op_fill(customCfwContext *ctx, uint8_t *shadow, uint32_t stride,
                          uint32_t panel_w, uint32_t panel_h, const uint8_t *src, uint32_t srclen,
                          cfw_rectlist *rl, int lenses_differ) {
    uint32_t need = lenses_differ ? 18u : 10u;
    if (srclen != need) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
    if (!cfw_fb_lease_active()) { damage_refuse(src, DMG_REF_NO_LEASE); return -1; }
    if (!damage_draw2_armed(ctx)) { damage_refuse(src, DMG_REF_DRAW2); return -1; }
    uint32_t l, t, w, h;
    if (!damage_read_lens_rect(src + 1, lenses_differ, panel_w, panel_h, &l, &t, &w, &h)) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }
    uint32_t level = src[need - 1];
    if (level > 15u) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    damage_clip c = damage_clip_of(rl, panel_w, panel_h);
    int32_t x0 = (int32_t)l < c.l ? c.l : (int32_t)l;
    int32_t y0 = (int32_t)t < c.t ? c.t : (int32_t)t;
    int32_t x1 = (int32_t)(l + w) > c.r ? c.r : (int32_t)(l + w);
    int32_t y1 = (int32_t)(t + h) > c.b ? c.b : (int32_t)(t + h);
    uint8_t pair = (uint8_t)(level * 0x11u);
    for (int32_t y = y0; y < y1; y++) {
        int32_t x = x0;
        if (x < x1 && (x & 1)) { damage_put_nibble(shadow, stride, x, y, (uint8_t)level); x++; }
        uint8_t *row = shadow + (uint32_t)y * stride;
        while (x + 1 < x1) { row[(uint32_t)x >> 1] = pair; x += 2; }
        if (x < x1) damage_put_nibble(shadow, stride, x, y, (uint8_t)level);
    }
    damage_add_rect(rl, &c, (int32_t)l, (int32_t)t, w, h);
    return 0;
}

/* Mode 22: [22|80][rect (or pair)][lut 8 B]; entry i is nibble i, high nibble first. */
static int damage_op_lut(customCfwContext *ctx, uint8_t *shadow, uint32_t stride,
                         uint32_t panel_w, uint32_t panel_h, const uint8_t *src, uint32_t srclen,
                         cfw_rectlist *rl, int lenses_differ) {
    uint32_t need = lenses_differ ? 25u : 17u;
    if (srclen != need) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
    if (!cfw_fb_lease_active()) { damage_refuse(src, DMG_REF_NO_LEASE); return -1; }
    if (!damage_draw2_armed(ctx)) { damage_refuse(src, DMG_REF_DRAW2); return -1; }
    uint32_t l, t, w, h;
    if (!damage_read_lens_rect(src + 1, lenses_differ, panel_w, panel_h, &l, &t, &w, &h)) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }
    const uint8_t *lb = src + need - 8u;
    uint8_t lut[16];
    for (uint32_t i = 0; i < 16u; i++) lut[i] = (i & 1u) ? (uint8_t)(lb[i >> 1] & 0x0fu) : (uint8_t)(lb[i >> 1] >> 4);
    damage_clip c = damage_clip_of(rl, panel_w, panel_h);
    int32_t x0 = (int32_t)l < c.l ? c.l : (int32_t)l;
    int32_t y0 = (int32_t)t < c.t ? c.t : (int32_t)t;
    int32_t x1 = (int32_t)(l + w) > c.r ? c.r : (int32_t)(l + w);
    int32_t y1 = (int32_t)(t + h) > c.b ? c.b : (int32_t)(t + h);
    for (int32_t y = y0; y < y1; y++)
        for (int32_t x = x0; x < x1; x++)
            damage_put_nibble(shadow, stride, x, y, lut[damage_get_nibble(shadow, stride, x, y)]);
    damage_add_rect(rl, &c, (int32_t)l, (int32_t)t, w, h);
    return 0;
}

/* Mode 23: sub 0 [23|80][0][slot][rect (or pair)] capture · sub 1 [23][1][slot] restore at the
 * captured rect · sub 2 [23][2][slot] free (an empty slot is freed silently). Capture into a
 * used slot replaces it. The slots are per lens by construction (each lens runs the op).
 * While a self-test step runs (dmg_st_active, set by the step on this same task) the op takes
 * the self-test's set; nothing is swapped, so a release point on another task that frees the
 * live set can never meet the self-test's slots under its hands (2026-09-15 review).
 * Returns 1 when the shadow changed (a restore), 0 for a capture or a free, -1 refused. */
static int damage_save_apply(customCfwContext *ctx, int st, uint32_t slot, uint32_t sub,
                             uint8_t *shadow, uint32_t stride, uint32_t panel_w, uint32_t panel_h,
                             const uint8_t *src, cfw_rectlist *rl, int lenses_differ);

static int damage_op_save(customCfwContext *ctx, uint8_t *shadow, uint32_t stride,
                          uint32_t panel_w, uint32_t panel_h, const uint8_t *src, uint32_t srclen,
                          cfw_rectlist *rl, int lenses_differ) {
    if (srclen < 3u) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
    uint32_t sub = src[1];
    uint32_t slot = src[2];
    uint32_t need = sub == 0u ? (lenses_differ ? 19u : 11u) : 3u;
    if (srclen != need) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
    if (!cfw_fb_lease_active()) { damage_refuse(src, DMG_REF_NO_LEASE); return -1; }
    if (!damage_draw2_armed(ctx)) { damage_refuse(src, DMG_REF_DRAW2); return -1; }
    if (sub > 2u) { damage_refuse(src, DMG_REF_VALUE); return -1; }
    if (slot >= DMG_SLOTS) { damage_refuse(src, DMG_REF_SCRATCH); return -1; }
    int st = ctx->dmg_st_active != 0;
    /* The live set is freed at release points on other tasks: mark it busy for the access
     * below, so such a release is deferred to damage_slots_leave instead of freeing a buffer
     * this op is reading or has just published. The self-test's set is already covered by the
     * step's own mark. */
    if (!st) damage_slots_enter(ctx);
    int r = damage_save_apply(ctx, st, slot, sub, shadow, stride, panel_w, panel_h, src, rl, lenses_differ);
    if (!st) damage_slots_leave(ctx);
    return r;
}

/* The slot work of mode 23, under the busy mark for the live set. Returns 1 when the shadow
 * changed (a restore), 0 for a capture or a free, -1 refused. */
static int damage_save_apply(customCfwContext *ctx, int st, uint32_t slot, uint32_t sub,
                             uint8_t *shadow, uint32_t stride, uint32_t panel_w, uint32_t panel_h,
                             const uint8_t *src, cfw_rectlist *rl, int lenses_differ) {
    damage_slot *s = st ? &ctx->dmg_st_slots[slot] : &ctx->dmg_slots[slot];
    uint32_t *pool = st ? &ctx->dmg_st_slot_bytes : &ctx->dmg_slot_bytes;
    if (sub == 2u) { damage_slot_free(s, pool); return 0; }
    if (sub == 1u) {
        if (s->buf == 0) { damage_refuse(src, DMG_REF_SCRATCH); return -1; }
        uint32_t rowbytes = ((uint32_t)s->w + 1u) >> 1;
        for (uint32_t y = 0; y < s->h; y++) {
            const uint8_t *row = s->buf + y * rowbytes;
            for (uint32_t x = 0; x < s->w; x++) {
                uint8_t v = (x & 1u) ? (uint8_t)(row[x >> 1] & 0x0fu) : (uint8_t)(row[x >> 1] >> 4);
                damage_put_nibble(shadow, stride, (int32_t)(s->l + x), (int32_t)(s->t + y), v);
            }
        }
        rl_add(rl, s->l, s->t, s->w, s->h);
        return 1;
    }
    uint32_t l, t, w, h;
    if (!damage_read_lens_rect(src + 3, lenses_differ, panel_w, panel_h, &l, &t, &w, &h)) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }
    uint32_t rowbytes = (w + 1u) >> 1;
    uint32_t bytes = rowbytes * h;
    uint32_t held = *pool - (s->buf ? s->bytes : 0u);   /* the slot's own bytes are replaced */
    if (held + bytes > DMG_SAVE_BUDGET) { damage_refuse(src, DMG_REF_SCRATCH); return -1; }
    uint8_t *buf = (uint8_t *)cfw_heap13_malloc(bytes);
    if (buf == 0) { damage_refuse(src, DMG_REF_NO_MEMORY); return -1; }
    damage_slot_free(s, pool);
    for (uint32_t y = 0; y < h; y++) {
        uint8_t *row = buf + y * rowbytes;
        for (uint32_t x = 0; x < rowbytes; x++) row[x] = 0;
        for (uint32_t x = 0; x < w; x++) {
            uint8_t v = damage_get_nibble(shadow, stride, (int32_t)(l + x), (int32_t)(t + y));
            if (x & 1u) row[x >> 1] = (uint8_t)(row[x >> 1] | v);
            else        row[x >> 1] = (uint8_t)(v << 4);
        }
    }
    s->buf = buf;
    s->l = (uint16_t)l; s->t = (uint16_t)t; s->w = (uint16_t)w; s->h = (uint16_t)h;
    s->bytes = bytes;
    *pool += bytes;
    return 0;
}

/* Mode 24: [24][y0 u16][y1 u16], inside a batch only; rows inclusive, y0 <= y1 <= 479. */
static int damage_op_hint(customCfwContext *ctx, uint32_t panel_h, const uint8_t *src, uint32_t srclen,
                          int present, cfw_rectlist *rl) {
    if (srclen != 5u) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
    if (present) { damage_refuse(src, DMG_REF_NO_BATCH); return -1; }
    if (!cfw_fb_lease_active()) { damage_refuse(src, DMG_REF_NO_LEASE); return -1; }
    if (!damage_draw2_armed(ctx)) { damage_refuse(src, DMG_REF_DRAW2); return -1; }
    uint32_t y0 = rd16(src + 1), y1 = rd16(src + 3);
    if (y0 > y1 || y1 >= panel_h) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }
    rl->hint_on = 1;
    rl->hint_y0 = (uint16_t)y0;
    rl->hint_y1 = (uint16_t)y1;
    return 0;
}

/* ---- the dispatcher's door ------------------------------------------------------------------ */

/* Modes 17–25 and 28 (C2) from image_dispatch (zlib_glue.c): `present` is 1 at the top level (present the
 * shadow after a mutation), 0 inside a batch. Returns the firmware's 0 / -1. */
int damage_dispatch_v2(uint8_t *state, const uint8_t *src, uint32_t srclen, int present, void *rl_) {
    cfw_rectlist *rl = (cfw_rectlist *)rl_;
    customCfwContext *ctx = getCustomCfwContext();
    if (ctx == 0 || src == 0 || srclen < 1u) return -1;
    int lenses_differ = (src[0] & 0x80u) != 0;
    uint32_t mode = src[0] & 0x7fu;
    uint32_t w = PANEL_W, h = PANEL_H;
    if (mode == DMG_MODE_CACHE2) return damage_op_cache_write(ctx, src, srclen);
    if (mode == DMG_MODE_ZWRITE) return damage_op_zwrite(ctx, src, srclen, present);
    if (mode == DMG_MODE_CLIP) return damage_op_clip(ctx, w, h, src, srclen, present, rl, lenses_differ);
    if (mode == DMG_MODE_HINT) return damage_op_hint(ctx, h, src, srclen, present, rl);
    uint8_t *shadow = cfw_shadow_buffer(state);
    if (shadow == 0) { damage_refuse(src, DMG_REF_NO_SHADOW); return -1; }
    uint32_t stride = (w + 1u) >> 1;
    int r;
    switch (mode) {
    case DMG_MODE_IMAGE2:  r = damage_op_image(ctx, shadow, stride, w, h, src, srclen, rl, lenses_differ, 0); break;
    case DMG_MODE_VSCALE:  r = damage_op_image(ctx, shadow, stride, w, h, src, srclen, rl, lenses_differ, 1); break;
    case DMG_MODE_STRING2: r = damage_op_string(ctx, shadow, stride, w, h, src, srclen, rl, lenses_differ); break;
    case DMG_MODE_FILL:    r = damage_op_fill(ctx, shadow, stride, w, h, src, srclen, rl, lenses_differ); break;
    case DMG_MODE_LUT:     r = damage_op_lut(ctx, shadow, stride, w, h, src, srclen, rl, lenses_differ); break;
    case DMG_MODE_SAVE: {
        r = damage_op_save(ctx, shadow, stride, w, h, src, srclen, rl, lenses_differ);
        if (r < 0) return -1;
        if (r == 1 && present) present_shadow(state, w, h, rl);   /* a restore changed the shadow */
        return 0;
    }
    default: damage_refuse(src, DMG_REF_MODE); return -1;
    }
    if (r != 0) return -1;
    if (present) present_shadow(state, w, h, rl);
    return 0;
}
