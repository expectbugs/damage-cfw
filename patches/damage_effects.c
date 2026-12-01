#include "cfw_context.h"

/*
 * Damage effects — Damage FIRMWARE.md §7.4 (PIECES), §7.5 (SHRINK), §7.6's hash (C3).
 *
 * Context: this repo is the Damage build of the G2 custom firmware for Adam's own glasses (../DAMAGE.md): the published
 * patch method, one appended code block and a short list of redirected call sites. This file holds C3's verbs that move
 * the panel's own picture in place (PIECES layer old, SHRINK — OWN programs only) or draw the shadow moved in pieces
 * (PIECES layer new). Display-rendering work; nothing runs unless the phone arms EFFECTS and plays an OWN program.
 *
 * Included in patches_main.c after damage_motion.c (its statics are in its unit). Every product of §7.4-§7.5 is a 32-bit
 * product that wraps, computed unsigned and read as s32, `>>` arithmetic (§7.2): damage_mul. The in-place verbs read the
 * framebuffer as their base (b = d, §7.2: the owned rect holds step d) and rewrite it in an order that never reads a row
 * already written, through one 320-B row buffer; their result at step k is the function of (base, b, k) §7.4-§7.5 define,
 * so a fold needs no rule of its own (the fold-invariant harness in host/test_damage_ext.py compares schedules).
 * The verbs' functions are not inlined into the paint: each holds a 320-B row buffer (SHRINK also its kept-index marks), and
 * on the display task's 2 KiB stack (tools/verify.py step 7) they must sit beside the fast DRAW path's chain, not on it.
 */

struct damage_eval_s;
static void damage_glyphs_paint(customCfwContext *ctx, damage_instance *in, uint8_t *buf, const uint8_t *shadow,
                                const damage_track *tr, uint32_t lens, const struct damage_eval_s *e);
static void damage_rows_paint(customCfwContext *ctx, const damage_instance *in, uint8_t *buf, const damage_track *tr,
                              uint32_t lens, const struct damage_eval_s *e);

/* ---- the hash (§7.6): h, H2, H3 (u32, wrapping) ---------------------------------------------------------------------- */
static uint32_t damage_h(uint32_t x) {
    x ^= x >> 16; x *= 0x7FEB352Du; x ^= x >> 15; x *= 0x846CA68Bu; x ^= x >> 16;
    return x;
}
static uint32_t damage_H2(uint32_t s, uint32_t a) { return damage_h(s ^ damage_h(a ^ 0x9E3779B9u)); }
static uint32_t damage_H3(uint32_t s, uint32_t a, uint32_t b) { return damage_h(damage_H2(s, a) ^ damage_h(b ^ 0x85EBCA6Bu)); }

/* a·b as §7.2's products: 32-bit, wrapping, computed unsigned, read as s32 */
static int32_t damage_mul(int32_t a, int32_t b) { return (int32_t)((uint32_t)a * (uint32_t)b); }
/* (a·b + 2048) >> 12, the factor's rounding (§7.4) */
static int32_t damage_mul12(int32_t a, int32_t b) { return (int32_t)((uint32_t)a * (uint32_t)b + 2048u) >> 12; }

/* ---- an in-place track's steps (§7.2: WAITs and exactly one non-WAIT segment) --------------------------------------- */
typedef struct {
    damage_seg g;            /* the one non-WAIT segment, its parameters substituted */
    uint32_t seg, acc, n;    /* its index, the steps of the segments before it, its steps */
} damage_mover;

/* The track's one non-WAIT segment (§7.2's in-place shape, 12 at the values otherwise). 0 when it has none. */
static int damage_mover_of(customCfwContext *ctx, const damage_instance *in, uint32_t t, damage_mover *m) {
    const damage_track *tr = &in->track[t];
    uint32_t acc = 0;
    for (uint32_t s = 0; s < tr->segs; s++) {
        const uint8_t *sp = damage_motion_segp(ctx, in, tr, s);
        uint32_t n = damage_motion_seg_steps(sp, in->param);
        if (sp[0] != DMG_VERB_WAIT) {
            damage_motion_seg(sp, in->param, tr->perlens, in->version == 2u, &m->g);
            m->seg = s; m->acc = acc; m->n = n;
            return 1;
        }
        acc += n;
    }
    return 0;
}

/* The segment's local step at instance step k (§5.4's state rule: before it j = 0, past it j = n) */
static uint32_t damage_mover_j(const damage_mover *m, uint32_t k) {
    if (k <= m->acc) return 0;
    return k - m->acc >= m->n ? m->n : k - m->acc;
}

/* The track's level L at instance step k (§7.4: §5.4's state rule, L_0 = 15), eased from lvl0 to lvl1 */
static int32_t damage_mover_L(customCfwContext *ctx, const damage_mover *m, uint32_t k) {
    if (k == 0u) return 15;
    return damage_motion_ease(m->g.lvl0, (int32_t)m->g.lvl1 - (int32_t)m->g.lvl0, damage_motion_E(ctx->texture_cache, &m->g, damage_mover_j(m, k)));
}

/* G(b -> k) = g_k ∘ … ∘ g_(b+1) as a 16-entry table, g_t(v) = 0 when L_(t-1) = 0, else min(15, ⌊v·L_t / L_(t-1)⌋) (§7.4),
 * and its 256-entry byte table in the context (two pixels a byte, §7.12) */
static const uint8_t *damage_mover_G(customCfwContext *ctx, const damage_mover *m, uint32_t b, uint32_t k) {
    uint8_t G[16];
    for (uint32_t v = 0; v < 16u; v++) G[v] = (uint8_t)v;
    int32_t prev = damage_mover_L(ctx, m, b);
    for (uint32_t t = b + 1u; t <= k; t++) {
        int32_t L = damage_mover_L(ctx, m, t);
        for (uint32_t v = 0; v < 16u; v++) {
            int32_t x = prev == 0 ? 0 : damage_mul(G[v], L) / prev;
            G[v] = (uint8_t)(x > 15 ? 15 : x < 0 ? 0 : x);
        }
        prev = L;
    }
    return damage_bytetab(ctx, G);
}

/* ---- PIECES (§7.4) --------------------------------------------------------------------------------------------------- */
typedef struct {
    int32_t l, t, w, h;      /* the track's area on this lens */
    uint32_t gw, gh, model, stagger, seed;
} damage_grid;

static void damage_grid_of(const damage_track *tr, uint32_t lens, const damage_seg *g, uint32_t tag, damage_grid *G) {
    const uint16_t *a = tr->area[lens];
    G->l = a[0]; G->t = a[1]; G->w = a[2]; G->h = a[3];
    G->gw = g->aux0 & 0xFFu; G->gh = g->aux0 >> 8;
    G->model = g->aux1 & 3u; G->stagger = g->aux1 >> 8;
    G->seed = (uint32_t)g->h0 ^ ((g->opt & 0x80u) ? tag : 0u);   /* §7.2: h0 after substitution, the tag mixed by opt bit 7 */
}
/* piece column i's home edges, piece row j's (§7.4: ⌊i·w/gw⌋, in u32) */
static int32_t damage_grid_x(const damage_grid *G, uint32_t i) { return G->l + (int32_t)((uint32_t)i * (uint32_t)G->w / G->gw); }
static int32_t damage_grid_y(const damage_grid *G, uint32_t j) { return G->t + (int32_t)((uint32_t)j * (uint32_t)G->h / G->gh); }

/* the factor f at ease value e (§7.4): f0 + (((f1 - f0)·e + 2048) >> 12), f0 = w0 and f1 = w1 read as s16 */
static int32_t damage_pieces_f(const damage_seg *g, int32_t e) {
    int32_t f0 = (int16_t)g->w0, f1 = (int16_t)g->w1;
    return f0 + damage_mul12(f1 - f0, e);
}

/* D_p at factor f (§7.4's three models), the piece's local step tr for opt bit 6's reseed */
static void damage_pieces_D(const damage_seg *g, const damage_grid *G, uint32_t lens, uint32_t i, uint32_t j, int32_t f,
                            uint32_t tr, int32_t *Dx, int32_t *Dy) {
    int32_t dx = g->dx[lens], dy = g->dy;
    if (G->model == 0u) { *Dx = damage_mul12(dx, f); *Dy = damage_mul12(dy, f); return; }
    if (G->model == 1u) {
        int32_t cx = (damage_grid_x(G, i) + damage_grid_x(G, i + 1u)) >> 1, cy = (damage_grid_y(G, j) + damage_grid_y(G, j + 1u)) >> 1;
        *Dx = damage_mul12(cx - g->x[lens], f); *Dy = damage_mul12(cy - g->y, f);
        return;
    }
    uint32_t p = j * G->gw + i, r = damage_H3(G->seed, p, (g->opt & 0x40u) ? tr : 0u);
    int32_t rx = (int16_t)(r & 0xFFFFu), ry = (int16_t)(r >> 16);
    *Dx = damage_mul(rx, damage_mul12(dx, f)) >> 15;
    *Dy = damage_mul(ry, damage_mul12(dy, f)) >> 15;
}

/* the ease at the piece's local step tp over n' = steps - stagger steps (§7.4's stagger; stagger 0: E[tp] over steps) */
static int32_t damage_pieces_e(customCfwContext *ctx, const damage_seg *g, uint32_t stagger, uint32_t tp) {
    if (stagger == 0u) return damage_motion_E(ctx->texture_cache, g, tp);
    damage_seg s = *g;
    s.steps = (uint8_t)(g->steps - stagger);
    return damage_motion_E(ctx->texture_cache, &s, tp);
}

/* the local step of piece p under stagger: t_p = min(max(t - δ_p, 0), n'), δ_p = H3(seed, p, 1) mod (stagger + 1) */
static uint32_t damage_pieces_tp(const damage_grid *G, uint32_t steps, uint32_t p, uint32_t t) {
    if (G->stagger == 0u) return t;
    uint32_t d = damage_H3(G->seed, p, 1u) % (G->stagger + 1u), n = steps - G->stagger;
    uint32_t tp = t > d ? t - d : 0u;
    return tp > n ? n : tp;
}

