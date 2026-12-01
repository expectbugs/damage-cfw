#pragma once
#include <stdint.h>
#include "cfw_context.h"                 /* customCfwContext (C2 F2: cfw_draw_flags takes the caller's) */

/* Per-frame list of updated rectangles (pixel coords), assembled on the stack of the
 * top-level image_worker and threaded through image_dispatch; present_shadow outlines
 * them in the display buffer when the debug overlay is on, to visualize update regions. */
#define CFW_RECT_MAX 16
typedef struct { uint16_t l, t, w, h; } cfw_rect;
typedef struct {
    uint32_t n;
    uint8_t direct_submitted;
    /* Damage v2 (damage_draw.c): the batch context. A clip (mode 20) the v2 draws, fills and
     * LUTs after it in the same batch honour, and the present hint (mode 24) the batch's
     * present carries. Both live here, on the worker's stack, so they end with the batch. */
    uint8_t clip_on;
    uint8_t hint_on;
    /* Damage C4 F3X (FIRMWARE.md §8.6): a top-level message accepted that draws nothing by its contract (a PULSE), so
     * the image worker gives the gate back without marking the panel stale; never set inside a batch */
    uint8_t draws_nothing;
    uint16_t clip_l, clip_t, clip_r, clip_b;   /* right and bottom exclusive */
    uint16_t hint_y0, hint_y1;                 /* rows, inclusive */
    cfw_rect r[CFW_RECT_MAX];
} cfw_rectlist;

static void rl_init(cfw_rectlist *rl);

static void cfw_dwt_enable(void);                 /* debug.c: the DWT unlock and enable (C2: also the input hook's) */
static void cfw_time_start(uint32_t *t);
static uint32_t cfw_time_end(const uint32_t *t);
static void rl_add(cfw_rectlist *rl, uint32_t l, uint32_t t, uint32_t w, uint32_t h);
static int cfw_diag(int has_fid, uint16_t fid);
static void cfw_draw_flags(customCfwContext *ctx, uint8_t *disp, uint32_t w, uint32_t h);   /* C2 F2: the caller's context */
