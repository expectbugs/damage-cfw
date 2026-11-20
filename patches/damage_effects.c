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
 * (the higher index wins). The vacate level is not passed through G. */
static __attribute__((noinline)) void damage_pieces_old(customCfwContext *ctx, uint8_t *fb, const damage_track *tr, uint32_t lens, const damage_mover *m,
                              uint32_t b, uint32_t k, uint32_t tag) {
    const damage_seg *g = &m->g;
    damage_grid G;
    damage_grid_of(tr, lens, g, tag, &G);
    const uint8_t *bt = damage_mover_G(ctx, m, b, k);
    uint8_t vac = (uint8_t)g->src, *rowbuf = ctx->eng_rowbuf, *done = ctx->eng_marks[0];   /* scratch (cfw_context.h) */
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
            for (int32_t q = 0; q < mb - mt; q++) {
                int32_t Y = pass == 0u ? mt + q : mb - 1 - q, S = Y - dY;
                if (S < bt0 || S >= bb) continue;                  /* its source left the area earlier: vacated below */
                uint8_t *d = fb + (uint32_t)Y * DMG_STRIDE;
                const uint8_t *src = fb + (uint32_t)S * DMG_STRIDE;
                for (uint32_t x = (uint32_t)G.l >> 1; x < ((uint32_t)ar + 1u) >> 1; x++) rowbuf[x] = src[x];
                damage_run_fill(d, G.l, ar, vac);
                for (uint32_t i = 0; i < G.gw; i++) {
                    damage_pieces_D(g, &G, lens, i, j, fK, jk, &Dxk, &Dyk);
                    damage_pieces_D(g, &G, lens, i, j, fB, jb, &Dxb, &Dyb);
                    int32_t x0 = damage_grid_x(&G, i), x1 = damage_grid_x(&G, i + 1u), dX = Dxk - Dxb;
                    int32_t lo = x0 + Dxk > G.l ? x0 + Dxk : G.l, hi = x1 + Dxk < ar ? x1 + Dxk : ar;   /* moved columns */
                    int32_t bl = x0 + Dxb > G.l ? x0 + Dxb : G.l, br = x1 + Dxb < ar ? x1 + Dxb : ar;   /* base columns */
                    if (lo < bl + dX) lo = bl + dX;
                    if (hi > br + dX) hi = br + dX;
                    if (lo < hi) damage_row_blit(d, rowbuf, lo, hi, -dX, bt, 0);
                }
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
static int damage_motion_track_in_place(customCfwContext *ctx, const damage_instance *in, const damage_track *tr) {
    if (in->version != 2u) return 0;
    for (uint32_t s = 0; s < tr->segs; s++) {
        const uint8_t *sp = damage_motion_segp(ctx, in, tr, s);
        if ((sp[0] == DMG_VERB_PIECES && sp[3] == DMG_SRC_RECORD) || sp[0] == DMG_VERB_SHRINK) return 1;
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
    if (g->w1 == 0u) return 0;
    if ((g->aux1 & 3u) != 1u && (g->dx[0] | g->dx[1] | g->dy) == 0) return 0;
    return 1;
}

/* §7.2's in-place track rules (12): WAITs and exactly one non-WAIT segment; the program's first track and its only
 * in-place track; no later track meeting its area while it moves pixels (one box over both lenses, as every meeting). */
static int damage_effects_track_ok(customCfwContext *ctx, const damage_instance *in, uint32_t t) {
    const damage_track *tr = &in->track[t];
    uint32_t movers = 0;
    for (uint32_t s = 0; s < tr->segs; s++) movers += damage_motion_segp(ctx, in, tr, s)[0] != DMG_VERB_WAIT;
    if (movers != 1u) return 0;                                                    /* exactly one non-WAIT segment */
    if (t != 0u) return 0;                                                         /* the first track */
    for (uint32_t u = 1; u < in->tracks; u++)
        if (damage_motion_track_in_place(ctx, in, &in->track[u])) return 0;       /* the only in-place track */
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