/* Layer new (kind 4): over the track's backdrop (already painted), pieces in index order — the shadow's home rect of piece p
 * drawn at its home rect moved by D_p at its local step, clipped to the area, through the level ramp's byte table, a source
 * pixel 0 not drawn with opt bit 4. Local step t (instance step k's); the shadow is the live one (§7.3). */
static __attribute__((noinline)) void damage_pieces_new(customCfwContext *ctx, uint8_t *fb, const uint8_t *shadow, const damage_track *tr, uint32_t lens,
                              const damage_seg *g, uint32_t t, int32_t lvl, uint32_t tag) {
    damage_grid G;
    damage_grid_of(tr, lens, g, tag, &G);
    uint8_t lut[16];
    cfw_texture_make_lut((uint8_t)lvl, lut);
    const uint8_t *bt = damage_bytetab(ctx, lut);
    int transparent = (g->opt & 0x10u) != 0u;
    int32_t ar = G.l + G.w, ab = G.t + G.h;
    for (uint32_t j = 0; j < G.gh; j++)
        for (uint32_t i = 0; i < G.gw; i++) {
            uint32_t p = j * G.gw + i, tp = damage_pieces_tp(&G, g->steps, p, t);
            int32_t Dx, Dy, f = damage_pieces_f(g, damage_pieces_e(ctx, g, G.stagger, tp));
            damage_pieces_D(g, &G, lens, i, j, f, t, &Dx, &Dy);
            int32_t x0 = damage_grid_x(&G, i), x1 = damage_grid_x(&G, i + 1u), y0 = damage_grid_y(&G, j), y1 = damage_grid_y(&G, j + 1u);
            int32_t X0 = x0 + Dx, X1 = x1 + Dx, Y0 = y0 + Dy, Y1 = y1 + Dy;
            if (X0 < G.l) X0 = G.l;
            if (X1 > ar) X1 = ar;
            if (Y0 < G.t) Y0 = G.t;
            if (Y1 > ab) Y1 = ab;
            for (int32_t Y = Y0; Y < Y1; Y++)
                damage_row_blit(fb + (uint32_t)Y * DMG_STRIDE, shadow + (uint32_t)(Y - Dy) * DMG_STRIDE, X0, X1, -Dx, bt, transparent);
        }
}

/* Layer old (kind 0, in place, §7.4): from base step b to step k. Under the accepted models every piece of one grid row j
 * moves by one Δy (uniform: one piece; radial: D_y depends on the row's centre only; random: gw = 1, dy = 0, D_y = 0), so a
 * destination row takes one source row. Grid rows moving up (or not at all) are written first, in ascending order, then
 * the rows moving down in descending order, then the rows no piece's valid source lands on are vacated: the bands keep
 * their order and grow apart under a non-decreasing ease and f >= 0 (§7.4's informative order), so no row is read after
 * it is written. A destination row: the source row copied into the row buffer, the row's area columns set to the vacate
 * level, then each piece's columns whose source lies in its base rect written through G's byte table, in index order
 * (the higher index wins). The vacate level is not passed through G. Each piece's columns (its moved columns cut to its
 * base columns, and its horizontal move) depend on its grid row, not on the destination row: they are worked out once a
 * band into the context's scratch (eng_piece, cfw_context.h), only the pieces that write a column, in index order, so a
 * present makes gw·gh displacement computations, not Ha·gw (C3 X2). */
static __attribute__((noinline)) void damage_pieces_old(customCfwContext *ctx, uint8_t *fb, const damage_track *tr, uint32_t lens, const damage_mover *m,
                              uint32_t b, uint32_t k, uint32_t tag) {
    const damage_seg *g = &m->g;
    damage_grid G;
    damage_grid_of(tr, lens, g, tag, &G);
    const uint8_t *bt = damage_mover_G(ctx, m, b, k);
    uint8_t vac = (uint8_t)g->src, *rowbuf = ctx->eng_rowbuf, *done = ctx->eng_marks[0];   /* scratch (cfw_context.h) */
    damage_piece_cols *pc = ctx->eng_piece;                        /* scratch: one band's pieces, gw <= 64 */
    uint32_t jb = damage_mover_j(m, b), jk = damage_mover_j(m, k);
    int32_t fB = damage_pieces_f(g, damage_motion_E(ctx->texture_cache, g, jb));
    int32_t fK = damage_pieces_f(g, damage_motion_E(ctx->texture_cache, g, jk));
    int32_t ar = G.l + G.w, ab = G.t + G.h;
    for (uint32_t i = 0; i < (PANEL_H + 7u) >> 3; i++) done[i] = 0;
    for (uint32_t pass = 0; pass < 2u; pass++)
        for (uint32_t jj = 0; jj < G.gh; jj++) {
            uint32_t j = pass == 0u ? jj : G.gh - 1u - jj;
            int32_t Dxk, Dyk, Dxb, Dyb;
            damage_pieces_D(g, &G, lens, 0u, j, fK, jk, &Dxk, &Dyk);
            damage_pieces_D(g, &G, lens, 0u, j, fB, jb, &Dxb, &Dyb);
            int32_t dY = Dyk - Dyb;
            if (pass == 0u ? dY > 0 : dY <= 0) continue;
            int32_t y0 = damage_grid_y(&G, j), y1 = damage_grid_y(&G, j + 1u);
            int32_t mt = y0 + Dyk > G.t ? y0 + Dyk : G.t, mb = y1 + Dyk < ab ? y1 + Dyk : ab;   /* moved rows, clipped */
            int32_t bt0 = y0 + Dyb > G.t ? y0 + Dyb : G.t, bb = y1 + Dyb < ab ? y1 + Dyb : ab;  /* base rows, clipped */
            /* the band's pieces, once: those whose moved columns cut to their base columns hold a column, in index order.
             * Kept only when lo < hi: then lo, hi, lo - dX and hi - dX all lie in the area [l, l + w] (x + w <= 640, the
             * areas rule), so each of lo, hi and dX fits s16 */
            uint32_t np = 0;
            for (uint32_t i = 0; mt < mb && i < G.gw; i++) {
                damage_pieces_D(g, &G, lens, i, j, fK, jk, &Dxk, &Dyk);
                damage_pieces_D(g, &G, lens, i, j, fB, jb, &Dxb, &Dyb);
                int32_t x0 = damage_grid_x(&G, i), x1 = damage_grid_x(&G, i + 1u), dX = Dxk - Dxb;
                int32_t lo = x0 + Dxk > G.l ? x0 + Dxk : G.l, hi = x1 + Dxk < ar ? x1 + Dxk : ar;   /* moved columns */
                int32_t bl = x0 + Dxb > G.l ? x0 + Dxb : G.l, br = x1 + Dxb < ar ? x1 + Dxb : ar;   /* base columns */
                if (lo < bl + dX) lo = bl + dX;
                if (hi > br + dX) hi = br + dX;
                if (lo < hi) { pc[np].lo = (int16_t)lo; pc[np].hi = (int16_t)hi; pc[np].dx = (int16_t)dX; np++; }
            }
            for (int32_t q = 0; q < mb - mt; q++) {
                int32_t Y = pass == 0u ? mt + q : mb - 1 - q, S = Y - dY;
                if (S < bt0 || S >= bb) continue;                  /* its source left the area earlier: vacated below */
                uint8_t *d = fb + (uint32_t)Y * DMG_STRIDE;
                const uint8_t *src = fb + (uint32_t)S * DMG_STRIDE;
                for (uint32_t x = (uint32_t)G.l >> 1; x < ((uint32_t)ar + 1u) >> 1; x++) rowbuf[x] = src[x];
                damage_run_fill(d, G.l, ar, vac);
                for (uint32_t i = 0; i < np; i++) damage_row_blit(d, rowbuf, pc[i].lo, pc[i].hi, -pc[i].dx, bt, 0);
                uint32_t r = (uint32_t)(Y - G.t);
                done[r >> 3] = (uint8_t)(done[r >> 3] | (1u << (r & 7u)));
            }
        }
    for (int32_t q = 0; q < G.h; q++)                              /* rows no valid source lands on: the vacate level */
        if (!((done[(uint32_t)q >> 3] >> ((uint32_t)q & 7u)) & 1u)) damage_run_fill(fb + (uint32_t)(G.t + q) * DMG_STRIDE, G.l, ar, vac);
}

/* ---- SHRINK (§7.5) --------------------------------------------------------------------------------------------------- */
/* The kept indices at size `keep` of a size n >= 1 as a bit mark: the first `keep` of the drop order (i = t with its m low
 * bits reversed, 2^m the least power of two >= n, each i < n in turn) */
static void damage_drop_mark(uint32_t n, uint32_t keep, uint8_t *mark) {
    for (uint32_t i = 0; i < (n + 7u) >> 3; i++) mark[i] = 0;
    uint32_t m = 0;
    while ((1u << m) < n) m++;
    for (uint32_t t = 0, got = 0; t < (1u << m) && got < keep; t++) {
        uint32_t i = 0;
        for (uint32_t bit = 0; bit < m; bit++) if (t & (1u << bit)) i |= 1u << (m - 1u - bit);
        if (i < n) { mark[i >> 3] = (uint8_t)(mark[i >> 3] | (1u << (i & 7u))); got++; }
    }
}
static int damage_mark_has(const uint8_t *mark, uint32_t i) { return (mark[i >> 3] >> (i & 7u)) & 1u; }

/* the size on one axis at instance step k: Wa at instance step 0 or when unscaled (both ends 0), else w0 eased to w1 */
static int32_t damage_shrink_size(customCfwContext *ctx, const damage_mover *m, uint32_t k, uint32_t full, uint32_t s0, uint32_t s1) {
    if (k == 0u || (s0 | s1) == 0u) return (int32_t)full;
    return damage_motion_ease((int32_t)s0, (int32_t)s1 - (int32_t)s0, damage_motion_E(ctx->texture_cache, &m->g, damage_mover_j(m, k)));
}
/* where size `sz` of `full` is placed by an anchor (0 start · 1 centre · 2 end) */
static int32_t damage_shrink_at(uint32_t anchor, int32_t full, int32_t sz) {
    return anchor == 1u ? (full - sz) >> 1 : anchor == 2u ? full - sz : 0;
}

/* SHRINK in place from base step b to step k: each pixel of the area becomes G(b -> k) of the base pixel at the place, at
 * size (W(b), H(b)), of the kept row and column it is the place of at size (W(k), H(k)), else the vacate level. Rows that
 * move up (or stay) are written in ascending order, then the rest in descending order (§7.5's informative order: the
 * places keep their order, so no source row is overwritten before it is read), then the rows no kept row lands on are
 * vacated; a row through the row buffer, its columns two pixels a byte when the width is unscaled, else a pixel at a time
 * through the column map. */
static __attribute__((noinline)) void damage_shrink(customCfwContext *ctx, uint8_t *fb, const damage_track *tr, uint32_t lens, const damage_mover *m,
                          uint32_t b, uint32_t k) {
    const damage_seg *g = &m->g;
    const uint16_t *a = tr->area[lens];
    int32_t l = a[0], t = a[1], Wa = a[2], Ha = a[3];
    int32_t Wb = damage_shrink_size(ctx, m, b, (uint32_t)Wa, g->w0, g->w1), Wk = damage_shrink_size(ctx, m, k, (uint32_t)Wa, g->w0, g->w1);
    int32_t Hb = damage_shrink_size(ctx, m, b, (uint32_t)Ha, g->h0, g->h1), Hk = damage_shrink_size(ctx, m, k, (uint32_t)Ha, g->h0, g->h1);
    uint8_t *rk = ctx->eng_marks[0], *rb_ = ctx->eng_marks[1], *ck = ctx->eng_marks[2], *cb = ctx->eng_marks[3];
    damage_drop_mark((uint32_t)Ha, (uint32_t)Hk, rk); damage_drop_mark((uint32_t)Ha, (uint32_t)Hb, rb_);
    uint32_t wide = (g->w0 | g->w1) != 0u;
    if (wide) { damage_drop_mark((uint32_t)Wa, (uint32_t)Wk, ck); damage_drop_mark((uint32_t)Wa, (uint32_t)Wb, cb); }
    int32_t ak = damage_shrink_at(g->anchor & 3u, Ha, Hk), abv = damage_shrink_at(g->anchor & 3u, Ha, Hb);
    int32_t ck0 = damage_shrink_at((g->anchor >> 2) & 3u, Wa, Wk), cb0 = damage_shrink_at((g->anchor >> 2) & 3u, Wa, Wb);
    const uint8_t *bt = damage_mover_G(ctx, m, b, k);
    uint8_t G16[16], vac = (uint8_t)g->src, *rowbuf = ctx->eng_rowbuf;   /* scratch (cfw_context.h) */
    for (uint32_t v = 0; v < 16u; v++) G16[v] = (uint8_t)(bt[v] & 0x0Fu);
    for (uint32_t pass = 0; pass < 2u; pass++) {
        int32_t nk = 0, nb = 0;                                /* ranks among the kept rows, counted from the pass's end */
        for (int32_t q = 0; q < Ha; q++) {
            int32_t R = pass == 0u ? q : Ha - 1 - q;
            int32_t inK = damage_mark_has(rk, (uint32_t)R), inB = damage_mark_has(rb_, (uint32_t)R);
            int32_t D = pass == 0u ? ak + nk : ak + Hk - 1 - nk, S = pass == 0u ? abv + nb : abv + Hb - 1 - nb;
            nk += inK; nb += inB;
            if (!inK || (pass == 0u ? D > S : D <= S)) continue;
            uint8_t *d = fb + (uint32_t)(t + D) * DMG_STRIDE;
            const uint8_t *src = fb + (uint32_t)(t + S) * DMG_STRIDE;
            for (uint32_t x = (uint32_t)l >> 1; x < ((uint32_t)(l + Wa) + 1u) >> 1; x++) rowbuf[x] = src[x];
            if (!wide) { damage_row_blit(d, rowbuf, l, l + Wa, 0, bt, 0); continue; }
            damage_run_fill(d, l, l + Wa, vac);
            for (int32_t C = 0, mk = 0, mb = 0; C < Wa; C++) {
                int32_t cK = damage_mark_has(ck, (uint32_t)C), cB = damage_mark_has(cb, (uint32_t)C);
                if (cK) {
                    int32_t sx = l + cb0 + mb, X = l + ck0 + mk;
                    uint8_t v = (sx & 1) ? (uint8_t)(rowbuf[(uint32_t)sx >> 1] & 0x0Fu) : (uint8_t)(rowbuf[(uint32_t)sx >> 1] >> 4);
                    damage_put_nibble(fb, DMG_STRIDE, X, t + D, G16[v]);
                }
                mk += cK; mb += cB;
            }
        }
    }
    for (int32_t Y = 0; Y < Ha; Y++)                           /* rows no kept row lands on: the vacate level */
        if (Y < ak || Y >= ak + Hk) damage_run_fill(fb + (uint32_t)(t + Y) * DMG_STRIDE, l, l + Wa, vac);
}

/* ---- the paint's entry for verbs 4 and 5 (damage_motion_paint) ------------------------------------------------------ */
/* Track t of instance `in` at step k (b = in->d, the step its owned rect holds, §7.2). The in-place verbs run only in OWN
 * programs and only in the copy hook (an OWN program writes no END); layer new reads the live shadow (0: not drawn). */
static __attribute__((noinline)) void damage_effects_paint(customCfwContext *ctx, damage_instance *in, uint8_t *buf, const uint8_t *shadow, uint32_t t,
                                 uint32_t k, uint32_t lens, const struct damage_eval_s *e) {
    const damage_track *tr = &in->track[t];
    if (e->g.verb == DMG_VERB_GLYPHS && e->g.kind == 2u) { damage_rows_paint(ctx, in, buf, tr, lens, e); return; }   /* C4 F1 */
    if (e->g.verb == DMG_VERB_GLYPHS) { damage_glyphs_paint(ctx, in, buf, shadow, tr, lens, e); return; }   /* F4 */
    if (e->g.verb == DMG_VERB_PIECES && e->g.kind == DMG_SRC_NEW) {
        if (shadow) damage_pieces_new(ctx, buf, shadow, tr, lens, &e->g, e->j, e->lvl, in->tag);
        return;
    }
    damage_mover m;
    if (!damage_mover_of(ctx, in, t, &m)) return;
    uint32_t b = in->d;
    if (k <= b) return;                                        /* an owner draws only at k > d (§7.3) */
    if (m.g.verb == DMG_VERB_PIECES) damage_pieces_old(ctx, buf, tr, lens, &m, b, k, in->tag);
    else damage_shrink(ctx, buf, tr, lens, &m, b, k);
}

/* ---- the checks (§7.2's order: the walk's 5s are in damage_motion_seg2_ok and the walk; these are the values' 12s) ---- */
/* A track is in place when any of its segments is PIECES kind 0 or SHRINK (F4 adds rain with reveal 1 or 2). */
static int damage_glyphs_rain_reveal(customCfwContext *ctx, const damage_seg *g);
static int damage_motion_track_in_place(customCfwContext *ctx, const damage_instance *in, const damage_track *tr) {
    if (in->version != 2u) return 0;
    for (uint32_t s = 0; s < tr->segs; s++) {
        const uint8_t *sp = damage_motion_segp(ctx, in, tr, s);
        if ((sp[0] == DMG_VERB_PIECES && sp[3] == DMG_SRC_RECORD) || sp[0] == DMG_VERB_SHRINK) return 1;
        if (sp[0] == DMG_VERB_GLYPHS && sp[3] == 1u) {                            /* F4: rain with reveal 1 or 2 */
            damage_seg g;
            damage_motion_seg(sp, in->param, tr->perlens, 1u, &g);
            if (damage_glyphs_rain_reveal(ctx, &g) > 0) return 1;
        }
    }
    return 0;
}

/* PIECES' and SHRINK's values after substitution (12, §7.4, §7.5) — one line each. */
static int damage_effects_values(customCfwContext *ctx, const damage_instance *in, uint32_t t, const damage_seg *g) {
    const damage_track *tr = &in->track[t];
    uint32_t gw = g->aux0 & 0xFFu, gh = g->aux0 >> 8, model = g->aux1 & 3u, stagger = g->aux1 >> 8;
    if (g->verb == DMG_VERB_SHRINK) {
        uint32_t Wa = tr->area[0][2], Ha = tr->area[0][3];
        if ((g->w0 | g->w1) != 0u && !(g->w1 <= g->w0 && g->w0 <= Wa)) return 0;    /* w0 = w1 = 0, or 0 <= w1 <= w0 <= Wa */
        if ((g->h0 | g->h1) != 0u && !(g->h1 <= g->h0 && g->h0 <= Ha)) return 0;    /* the same for h0, h1 against Ha */
        if (g->src > 15u) return 0;                                                   /* the vacate level */
        for (uint32_t j = 0; j <= g->steps; j++) {                                    /* every eased level 0..15: they feed G */
            int32_t v = damage_motion_ease(g->lvl0, (int32_t)g->lvl1 - (int32_t)g->lvl0, damage_motion_E(ctx->texture_cache, g, j));
            if (v < 0 || v > 15) return 0;
        }
        return 1;
    }
    if (gw < 1u || gw > 64u || gh < 1u || gh > 64u || gw * gh > 256u) return 0;    /* the grid */
    if (model == 0u && g->aux0 != 0x0101u) return 0;                               /* uniform: the area as one piece */
    if (model == 1u && (g->dx[0] | g->dx[1] | g->dy) != 0) return 0;               /* radial: no dx, dy */
    if (stagger != 0u && g->kind == DMG_SRC_RECORD) return 0;                      /* stagger: layer new only */
    if (stagger != 0u && stagger >= g->steps) return 0;                            /* n' = steps - stagger >= 1 */
    if (g->kind == DMG_SRC_NEW && g->src != 0u) return 0;                          /* layer new: src 0 */
    if (g->kind == DMG_SRC_RECORD && g->src > 15u) return 0;                       /* layer old: the vacate level */
    if (g->kind == DMG_SRC_RECORD && g->w0 != 0u) return 0;                        /* layer old: f0 = 0 */
    if (g->kind == DMG_SRC_RECORD && model == 1u && (int16_t)g->w1 < 0) return 0;  /* layer old radial: f1 >= 0 */
    if (g->kind == DMG_SRC_RECORD && model == 2u && (gw != 1u || g->dy != 0)) return 0;   /* layer old random: slices */
    for (uint32_t j = 0; j <= g->steps; j++) {                                     /* every eased level 0..15 */
        int32_t v = damage_motion_ease(g->lvl0, (int32_t)g->lvl1 - (int32_t)g->lvl0, damage_motion_E(ctx->texture_cache, g, j));
        if (v < 0 || v > 15) return 0;
    }
    return 1;
}

/* An in-place segment moves pixels unless it is PIECES with f1 = 0, PIECES uniform or random with no dx, dy, or SHRINK with
 * both axes unscaled (§7.2; F4: a rain track never) */
static int damage_effects_moves(const damage_seg *g) {
    if (g->verb == DMG_VERB_SHRINK) return (g->w0 | g->w1 | g->h0 | g->h1) != 0u;
    if (g->w1 == 0u) return 0;                  /* GLYPHS' w1 is 0 by its field rule (5): a rain track never moves pixels */
    if ((g->aux1 & 3u) != 1u && (g->dx[0] | g->dx[1] | g->dy) == 0) return 0;
    return 1;
}

/* §7.2's in-place track rules (12): WAITs and exactly one non-WAIT segment; the program's first track and its only
 * in-place track; no later track meeting its area while it moves pixels (one box over both lenses, as every meeting).
 * Called only for an in-place track t (damage_motion_values). */
static int damage_effects_track_ok(customCfwContext *ctx, const damage_instance *in, uint32_t t) {
    const damage_track *tr = &in->track[t];
    uint32_t movers = 0;
    for (uint32_t s = 0; s < tr->segs; s++) movers += damage_motion_segp(ctx, in, tr, s)[0] != DMG_VERB_WAIT;
    if (movers != 1u) return 0;                                                    /* exactly one non-WAIT segment */
    for (uint32_t u = 1; u < in->tracks; u++)        /* the first and only in-place track: a track t past the first meets */
        if (damage_motion_track_in_place(ctx, in, &in->track[u])) return 0;       /* itself here (u = t), a second one too */
    damage_mover m;
    if (!damage_mover_of(ctx, in, t, &m) || !damage_effects_moves(&m.g)) return 1;
    int32_t a[4], b[4];
    damage_track_box(tr, 2u, a);
    for (uint32_t u = 1; u < in->tracks; u++) {
        damage_track_box(&in->track[u], 2u, b);
        if (damage_boxes_meet(a, b)) return 0;                                     /* a later track over a moving one */
    }
    return 1;
}

/* ---- GLYPHS (§7.6): cells and rain, from the atlas ------------------------------------------------------------------ */
/* The records GLYPHS reads, each inside the cache (the walk's 5s; their bytes in the read range):
 *   cell table  n u16 (1..1024) · 0 u16 · off4[n]          rain record (16 B) cols · trail · cw · ch · font u16 ·
 *   cell list   count u16 (1..512) · alphabet u16 ·                         alphabet u16 · headLvl · tailLvl · reveal ·
 *               noise · 0 · 0 · 0 · count × 12 B cells                       fillLvl · spread · flicker · 0 u16
 *   cell        bx s16 · by s16 · bw · bh · font u16 · old · new · fill · opt
 *   alphabet    n u8 (1..224) · codes (32..255)             font        224 × u16 off4 (448 B): code c's glyph record
 *   glyph       [w u8][h u8][RLE] (a v1 record)
 * Codes 0 and 32 draw nothing and name no glyph record: their font entries are never read. */
#define DMG_CELLS_MAX   512u
#define DMG_TABLE_MAX   1024u
#define DMG_FONT_BYTES  448u
#ifdef CFW_HOST
volatile uint32_t host_glyph_cut;        /* a glyph's stream cut to this many bytes at the draw (0: none; F4's host door) */
volatile uint32_t host_glyph_walks;      /* glyph records walked (F4's counting door: each (font, code) once a walk) */
volatile uint32_t host_glyph_pieces;     /* C4 F1: run pieces the glyph walk visited (the count pin: rows above the clip
                                          * are passed by a pixel count, no piece; nothing at or below its bottom) */
volatile uint32_t host_rows_painted;      /* C4 F1: ROWS rows past the cull (the cull's count pin) */
#define DMG_HOST_GLYPH_WALK() (host_glyph_walks++)
#define DMG_HOST_PIECE() (host_glyph_pieces++)
#define DMG_HOST_ROW() (host_rows_painted++)
#else
#define DMG_HOST_ROW() ((void)0)
#define DMG_HOST_GLYPH_WALK() ((void)0)
#define DMG_HOST_PIECE() ((void)0)
#endif

static const uint8_t *damage_glyphs_at(customCfwContext *ctx, uint32_t off4) { return ctx->texture_cache + off4 * 4u; }

/* rain's reveal (0..2) for a walked rain record; -1 when its record is outside the cache (the walk refuses it, 5) */
static int damage_glyphs_rain_reveal(customCfwContext *ctx, const damage_seg *g) {
    uint32_t off = (uint32_t)g->src * 4u;
    if (ctx->texture_cache == 0 || off > damage_cache_size(ctx) || damage_cache_size(ctx) - off < 16u) return -1;
    return damage_glyphs_at(ctx, g->src)[10];
}

/* [lo, hi) grows to hold [a, b) */
static void damage_range_fold(uint32_t a, uint32_t b, uint32_t *lo, uint32_t *hi) { if (a < *lo) *lo = a; if (b > *hi) *hi = b; }

/* An alphabet at off4 inside the cache, n 1..224, each code 32..255 (5); folded into the read range. */
static int damage_glyphs_alphabet(customCfwContext *ctx, uint32_t a4, uint32_t *lo, uint32_t *hi) {
    uint32_t size = damage_cache_size(ctx), off = a4 * 4u;
    if (off >= size) return 0;
    const uint8_t *a = ctx->texture_cache + off;
    uint32_t n = a[0];
    if (n < 1u || n > 224u || size - off < 1u + n) return 0;
    for (uint32_t i = 1; i <= n; i++) if (a[i] < 32u) return 0;
    damage_range_fold(off, off + 1u + n, lo, hi);
    return 1;
}

/* The font at f4 as this walk met it (eng_glyph: four kept fonts, cleared at the start of every naming walk, and a fifth
 * slot for a font met when the four are taken, cleared at each such meeting). A segment walks each of its fonts at one
 * meeting (the walk groups a cell list by font), so a pair is walked once a segment always, and once a walk for the first
 * four fonts it meets. */
static damage_glyph_font *damage_glyphs_slot(customCfwContext *ctx, uint32_t f4) {
    for (uint32_t i = 0; i + 1u < DMG_GLYPH_FONTS; i++)
        if (ctx->eng_glyph[i].used && ctx->eng_glyph[i].f4 == f4) return &ctx->eng_glyph[i];
    uint32_t i = 0;
    while (i + 1u < DMG_GLYPH_FONTS && ctx->eng_glyph[i].used) i++;
    damage_glyph_font *m = &ctx->eng_glyph[i];                   /* a free kept slot, or the fifth */
    m->used = 1u; m->f4 = (uint16_t)f4;
    for (uint32_t k = 0; k < sizeof m->mark; k++) m->mark[k] = 0;
    return m;
}

/* One glyph record, code c of the font m holds: the font's entry read and the record walked once a walk per (font, code), its
 * RLE length kept. Codes 0 and 32 name none. 0 (5): the font or the record outside the cache, or the record malformed. */
static int damage_glyphs_glyph(customCfwContext *ctx, damage_glyph_font *m, uint32_t c, uint32_t *lo, uint32_t *hi) {
    if (c == 0u || c == 32u) return 1;
    uint32_t size = damage_cache_size(ctx), off = (uint32_t)m->f4 * 4u, i = c - 32u;
    if ((m->mark[i >> 3] >> (i & 7u)) & 1u) return 1;                         /* walked already in this walk */
    if (off > size || size - off < DMG_FONT_BYTES) return 0;
    damage_range_fold(off, off + DMG_FONT_BYTES, lo, hi);
    uint32_t g4 = rd16(ctx->texture_cache + off + 2u * i);
    cfw_cached_image img;
    DMG_HOST_GLYPH_WALK();
    if (!damage_image1_at(ctx, g4 * 4u, &img)) return 0;
    damage_range_fold(g4 * 4u, g4 * 4u + 2u + img.rle_len, lo, hi);
    m->mark[i >> 3] = (uint8_t)(m->mark[i >> 3] | (1u << (i & 7u)));
    m->len[i] = (uint16_t)img.rle_len;
    return 1;
}

/* C4 (§8.4): code c's glyph record in the font m holds (c not 0 or 32; the font entry walked) */
static const uint8_t *damage_glyphs_rec(customCfwContext *ctx, const damage_glyph_font *m, uint32_t c) {
    return ctx->texture_cache + rd16(ctx->texture_cache + (uint32_t)m->f4 * 4u + 2u * (c - 32u)) * 4u;
}

/* C3 F5 (§7.12): a walked code's RLE length and w·h (its record's header) in the font m holds; 0 for codes 0 and 32 */
static uint32_t damage_glyphs_L(const damage_glyph_font *m, uint32_t c) { return c == 0u || c == 32u ? 0u : m->len[c - 32u]; }
static uint32_t damage_glyphs_wh(customCfwContext *ctx, const damage_glyph_font *m, uint32_t c) {
    if (c == 0u || c == 32u) return 0u;
    const uint8_t *r = ctx->texture_cache + rd16(ctx->texture_cache + (uint32_t)m->f4 * 4u + 2u * (c - 32u)) * 4u;
    return (uint32_t)r[0] * r[1];
}

/* A font's alphabet glyphs (a: the walked alphabet), each walked unless this walk walked it already; *Lg and *g the longest
 * RLE length and the largest w·h among them, code 32 aside (§7.12's alphabet part) */
static int damage_glyphs_alpha_in(customCfwContext *ctx, damage_glyph_font *m, const uint8_t *a, uint32_t *lo, uint32_t *hi,
                                  uint32_t *Lg, uint32_t *g) {
    *Lg = 0; *g = 0;
    for (uint32_t i = 1; i <= a[0]; i++) {
        if (!damage_glyphs_glyph(ctx, m, a[i], lo, hi)) return 0;
        uint32_t l = damage_glyphs_L(m, a[i]), wh = damage_glyphs_wh(ctx, m, a[i]);
        if (l > *Lg) *Lg = l;
        if (wh > *g) *g = wh;
    }
    return 1;
}

/* ---- C4 F1 (Damage FIRMWARE.md §8.4, §8.5): ROWS, GLYPHS kind 2 ------------------------------------------------------ */
/* The row table at src (off4): n u16 (1..1024) · pitch s16 · alphabet off4 u16 · flags u8 (bit 0 RING) · 0 u8 · off4[n] u16 */
#define DMG_ROWS_HEAD 8u
#define DMG_ROWS_RING 1u

/* Row i's table index (§8.4): r_i = aux0 (s16) + i; a RING table wraps it (Euclidean, never negative), a plain table names
 * nothing past either end (-1: not walked, not drawn, not in the read range, no budget) */
static int32_t damage_rows_q(const damage_seg *g, uint32_t i, uint32_t n, uint32_t ring) {
    int32_t r = (int16_t)g->aux0 + (int32_t)i, q = r % (int32_t)n;
    if (ring) return q < 0 ? q + (int32_t)n : q;
    return r >= 0 && r < (int32_t)n ? r : -1;
}

/* The walk of a ROWS segment (5 for each, §8.4, §8.5): the row table (n, flags bits 1-7 and the reserved byte zero, the
 * header and its n entries inside the cache — the entries of the rows named alone followed); each named row's record inside
 * the cache, len >= 4, items of types 1..3 filling len exactly; RUN — n 1..255, its reserved byte 0, opt bits 4-7 zero,
 * each code 0 or 32..255, its font and every glyph record its codes name (each (font, code) once a walk; a RUN of only
 * codes 0 and 32 reads no font); PIECE — opt bits 4-7 zero, a v2 record whose every token decodes inside the cache; FILL —
 * opt bits 4-7 zero, w and h at least 1, its reserved byte 0; and the band rule: each item's [y, y + ih) inside
 * [top, top + h). Everything it reads goes into the read range. `*term`: the GLYPHS ROWS term (§8.5), counted at every row
 * named (a RING row at each time it is named; the cull not counted). C4 F2, roles 1 and 2 with N >= 1 (h1 bits 0-7): the
 * table's alphabet named (0xFFFF: 5) and §7.6's form, its n + 1 bytes in the read range, and in every RUN that names a
 * glyph each alphabet code's glyph record walked in the RUN's font, its height under the band rule and its RLE length and
 * w·h in the codes' Lg and g; with `box` (opt bit 3, role 1) each code other than 0 and 32 adds
 * min(max(adv, 0), Wa)·min(h, Ha) + 372, h the record's band height. With role 0 or N = 0 the alphabet is not read. */
static int damage_rows_walk(customCfwContext *ctx, const damage_seg *g, uint64_t Wa, uint64_t Ha, uint32_t *lo, uint32_t *hi,
                            uint64_t *term) {
    uint32_t size = damage_cache_size(ctx), off = (uint32_t)g->src * 4u, m = g->aux1 & 63u, box = (g->opt & 0x08u) != 0u;
    if (off > size || size - off < DMG_ROWS_HEAD) return 0;
    const uint8_t *tb = ctx->texture_cache + off, *al = 0;
    uint32_t n = rd16(tb), a4 = rd16(tb + 4);
    if (n < 1u || n > DMG_TABLE_MAX || (tb[6] & 0xFEu) != 0u || tb[7] != 0u) return 0;     /* n; flags bits 1-7; the byte */
    if (size - off - DMG_ROWS_HEAD < 2u * n) return 0;                                     /* the n entries */
    damage_range_fold(off, off + DMG_ROWS_HEAD + 2u * n, lo, hi);
    if ((g->h1 & 0xFFu) != 0u) {                       /* roles 1 and 2 with N >= 1 (role 0's h1 is 0: seg2_ok, first) */
        if (a4 == 0xFFFFu || !damage_glyphs_alphabet(ctx, a4, lo, hi)) return 0;           /* named; §7.6's form */
        al = ctx->texture_cache + a4 * 4u;
    }
    uint64_t sum = 0;
    for (uint32_t i = 0; i < m; i++) {
        int32_t q = damage_rows_q(g, i, n, tb[6] & DMG_ROWS_RING);
        if (q < 0) continue;
        uint32_t ro = rd16(tb + DMG_ROWS_HEAD + 2u * (uint32_t)q) * 4u;
        if (ro > size || size - ro < 4u) return 0;
        const uint8_t *rc = ctx->texture_cache + ro;
        uint32_t len = rd16(rc);
        int32_t top = (int8_t)rc[2], bot = top + (int32_t)rc[3];
        if (len < 4u || len > size - ro) return 0;
        damage_range_fold(ro, ro + len, lo, hi);
        sum += 64u;
        for (uint32_t p = 4u; p < len;) {
            const uint8_t *it = rc + p;
            uint32_t type = it[0], need = type == 1u ? 10u : type == 2u ? 8u : type == 3u ? 10u : 0u;
            if (need == 0u || len - p < need) return 0;                                    /* a type; an item cut by len */
            if ((it[1] & 0xF0u) != 0u) return 0;                                           /* opt: the level L only */
            if (type == 3u) {                                                              /* FILL */
                uint32_t w = rd16(it + 6), h = it[8];
                int32_t y = (int16_t)rd16(it + 4);
                if (w < 1u || h < 1u || it[9] != 0u) return 0;
                if (y < top || y + (int32_t)h > bot) return 0;                             /* the band */
                sum += (w < Wa ? w : Wa) * (h < Ha ? h : Ha) + 64u;
                p += 10u;
            } else if (type == 2u) {                                                       /* PIECE */
                damage_image2 img;
                uint32_t r4 = rd16(it + 2) * 4u;
                int32_t y = (int16_t)rd16(it + 6);
                if (!damage_image2_at(ctx, r4, &img)) return 0;
                if (y < top || y + (int32_t)img.height > bot) return 0;                    /* the band */
                damage_range_fold(r4, r4 + 4u + img.rle_len, lo, hi);
                sum += 16u * (uint64_t)img.rle_len + 10u * (uint64_t)img.width * img.height + 64u;
                p += 8u;
            } else {                                                                       /* RUN */
                uint32_t k = it[8], ih = 0, aL = 0, aG = 0;
                int32_t y = (int16_t)rd16(it + 6);
                if (k < 1u || it[9] != 0u || len - p - 10u < 2u * k) return 0;
                damage_glyph_font *fm = 0;
                for (uint32_t j = 0; j < k; j++) {
                    uint32_t c = it[10u + 2u * j];
                    if (c != 0u && c < 32u) return 0;                                      /* a code 0 or 32..255 */
                    if (c == 0u || c == 32u) continue;                                     /* names no glyph record */
                    if (fm == 0) fm = damage_glyphs_slot(ctx, rd16(it + 2));
                    if (!damage_glyphs_glyph(ctx, fm, c, lo, hi)) return 0;
                    if (damage_glyphs_rec(ctx, fm, c)[1] > ih) ih = damage_glyphs_rec(ctx, fm, c)[1];
                }
                if (fm != 0 && al != 0) {                     /* the alphabet in this RUN's font: walked, its heights banded */
                    if (!damage_glyphs_alpha_in(ctx, fm, al, lo, hi, &aL, &aG)) return 0;
                    for (uint32_t j = 1; j <= al[0]; j++)
                        if (al[j] != 32u && damage_glyphs_rec(ctx, fm, al[j])[1] > ih) ih = damage_glyphs_rec(ctx, fm, al[j])[1];
                }
                if (ih != 0u && (y < top || y + (int32_t)ih > bot)) return 0;              /* the band (glyphs named) */
                sum += 64u;
                for (uint32_t j = 0; j < k; j++) {                     /* the term: each code other than 0 and 32 */
                    uint32_t c = it[10u + 2u * j];
                    if (c == 0u || c == 32u) continue;
                    uint32_t l = damage_glyphs_L(fm, c), wh = damage_glyphs_wh(ctx, fm, c);
                    int32_t adv = (int8_t)it[11u + 2u * j];
                    uint64_t bw = adv > 0 ? (uint64_t)adv : 0u, bh = rc[3];
                    sum += 16u * (uint64_t)(l > aL ? l : aL) + 10u * (uint64_t)(wh > aG ? wh : aG) + 64u;
                    if (box) sum += (bw < Wa ? bw : Wa) * (bh < Ha ? bh : Ha) + 372u;      /* `box` (role 1) */
                }
                p += 10u + 2u * k;
            }
        }
    }
    *term = sum;
    return 1;
}

/* The walk of a GLYPHS segment's named records (§7.6; 5 for each): CELLS — the cell table, the index below its n, the list,
 * its alphabet, every cell (codes, fill, opt, its font) and every glyph its codes and the alphabet's name; RAIN — the rain
 * record, its alphabet, font and glyphs; reveal 1 or 2 only in an OWN program (§7.2). C3 F5: `*term`, the segment's step
 * budget term (§7.12) from track tr's rects: CELLS Σ (min(bw, Wa)·min(bh, Ha) + 16·Lg_c + 10·g_c + 64), RAIN
 * A + cols·trail·(cw·ch + 64 + G) — codes 0 and 32 adding nothing. */
static int damage_glyphs_walk(customCfwContext *ctx, const damage_seg *g, uint32_t pflags, const damage_track *tr, uint32_t *lo,
                              uint32_t *hi, uint64_t *term) {
    uint32_t size = damage_cache_size(ctx), off = (uint32_t)g->src * 4u, aL, aG;
    uint64_t Wa = tr->area[0][2] > tr->area[1][2] ? tr->area[0][2] : tr->area[1][2];
    uint64_t Ha = tr->area[0][3] > tr->area[1][3] ? tr->area[0][3] : tr->area[1][3];
    uint64_t A0 = (uint64_t)tr->area[0][2] * tr->area[0][3], A1 = (uint64_t)tr->area[1][2] * tr->area[1][3];
    if (g->kind == 2u) return damage_rows_walk(ctx, g, Wa, Ha, lo, hi, term);                 /* C4 F1: ROWS */
    if (g->kind == 1u) {
        if (off > size || size - off < 16u) return 0;
        const uint8_t *r = ctx->texture_cache + off;
        if (r[0] < 1u || r[0] > 128u || r[1] < 1u || r[1] > 32u || r[2] == 0u || r[3] == 0u) return 0;   /* cols, trail, cw, ch */
        if (r[8] > 15u || r[9] > 15u || r[10] > 2u || r[11] > 15u || r[13] == 0u) return 0;     /* levels, reveal, flicker */
        if (rd16(r + 14) != 0u) return 0;                                                    /* the reserved u16 */
        if (r[10] != 0u && !(pflags & DMG_PROG_OWN)) return 0;                               /* in place: OWN only */
        damage_range_fold(off, off + 16u, lo, hi);
        uint32_t f4 = rd16(r + 4), a4 = rd16(r + 6);
        if (!damage_glyphs_alphabet(ctx, a4, lo, hi)) return 0;
        const uint8_t *a = ctx->texture_cache + a4 * 4u;
        if (!damage_glyphs_alpha_in(ctx, damage_glyphs_slot(ctx, f4), a, lo, hi, &aL, &aG)) return 0;
        uint32_t named = 0;                                   /* the alphabet holds a code other than 32 */
        for (uint32_t i = 1; i <= a[0]; i++) named |= a[i] != 32u;
        uint64_t cell = (uint64_t)r[2] * r[3], G = named ? 16u * (uint64_t)aL + 10u * cell : 0u;
        *term = (A0 > A1 ? A0 : A1) + (uint64_t)r[0] * r[1] * (cell + 64u + G);
        return 1;
    }
    if (off > size || size - off < 4u) return 0;
    const uint8_t *tb = ctx->texture_cache + off;
    uint32_t n = rd16(tb);
    if (n < 1u || n > DMG_TABLE_MAX || rd16(tb + 2) != 0u || size - off - 4u < 2u * n) return 0;   /* the table */
    if (g->aux0 >= n) return 0;                                                          /* the index */
    damage_range_fold(off, off + 4u + 2u * n, lo, hi);
    uint32_t l4 = rd16(tb + 4u + 2u * g->aux0), loff = l4 * 4u;
    if (loff > size || size - loff < 8u) return 0;
    const uint8_t *L = ctx->texture_cache + loff;
    uint32_t count = rd16(L), a4 = rd16(L + 2);
    if (count < 1u || count > DMG_CELLS_MAX || L[5] != 0u || L[6] != 0u || L[7] != 0u) return 0;    /* the list's head */
    if (size - loff - 8u < 12u * count) return 0;
    damage_range_fold(loff, loff + 8u + 12u * count, lo, hi);
    if (!damage_glyphs_alphabet(ctx, a4, lo, hi)) return 0;
    const uint8_t *a = ctx->texture_cache + a4 * 4u;
    for (uint32_t c = 0; c < count; c++) {                                              /* each cell's fields */
        const uint8_t *cl = L + 8u + 12u * c;
        uint32_t old = cl[8], nw = cl[9], fill = cl[10], opt = cl[11];
        if ((old != 0u && old < 32u) || (nw != 0u && nw < 32u)) return 0;                /* codes: 0 or 32..255 */
        if (fill > 15u && fill != 0xFFu) return 0;                                       /* fill: 0..15, 0xFF none */
        if ((opt & 0xD0u) != 0u) return 0;                                               /* opt: level, bit 5 */
    }
    uint64_t sum = 0;
    for (uint32_t c = 0; c < count; c++) {                    /* each font at its first cell: the alphabet, then every */
        uint32_t f4 = rd16(L + 8u + 12u * c + 6u), first = 1;  /* cell of that font's old and new codes, and its term */
        for (uint32_t q = 0; q < c && first; q++) first = rd16(L + 8u + 12u * q + 6u) != f4;
        if (!first) continue;
        damage_glyph_font *m = damage_glyphs_slot(ctx, f4);
        if (!damage_glyphs_alpha_in(ctx, m, a, lo, hi, &aL, &aG)) return 0;
        for (uint32_t q = c; q < count; q++) {
            const uint8_t *cl = L + 8u + 12u * q;
            if (rd16(cl + 6) != f4) continue;
            if (!damage_glyphs_glyph(ctx, m, cl[8], lo, hi) || !damage_glyphs_glyph(ctx, m, cl[9], lo, hi)) return 0;
            uint32_t Lc = aL, gc = aG, l, wh;
            l = damage_glyphs_L(m, cl[8]); if (l > Lc) Lc = l;
            l = damage_glyphs_L(m, cl[9]); if (l > Lc) Lc = l;
            wh = damage_glyphs_wh(ctx, m, cl[8]); if (wh > gc) gc = wh;
            wh = damage_glyphs_wh(ctx, m, cl[9]); if (wh > gc) gc = wh;
            sum += (cl[4] < Wa ? cl[4] : Wa) * (cl[5] < Ha ? cl[5] : Ha) + 16u * (uint64_t)Lc + 10u * (uint64_t)gc + 64u;
        }
    }
    *term = sum;
    return 1;
}

/* GLYPHS' values (12): the noise below the steps (CELLS: n - N >= 1; C4, ROWS with role 1 or 2: n - N >= 1, N h1's bits
 * 0-7); rain in place with still offsets; every eased level 0..15 (C4 F1: ROWS' too). Called after the walk, so every record
 * named is inside the cache and well formed. */
static int damage_glyphs_values(customCfwContext *ctx, const damage_seg *g) {
    if (g->kind == 2u && (g->h1 & 0xFFu) >= g->steps) return 0;          /* ROWS' n - N >= 1 (role 0's h1 is 0: seg2_ok) */
    if (g->kind == 0u) {
        const uint8_t *L = damage_glyphs_at(ctx, rd16(damage_glyphs_at(ctx, g->src) + 4u + 2u * g->aux0));
        if (L[4] >= g->steps) return 0;                                                 /* n - N >= 1 */
    } else if (g->kind == 1u && damage_glyphs_at(ctx, g->src)[10] != 0u && (g->dx[0] | g->dx[1] | g->dy) != 0) return 0;   /* in place: still */
    for (uint32_t j = 0; j <= g->steps; j++) {
        int32_t v = damage_motion_ease(g->lvl0, (int32_t)g->lvl1 - (int32_t)g->lvl0, damage_motion_E(ctx->texture_cache, g, j));
        if (v < 0 || v > 15) return 0;
    }
    return 1;
}

/* One glyph's pixels at (x, y) inside `c`, through `lut`, a source pixel of 0 not drawn: w x h pixels from the RLE stream
 * `p`, read only inside its `len` bytes (the bytes from the stream to the instance's read range's end: the record was walked
 * whole at the opening walk, and a write over it closes the instance) — a stream that runs out ends the draw. C4 F1
 * (Damage FIRMWARE.md §8.8): the row and the column are counters (no division a piece), the rows above the clip's top are
 * passed by counting their pixels (no work a piece), and the draw ends at the first row at or below the clip's bottom (V2F
 * F-1's early stop: a glyph below the area costs a compare). The pixels are C3's walk's (a host differential compares the
 * two, `host_glyph_draw_both`). Serves CELLS and RAIN (v1 glyphs: u8 w, h) and ROWS (its glyphs, and PIECE's v2 record:
 * u16 w, h). w and h are at least 1 on every walked record; the test keeps the counters' loop finite on any input. */
static void damage_glyph_draw(uint8_t *buf, const damage_clip *c, int32_t x, int32_t y, const uint8_t *p, uint32_t len,
                              uint32_t w, uint32_t h, const uint8_t *lut) {
#ifdef CFW_HOST
    if (host_glyph_cut && len > host_glyph_cut) len = host_glyph_cut;
#endif
    if (w == 0u || h == 0u) return;
    uint32_t pass = 0, rows = h, col = 0, pos = 0;
    int32_t py = y;
    if (y < c->t) {                                               /* rows above the clip: passed by a pixel count */
        uint32_t above = (uint32_t)c->t - (uint32_t)y;
        if (above >= h) return;
        pass = above * w; rows = h - above; py = c->t;
    }
    if (py >= c->b) return;                                       /* nothing at or below the clip's bottom is drawn */
    uint8_t *row = buf + (uint32_t)py * DMG_STRIDE;
    for (;;) {
        uint32_t used, count;
        uint8_t color;
        if (pos >= len || !cfw_texture_rle_token(p + pos, len - pos, &used, &count, &color)) return;
        pos += used;
        if (pass) {
            if (count <= pass) { pass -= count; continue; }
            count -= pass; pass = 0;
        }
        while (count) {
            uint32_t take = w - col < count ? w - col : count;
            DMG_HOST_PIECE();
            if (color != 0u) {
                int32_t lo = x + (int32_t)col, hi = lo + (int32_t)take;
                if (lo < c->l) lo = c->l;
                if (hi > c->r) hi = c->r;
                if (lo < hi) { DMG_HOST_VISIT(hi - lo); damage_run_fill(row, lo, hi, lut[color]); }
            }
            col += take; count -= take;
            if (col == w) {                                       /* a row ends: the next one, or the end of the draw */
                col = 0; row += DMG_STRIDE;
                if (--rows == 0u || ++py >= c->b) return;
            }
        }
    }
}

#ifdef CFW_HOST
/* C4 F1, host only (the image does not carry it): C3's walk as it stood at 40100be (damage_effects.c 602-626, its record's
 * w, h and stream taken as arguments), and the door that runs both on every glyph draw (`glyphdiff 1`): the rows the
 * glyph can touch are saved, C3's walk draws, its rows are kept and the saved rows put back, the new walk draws, and any
 * byte that differs is counted. The final pixels are the new walk's; the visits C3's walk counted are taken back. */
static void damage_glyph_draw_c3(uint8_t *buf, const damage_clip *c, int32_t x, int32_t y, const uint8_t *p, uint32_t len,
                                 uint32_t w, uint32_t h, const uint8_t *lut) {
    uint32_t pos = 0, idx = 0, total = w * h;
    if (host_glyph_cut && len > host_glyph_cut) len = host_glyph_cut;
    while (idx < total) {
        uint32_t used, count;
        uint8_t color;
        if (pos >= len || !cfw_texture_rle_token(p + pos, len - pos, &used, &count, &color)) return;
        pos += used;
        while (count && idx < total) {
            uint32_t col = idx % w, take = w - col < count ? w - col : count;
            int32_t py = y + (int32_t)(idx / w);
            if (py >= c->b) return;
            if (color != 0u && py >= c->t && py < c->b) {
                int32_t lo = x + (int32_t)col > c->l ? x + (int32_t)col : c->l, hi = x + (int32_t)(col + take) < c->r ? x + (int32_t)(col + take) : c->r;
                if (lo < hi) { DMG_HOST_VISIT(hi - lo); damage_run_fill(buf + (uint32_t)py * DMG_STRIDE, lo, hi, lut[color]); }
            }
            idx += take; count -= take;
        }
    }
}
volatile uint32_t host_glyph_diff, host_glyph_diff_draws, host_glyph_diff_bad;
static uint8_t host_glyph_save[480u * DMG_STRIDE], host_glyph_old[480u * DMG_STRIDE];
static void host_glyph_draw_both(uint8_t *buf, const damage_clip *c, int32_t x, int32_t y, const uint8_t *p, uint32_t len,
                                 uint32_t w, uint32_t h, const uint8_t *lut) {
    int64_t r0 = y > c->t ? y : c->t, r1 = (int64_t)y + h < c->b ? (int64_t)y + h : c->b;
    if (r0 < 0) r0 = 0;
    if (r1 > 480) r1 = 480;
    uint32_t a = r0 < r1 ? (uint32_t)r0 * DMG_STRIDE : 0u, n = r0 < r1 ? (uint32_t)(r1 - r0) * DMG_STRIDE : 0u;
    uint32_t visits = host_visits;
    for (uint32_t i = 0; i < n; i++) host_glyph_save[i] = buf[a + i];
    damage_glyph_draw_c3(buf, c, x, y, p, len, w, h, lut);
    host_visits = visits;
    for (uint32_t i = 0; i < n; i++) { host_glyph_old[i] = buf[a + i]; buf[a + i] = host_glyph_save[i]; }
    damage_glyph_draw(buf, c, x, y, p, len, w, h, lut);
    uint32_t same = 1;
    for (uint32_t i = 0; i < n; i++) same &= buf[a + i] == host_glyph_old[i];
    host_glyph_diff_draws++;
    host_glyph_diff_bad += !same;
}
#define DMG_GLYPH_DRAW(...) (host_glyph_diff ? host_glyph_draw_both(__VA_ARGS__) : damage_glyph_draw(__VA_ARGS__))
#else
#define DMG_GLYPH_DRAW(...) damage_glyph_draw(__VA_ARGS__)
#endif

/* A v1 glyph record ([w u8][h u8][RLE]) and the `room` bytes from it to the read range's end */
static void damage_glyph_draw1(uint8_t *buf, const damage_clip *c, int32_t x, int32_t y, const uint8_t *rec, uint32_t room,
                               const uint8_t *lut) {
    if (room < 2u) return;
    DMG_GLYPH_DRAW(buf, c, x, y, rec + 2, room - 2u, rec[0], rec[1], lut);
}

/* code c's glyph record of the font at f4 (c not 0 or 32), and the bytes of the read range from it on */
static const uint8_t *damage_glyph_of(customCfwContext *ctx, const damage_instance *in, uint32_t f4, uint32_t c, uint32_t *room) {
    uint32_t g = rd16(ctx->texture_cache + f4 * 4u + 2u * (c - 32u)) * 4u;
    *room = in->first_hi > g ? in->first_hi - g : 0u;
    return ctx->texture_cache + g;
}

/* GLYPHS at local step t (e->j): CELLS — each cell in list order, its box filled by phase, then its code's glyph; RAIN —
 * each column's lit cells (box, then glyph clipped to its cell) and, with reveal 1 or 2, its cells above the trail from
 * the shadow or at the fill level. Everything clipped to the track's area; positions are offsets eased by e (§7.6). */
__attribute__((noinline)) static void damage_glyphs_paint(customCfwContext *ctx, damage_instance *in, uint8_t *buf, const uint8_t *shadow,
                                                          const damage_track *tr, uint32_t lens, const struct damage_eval_s *e) {
    const damage_seg *g = &e->g;
    const uint16_t *a = tr->area[lens];
    damage_clip c;
    c.l = a[0]; c.t = a[1]; c.r = (int32_t)a[0] + a[2]; c.b = (int32_t)a[1] + a[3];
    uint32_t t = e->j, seed = (uint32_t)g->h0 ^ ((g->opt & 0x80u) ? in->tag : 0u);
    int32_t E = damage_motion_E(ctx->texture_cache, g, t);
    int32_t X = g->x[lens] + damage_mul12(g->dx[lens], E), Y = g->y + damage_mul12(g->dy, E), lvl = e->lvl;
    uint8_t lut[16];
    if (g->kind == 0u) {
        const uint8_t *L = damage_glyphs_at(ctx, rd16(damage_glyphs_at(ctx, g->src) + 4u + 2u * g->aux0));
        const uint8_t *al = damage_glyphs_at(ctx, rd16(L + 2));
        uint32_t count = rd16(L), N = L[4], span = (uint32_t)g->steps - N;
        for (uint32_t ci = 0; ci < count; ci++) {
            const uint8_t *cl = L + 8u + 12u * ci;
            int32_t bx = X + (int16_t)rd16(cl), by = Y + (int16_t)rd16(cl + 2);
            uint32_t sc = 1u + damage_H2(seed, ci) % span, nw = cl[9], fill = cl[10], opt = cl[11];
            uint32_t code = t < sc ? cl[8] : t < sc + N ? al[1u + damage_H3(seed, ci, t) % al[0]] : nw;
            if (fill != 0xFFu && !(t >= sc + N && nw != 0u)) damage_motion_fill(buf, &c, bx, by, bx + cl[4], by + cl[5], (uint8_t)fill);
            if (code == 0u || code == 32u) continue;
            cfw_texture_make_lut((uint8_t)((opt & 0x20u) | (((opt & 15u) * (uint32_t)lvl) / 15u)), lut);
            uint32_t room;
            const uint8_t *gr = damage_glyph_of(ctx, in, rd16(cl + 6), code, &room);
            damage_glyph_draw1(buf, &c, bx, by, gr, room, lut);
        }
        return;
    }
    const uint8_t *r = damage_glyphs_at(ctx, g->src), *al = damage_glyphs_at(ctx, rd16(r + 6));
    uint32_t cols = r[0], trail = r[1], cw = r[2], ch = r[3], f4 = rd16(r + 4), reveal = r[10], flick = r[13];
    int32_t R = (int32_t)((a[3] + ch - 1u) / ch);
    for (uint32_t col = 0; col < cols; col++) {
        int32_t xc = c.l + X + (int32_t)(col * cw), oc = (int32_t)(damage_H2(seed, col) % ((uint32_t)r[12] + 1u));
        int32_t head = -oc + (damage_mul(R + oc + (int32_t)trail, E) >> 12);
        for (int32_t row = 0; row < R; row++) {
            int32_t yr = c.t + Y + row * (int32_t)ch;
            damage_clip cell = c;                                                       /* the cell's box inside the area */
            if (xc > cell.l) cell.l = xc;
            if (yr > cell.t) cell.t = yr;
            if (xc + (int32_t)cw < cell.r) cell.r = xc + (int32_t)cw;
            if (yr + (int32_t)ch < cell.b) cell.b = yr + (int32_t)ch;
            if (cell.l >= cell.r || cell.t >= cell.b) continue;
            if (row > head) continue;                                                   /* below the head: nothing */
            if (row <= head - (int32_t)trail) {                                         /* above the trail */
                if (reveal == 1u && shadow) damage_copy_rect(buf, shadow, cell.l, cell.t, cell.r, cell.b);
                else if (reveal == 2u) damage_motion_fill(buf, &cell, cell.l, cell.t, cell.r, cell.b, r[11]);
                continue;
            }
            uint32_t u = (uint32_t)(head - row);                                        /* a lit cell */
            uint32_t Lu = trail == 1u ? r[8] : (r[8] * (trail - 1u - u) + r[9] * u) / (trail - 1u);
            damage_motion_fill(buf, &cell, cell.l, cell.t, cell.r, cell.b, r[11]);
            uint32_t code = al[1u + damage_H3(seed, col, (uint32_t)row * 256u + t / flick) % al[0]];
            if (code == 32u) continue;
            cfw_texture_make_lut((uint8_t)((Lu * (uint32_t)lvl) / 15u), lut);
            uint32_t room;
            const uint8_t *gr = damage_glyph_of(ctx, in, f4, code, &room);
            damage_glyph_draw1(buf, &cell, xc, yr, gr, room, lut);
        }
    }
}

/* C4 F2X (§8.5): what the ROWS glyph of place `key` (κ = (i << 16) | j, i the band's index in the segment) shows at local
 * step t = e->j in its segment's role: 0 its code; 0x100 | alphabet[H3(seed, κ, t) mod n_alpha], the noise; 0x200 nothing.
 * One schedule a place, s = 1 + H2(seed, κ) mod (n - N) (the seed h0 mixed with the tag under opt bit 7, kind 0's), in two
 * halves split at h = s + ⌈N/2⌉: role 1 its code for t < s, the noise for s <= t < h, nothing after; role 2 nothing for
 * t < h, the noise for h <= t < s + N, its code after. A noise phase needs N >= 1, so the walk has read the alphabet. A
 * leaf of four arguments, not inlined: its frame sits beside the glyph writer's, not on the paint's (§8.8: ROWS' paint
 * frame no larger than kind 0's). */
__attribute__((noinline)) static uint32_t damage_rows_phase(customCfwContext *ctx, const damage_instance *in,
                                                            const struct damage_eval_s *e, uint32_t key) {
    const damage_seg *g = &e->g;
    uint32_t t = e->j, N = g->h1 & 0xFFu, seed = (uint32_t)g->h0 ^ ((g->opt & 0x80u) ? in->tag : 0u);
    uint32_t s = 1u + damage_H2(seed, key) % ((uint32_t)g->steps - N), h = s + ((N + 1u) >> 1);
    uint32_t out = (g->aux1 & 0x300u) == 0x100u;                                /* role 1, the leaving row; else role 2 */
    if (out ? t < s : t >= s + N) return 0u;                                    /* its code */
    if (out ? t >= h : t < h) return 0x200u;                                    /* nothing */
    const uint8_t *al = damage_glyphs_at(ctx, rd16(damage_glyphs_at(ctx, g->src) + 4));
    return 0x100u | al[1u + damage_H3(seed, key, t) % al[0]];
}

/* C4 F2 (§8.5): a glyph's box, [x, x + adv) x [top, top + h) filled with level 0 (not through the LUT), clipped to c. Not
 * inlined, for the same frame: the paint keeps one inlined fill (the FILL item's). */
__attribute__((noinline)) static void damage_rows_box(uint8_t *buf, const damage_clip *c, int32_t x, int32_t adv, int32_t top,
                                                      uint32_t h) {
    damage_motion_fill(buf, c, x, top, x + adv, top + (int32_t)h, 0);
}

/* C4 F1 (§8.5): ROWS at local step t (e->j) on this lens: rows i = 0..m - 1 in order, row i's origin (X(t), Y(t) + i·pitch)
 * (32-bit products); the cull — a row whose band [origin y + top, + h) does not meet the area's rows is skipped before any
 * other work; otherwise its items in record order, a RUN's glyphs in pen order (p_0 = x, p_k+1 = p_k + adv_k), each through
 * the two-stage LUT lut[s] = ⌊⌊s·L/15⌋·lvl(t)/15⌋ (a source 0 never drawn), a FILL writing ⌊L·lvl(t)/15⌋ over its rect,
 * everything clipped to the area. The walk found the table, every named record and every glyph and PIECE record well formed
 * and inside the cache; a write over any of them closes the instance first (§5.6): a step reads the table's header once and
 * each named row's entry and record header once. Not inlined: its frame sits beside kind 0's, not on it.
 * C4 F2X, the roles (Scramble): with role 1 or 2, the code at ordinal j of row i's record (i the band's index in the
 * segment, r_i - aux0, never the table row q; j over the record's RUN codes from 0, codes 0 and 32 counted) has the place
 * κ = (i << 16) | j, and `damage_rows_phase` gives what it shows at local step t: its code, the noise or nothing, role 1
 * the first half of the place's one schedule and role 2 the second (§8.5's table). The noise is drawn in the RUN's font,
 * at the glyph's pen, through the RUN's LUT; codes 0 and 32 draw nothing in every role. Role 1 draws no PIECE or FILL,
 * role 2 every one. `box` (opt bit 3, role 1 alone): a code other than 0 and 32 at the steps role 1 draws at its place
 * (t < h: its code or its half of the noise) with an advance above 0 gets [pen, pen + adv) x the row's band filled with
 * level 0 (not through the LUT, clipped) just before its glyph or its noise is drawn — by phase, so a noise code 32 keeps
 * it. */
__attribute__((noinline)) static void damage_rows_paint(customCfwContext *ctx, const damage_instance *in, uint8_t *buf,
                                                        const damage_track *tr, uint32_t lens, const struct damage_eval_s *e) {
    const damage_seg *g = &e->g;
    const uint16_t *a = tr->area[lens];
    damage_clip c;
    c.l = a[0]; c.t = a[1]; c.r = (int32_t)a[0] + a[2]; c.b = (int32_t)a[1] + a[3];
    int32_t E = damage_motion_E(ctx->texture_cache, g, e->j);
    int32_t X = g->x[lens] + damage_mul12(g->dx[lens], E), Y = g->y + damage_mul12(g->dy, E);
    uint32_t lvl = (uint32_t)e->lvl, m = g->aux1 & 63u, role = (g->aux1 >> 8) & 3u;
    const uint8_t *tb = damage_glyphs_at(ctx, g->src);
    uint32_t n = rd16(tb), ring = tb[6] & DMG_ROWS_RING, pitch = rd16(tb + 2);
    uint8_t lut[16];
    lut[0] = 0;
    for (uint32_t i = 0; i < m; i++) {
        int32_t q = damage_rows_q(g, i, n, ring);
        if (q < 0) continue;
        const uint8_t *rc = damage_glyphs_at(ctx, rd16(tb + DMG_ROWS_HEAD + 2u * (uint32_t)q));
        int32_t oy = (int32_t)((uint32_t)Y + i * (uint32_t)(int32_t)(int16_t)pitch), band = oy + (int8_t)rc[2];
        if (band >= c.b || band + (int32_t)rc[3] <= c.t) continue;                     /* the cull */
        DMG_HOST_ROW();
        uint32_t len = rd16(rc), j = 0;
        for (uint32_t p = 4u; p < len;) {
            const uint8_t *it = rc + p;
            uint32_t L = it[1] & 15u, room;
            if (it[0] != 1u && role == 1u) { p += it[0] == 2u ? 8u : 10u; continue; }   /* role 1: no PIECE, no FILL */
            if (it[0] == 3u) {                                                         /* FILL */
                int32_t fx = X + (int16_t)rd16(it + 2), fy = oy + (int16_t)rd16(it + 4);
                damage_motion_fill(buf, &c, fx, fy, fx + (int32_t)rd16(it + 6), fy + (int32_t)it[8], (uint8_t)((L * lvl) / 15u));
                p += 10u;
                continue;
            }
            for (uint32_t v = 1; v < 16u; v++) lut[v] = (uint8_t)(((v * L) / 15u) * lvl / 15u);
            int32_t ix = X + (int16_t)rd16(it + 4), iy = oy + (int16_t)rd16(it + 6);
            if (it[0] == 2u) {                                                         /* PIECE: a v2 record, u16 w and h */
                uint32_t r4 = rd16(it + 2) * 4u;
                const uint8_t *pr = ctx->texture_cache + r4;
                room = in->first_hi > r4 ? in->first_hi - r4 : 0u;
                if (room >= 4u) DMG_GLYPH_DRAW(buf, &c, ix, iy, pr + 4, room - 4u, rd16(pr), rd16(pr + 2), lut);
                p += 8u;
                continue;
            }
            uint32_t k = it[8], f4 = rd16(it + 2);                                     /* RUN: its glyphs in pen order */
            for (uint32_t u = 0; u < k; u++, j++) {
                uint32_t code = it[10u + 2u * u];
                int32_t adv = (int8_t)it[11u + 2u * u];
                if (code != 0u && code != 32u && role != 0u) {                         /* the roles' phases */
                    uint32_t ph = damage_rows_phase(ctx, in, e, (i << 16) | j);       /* the place: band i, ordinal j */
                    if ((g->opt & 0x08u) && ph < 0x200u && adv > 0) damage_rows_box(buf, &c, ix, adv, band, rc[3]);   /* `box` */
                    code = ph == 0u ? code : ph < 0x200u ? (ph & 0xFFu) : 0u;
                }
                if (code != 0u && code != 32u) {
                    const uint8_t *gr = damage_glyph_of(ctx, in, f4, code, &room);
                    damage_glyph_draw1(buf, &c, ix, iy, gr, room, lut);
                }
                ix += adv;
            }
            p += 10u + 2u * k;
        }
    }
}
