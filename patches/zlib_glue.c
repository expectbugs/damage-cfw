#include <stdint.h>
#include "cfw_context.h"
#include "rle.h"
#include "debug.h"

/*
 * zlib (DEFLATE) image support for the G2 CFW — multi-mode load wrapper.
 *
 * Replaces the one BMP-loader call FUN_0050164a(state, buf, len) in FUN_004ae69c.
 * Dispatch on the first byte of the reassembled image buffer:
 *
 *   'B' (0x42)  -> raw BMP: decode with our own fast 4bpp decoder (load_bmp_fast).
 *   3           -> [3][l/4][t/2][w/4][h/2][fid16][zlib(rle)]  bounding-box delta: composite a
 *                              tight-4bpp rectangle onto the persistent 640x480
 *                              shadow, then queue a direct physical-framebuffer
 *                              refresh. Box origin/size is quantized (left/width *4,
 *                              top/height *2). Needs a prior mode-6 keyframe.
 *   5           -> [5][...]    play a UI sound on the arm buzzer (no display change).
 *                              The G2 "speaker" is a PWM piezo buzzer — it can only
 *                              emit square-wave tones, not PCM/WAV — so this drives
 *                              the firmware's own buzzer driver instead of streaming
 *                              samples. Sub-dispatch on src[1]:
 *                                0 [0][type]            -> DRV_BuzzerPlayAfterQueue:
 *                                     play preset voice `type` (0..8) from the flash
 *                                     preset table (single beep / alarm / ringtone).
 *                                1 [1][note][oct][beat] -> DRV_BuzzerPlayNote: one
 *                                     tone. note 1..7, oct 0..3 (freq from the 28-
 *                                     entry note table), beat = duration in ~62ms
 *                                     units. Good for click/beep on tap/notification.
 *                                2 [2]                  -> stop/silence the buzzer.
 *                                3 [3][freqLo][freqHi][duty][msLo][msHi] -> raw tone:
 *                                     program the PWM to an ARBITRARY frequency
 *                                     (1..20000 Hz, 16-bit LE) at `duty` percent
 *                                     (0..100) for `ms` milliseconds (16-bit LE).
 *                                     Bypasses the 7-note x 4-octave lookup table
 *                                     entirely (that table is just a convenience);
 *                                     the hardware timer takes any Hz. Auto-stops
 *                                     by arming the buzzer's own osTimer with a
 *                                     null note list so the driver's timer callback
 *                                     shuts the PWM off after `ms`. Enables fine /
 *                                     microtonal pitch, chirps and pitch sweeps
 *                                     (send a run of these), and sub-62ms durations.
 *                              The preset/note/stop entries are self-contained fw
 *                              entries that queue into the buzzer's osTimer; the
 *                              raw-tone entry drives the low-level PWM start and
 *                              arms that same osTimer for auto-stop. None spin or
 *                              block here. Returns 0 (success).
 *   6           -> [6][zlib(rle)]  headerless 4bpp full frame: inflate + RLE-decode the
 *                              tightly packed 640x480 pixels into the persistent CFW
 *                              shadow (seeding it for mode-3 deltas), then queue a
 *                              direct physical-framebuffer refresh.
 *   7           -> [7][sub]    diagnostic control (no display change): 0 clears the
 *                              overlay flags, 1 hides the overlay, 2 shows it.
 *   8           -> [8][count][len16][submsg]...  multi-segment: apply each sub-message
 *                              to the shadow with the panel push DEFERRED, then present
 *                              once — an atomic multi-op update (e.g. scroll = rect-copy
 *                              + delta). Bounded to an uncompressed 4bpp BMP's size; no
 *                              nesting. Intended for shadow ops (modes 3/6/9).
 *   9           -> [9][srcrect][dstrect]  rect-copy inside the 4bpp shadow (full uint16
 *                              L/T/W/H each; same size; may overlap), then present.
 *                              Pairs with a delta (usually via mode 8) to scroll.
 *   10          -> [10][enabled] compass control (no display change): invokes the
 *                              firmware's own compass start/stop routines on the
 *                              right arm. Stock navigation notifications carry the
 *                              resulting heading/calibration events back to the phone.
 *   11          -> [11] cleanup the custom-app session before disconnect: release
 *                              leases/direct-framebuffer ownership, stop and delete
 *                              CFW timers, stop custom buzzer/compass activity, release
 *                              queued snapshot ranges, and restore stock behavior. The
 *                              singleton CFW context and sticky allocation flag remain.
 *   12          -> [12][offset16][length16][data]... update the lazily allocated,
 *                              zero-initialized 64 KiB phone-owned texture cache.
 *                              Every entry is validated before any bytes are written.
 *   13          -> [13][offset16][x16][y16][options8] draw a cached image. At offset:
 *                              [width8][height8][4bpp RLE], decoded directly into
 *                              the full-panel shadow with clipping.
 *   14          -> [14][font-offset16][x16][y16][options8][strlen8][string]
 *                              draw cached glyphs. Options contains a low-nibble
 *                              top color plus transparency (bit 4) and inverse (bit 5).
 *                              The font is a 96-entry uint16 image-offset table for
 *                              characters 32..127. Bytes 1..31 adjust x by -10..20;
 *                              each glyph advances x by its cached image width.
 *   15          -> [15][x16][y16][options8][strlen8][UTF-8 string] draw with the
 *                              stock background 20 px font chain and its default
 *                              pair kerning. Bytes 1..31 adjust x by -10..20 as in
 *                              mode 14; options and clipping also match mode 14.
 *   16          -> [16][sub][...] the Damage self-test (damage_ext.c): drawing messages
 *                              against a scratch shadow, nothing presented.
 *   17..24      -> the Damage drawing contract v2 (damage_draw.c; Damage FIRMWARE.md §4):
 *                              17 image draw · 18 string draw over a 224-entry table · 19 cache
 *                              write with 4-byte-unit offsets · 20 clip (in a batch) · 21 fill ·
 *                              22 LUT over a rect · 23 save-under · 24 present hint (in a batch).
 *                              Off until the phone arms flag bit 2 (DRAW2) for the session.
 *   25..27      -> C1's deflated cache write (damage_draw.c), C1's motion control (damage_motion.c),
 *                              C2's lists and bindings (damage_input.c).
 *   28          -> C2's scaled draw (damage_draw.c; Damage FIRMWARE.md §6.6): mode 17 drawn H rows tall.
 *   anything else / too short  -> load_bmp_fast (rejects cleanly if not a BMP).
 *
 * Every refusal on this lane (v1 modes included) records its mode byte and a reason in the
 * Damage telemetry record (damage_refuse, fields 23-25): the ack precedes the decode, so a
 * refusal would otherwise be silent to the phone.
 *
 * The HIGH BIT of the mode byte is a "lenses differ" flag; most modes ignore it. For
 * mode 3 it carries two boxes (left then right, same size) sharing one zlib payload —
 * a stereo shift without duplicating pixels; each lens draws at its own box. For mode 9
 * it carries two rect-sets (left then right); each lens uses its own.
 *
 * Custom modes 3/6/8/9/13/14/15 operate on the full 640x480 physical image. The EvenHub
 * container remains 576x288 and supplies two 165888-byte allocations: its display
 * buffer A holds the 153600-byte packed-4bpp shadow. Completed compressed messages
 * are packed into the unused tail of reconstruction buffer B until the deferred
 * consumer runs, avoiding a separate heap allocation per in-flight frame. Direct
 * mode does not otherwise use A, so this separation reaches the full panel without
 * another large allocation.
 *
 * RLE (modes 3 and 6 only): those two modes do not deflate the packed 4bpp bytes
 * directly — the pixels are first run-length encoded and the RLE STREAM is what gets
 * deflated, so the on-wire payload is zlib(rle(pixels)) and the firmware inflates then
 * RLE-decodes. RLE runs over the pixel NIBBLES of the tightly packed rows in wire
 * order (high nibble = left pixel), including the pad nibble that ends each row when
 * the width is odd — i.e. exactly the byte buffer that used to be deflated, read as
 * 2*len nibbles. One token is:
 *
 *   [cnt4|color4]                       cnt 1..15   (1 byte)
 *   [0|color4][cnt8]                    cnt 1..255  (2 bytes)
 *   [0|color4][0][cntLo][cntHi]         cnt 1..65535, little-endian (4 bytes)
 *
 * The low nibble is always the 4bpp color; the high nibble is the repeat count, and 0
 * escapes to the wider forms. 65535 is the longest single run — an encoder splits
 * anything longer into consecutive tokens. A run may cross row boundaries. Decoding is
 * streamed straight out of inflate through a small stack chunk (no scratch allocation,
 * tokens may straddle chunk boundaries), and same-color pixel pairs are written as
 * whole bytes (color*0x11) rather than nibble at a time. A stream that decodes to
 * anything other than exactly rows*rowbytes*2 nibbles is rejected and the previous
 * frame is left on screen.
 *
 * Every invocation (any mode) first kicks the EvenHub keepalive: stock firmware
 * resets the ticks-since-heartbeat counter only on the sid-0x0c heartbeat msg, so
 * a client streaming image updates to maximize throughput would otherwise trip the
 * "Connection lost" teardown. See FW_KEEPALIVE_RESET at the top of load_image_z.
 *
 * BMP handling (mode 'B') does NOT use the stock loader FUN_0050164a: that
 * decoder runs two non-inlined function calls PER PIXEL (palette pack + luminance
 * blend) plus a whole-buffer CRC, which costs more CPU than the airtime it saves.
 * load_bmp_fast instead does a direct 4bpp-nibble -> 8bpp (nibble*17) expand,
 * ignoring the palette (the sender only ever uses the standard gray ramp). The
 * stock loader is kept only as a fallback for non-4bpp or mismatched-size BMPs.
 *
 * Raw BMP remains on the legacy LVGL path for backwards compatibility. Custom
 * shadow modes bypass LVGL and the stock 576x288-to-640x480 copy: they serialize
 * with the stock display semaphore, and display_copy_hook copies packed 4bpp
 * directly into the physical framebuffer before the normal panel refresh.
 *
 * Self-contained: no external symbols, no writable globals. Firmware entry points
 * are called by absolute constant address (movw/movt + blx, no relocation).
 * Addresses of OUR OWN functions (the z_stream zalloc/zfree pair, the seq_tick
 * osTimer callback) are taken with plain `&fn`: under -fropi clang materializes an
 * intra-CU function address PC-relatively (movw/movt of a resolved constant +
 * `add rX, pc`, Thumb bit included) with no relocation at all, so it needs no load
 * address at build time and stays correct wherever the blob is placed.
 */

typedef int (*inflateInit2_fn)(void *strm, int windowBits, const char *ver, int ssize);
typedef int (*inflate_fn)(void *strm, int flush);
typedef int (*inflateEnd_fn)(void *strm);
typedef int (*loadbmp_fn)(void *state, void *bmp, uint32_t len);
typedef void (*cacheflush_fn)(void *desc);          /* desc = uint32[2]{ptr,size} */
typedef void (*lv_set_src_fn)(uint32_t obj, void *desc);
typedef void (*lv_invalidate_fn)(uint32_t obj);
typedef uint32_t (*lens_side_fn)(void);             /* 2 = LEFT lens, 1 = RIGHT lens */
typedef void (*buzz_preset_fn)(uint32_t type);      /* DRV_BuzzerPlayAfterQueue */
typedef void (*buzz_note_fn)(uint32_t note, uint32_t tone, uint32_t beat); /* DRV_BuzzerPlayNote */
typedef void (*buzz_reset_fn)(void);                /* buzzer stop/reset */
typedef void (*buzz_raw_fn)(uint32_t freq, uint32_t duty);   /* reset+power+PWM(freq,duty) */
typedef int  (*timer_start_fn)(uint32_t handle, uint32_t ms); /* osTimer start (one-shot) */
typedef uint32_t (*timer_new_fn)(void *cb, uint32_t type, void *arg, void *attr); /* osTimerNew-> handle */
typedef int  (*timer_stop_fn)(uint32_t handle);     /* osTimer stop */
typedef int  (*timer_delete_fn)(uint32_t handle);   /* osTimer delete */
typedef void (*app_start_fn)(unsigned app_id, void *arg, unsigned arg_len, void *cb);
typedef void (*keepalive_reset_fn)(void);           /* zero the EvenHub keepalive counter */
typedef uint8_t *(*lookup_fn)(uint32_t container_id); /* container id -> spec-list node (or 0) */
typedef int  (*complete_emit_fn)(uint32_t id, void *hdr, int kind, uint32_t p4); /* completion emit */
typedef void (*display_gate_fn)(void);               /* display semaphore take/give */
typedef int  (*display_queue_fn)(uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t);
typedef void (*display_copy_fn)(void);               /* stock 576x288 -> 640x480 packed copy */
typedef int (*compass_control_fn)(void);              /* stock Start/StopIMUCompassFunc */
typedef int (*display_event_forward_fn)(uint32_t, uint32_t, void *); /* display event -> active UI */
typedef int (*compass_notify_fn)(uint32_t);           /* stock sid-0x08 compass notifier */

/* firmware entry points (Thumb bit set for blx via constant pointer) */
#define FW_INIT2   ((inflateInit2_fn)0x005beac3U)   /* FUN_005beac2 inflateInit2_ */
#define FW_INFLATE ((inflate_fn)0x005beb91U)        /* FUN_005beb90 inflate */
#define FW_END     ((inflateEnd_fn)0x005bea87U)     /* FUN_005bea86 inflateEnd */
#define FW_LOADBMP ((loadbmp_fn)0x004dc5afU)        /* FUN_004dc5ae set_image_data / BMP decoder */
#define FW_FLUSH   ((cacheflush_fn)0x0047510fU)     /* FUN_0047510e dcache clean range */
#define FW_SETSRC  ((lv_set_src_fn)0x00498681U)     /* FUN_00498680 lv_image_set_src */
#define FW_INVAL   ((lv_invalidate_fn)0x00440657U)  /* FUN_00440656 lv_obj_invalidate */
#define FW_SIDE    ((lens_side_fn)0x0045a569U)       /* FUN_0045a568 -> 2=left, 1=right */
#define FW_BUZZ_PRESET ((buzz_preset_fn)0x00502b5bU) /* FUN_00502b5a DRV_BuzzerPlayAfterQueue(type 0..8) */
#define FW_BUZZ_NOTE   ((buzz_note_fn)0x00502bf9U)   /* FUN_00502bf8 DRV_BuzzerPlayNote(note,tone,beat) */
#define FW_BUZZ_RESET  ((buzz_reset_fn)0x00502ac5U)  /* FUN_00502ac4 buzzer stop/reset */
#define FW_BUZZ_RAW    ((buzz_raw_fn)0x00502c89U)     /* FUN_00502c88 reset+power+PWM(freq,duty) */
#define FW_TIMER_START ((timer_start_fn)0x00449499U)  /* FUN_00449498 osTimerStart(handle,ms) */
#define FW_TIMER_NEW   ((timer_new_fn)0x004493b1U)    /* FUN_004493b0 osTimerNew(cb,type,arg,attr) */
#define FW_TIMER_STOP  ((timer_stop_fn)0x004494d9U)   /* FUN_004494d8 osTimerStop(handle) */
#define FW_TIMER_DELETE ((timer_delete_fn)0x0044953fU) /* FUN_0044953e osTimerDelete(handle) */
#define FW_APP_START ((app_start_fn)0x00464b2fU)       /* FUN_00464b2e REQUEST_DISPLAY_START_UP */
#define FW_KEEPALIVE_RESET ((keepalive_reset_fn)0x004e0cbbU) /* FUN_004e0cba: EvenHub keepalive
                                                     * counter (@0x200745ac) = 0. This is the exact
                                                     * leaf the stock sid-0x0c heartbeat handler in
                                                     * the EvenHub UI event handler calls; it takes no args and reads
                                                     * the counter pointer from its own literal pool. */
#define FW_LOOKUP        ((lookup_fn)0x004e0ccfU)    /* FUN_004e0cce(id) -> spec node; state=*(node+0x10) */
#define FW_COMPLETE_EMIT ((complete_emit_fn)0x004da383U) /* FUN_004da382: stock image-complete emitter */
#define FW_DISPLAY_WAIT   ((display_gate_fn)0x0047381fU)  /* FUN_0047381e: take display semaphore */
#define FW_DISPLAY_SIGNAL ((display_gate_fn)0x0047386bU)  /* FUN_0047386a: give display semaphore */
#define FW_DISPLAY_QUEUE  ((display_queue_fn)0x00474067U) /* FUN_00474066: queue type-3 refresh */
#define FW_DISPLAY_COPY   ((display_copy_fn)0x0046ca15U)  /* FUN_0046ca14: stock packed-buffer copy */
#define FW_COMPASS_START  ((compass_control_fn)0x005455e5U) /* FUN_005455e4 StartIMUCompassFunc */
#define FW_COMPASS_STOP   ((compass_control_fn)0x0054566dU) /* FUN_0054566c StopIMUCompassFunc */
#define FW_DISPLAY_EVENT_FORWARD ((display_event_forward_fn)0x0045f8fdU) /* FUN_0045f8fc */
#define FW_COMPASS_NOTIFY ((compass_notify_fn)0x0058705dU) /* FUN_0058705c navigation_notify_compass_changed_cmd */
#define FW_DISPLAY_FB     (*(uint8_t * volatile *)0x200007b8U) /* stock copier's 640x480 destination */
#define BUZZ_TIMER_ADDR 0x20074504U                   /* RAM: buzzer osTimer handle (buzzer osTimer handle global) */
#define ZLIB_VER   ((const char *)0x0078d654U)      /* "1.1.4" */

#define PANEL_W 640u
#define PANEL_H 480u
#define PANEL_STRIDE (PANEL_W / 2u)
#define PANEL_BYTES (PANEL_STRIDE * PANEL_H)
#define IMAGE_W PANEL_W
#define IMAGE_H PANEL_H
#define IMAGE_STRIDE (IMAGE_W / 2u)
#define IMAGE_BYTES (IMAGE_STRIDE * IMAGE_H)
#define IMAGE_X 0u
#define IMAGE_Y 0u

/* z_stream (zlib 1.1.4, sizeof = 0x38) field offsets */
#define ZS_NEXT_IN   0x00
#define ZS_AVAIL_IN  0x04
#define ZS_NEXT_OUT  0x0c
#define ZS_AVAIL_OUT 0x10
#define ZS_TOTAL_OUT 0x14
#define ZS_ZALLOC    0x20
#define ZS_ZFREE     0x24
#define ZS_OPAQUE    0x28
#define ZS_SIZE      0x38

#define RLE_CHUNK 256   /* mode-3/6 inflate scratch feeding the RLE decoder (stack) */

void *zwrap_alloc(void *opaque, uint32_t items, uint32_t size) {
    (void)opaque;
    return cfw_heap13_malloc(items * size);
}

void zwrap_free(void *opaque, void *ptr) {
    (void)opaque;
    cfw_heap13_free(ptr);
}

/* Buzzer tone-sequence timer callback (mode-5 kind 4). Plays seq_steps[cursor],
 * advances the cursor, and re-arms this timer for that step's ms; after the final
 * step's ms elapses it powers the PWM off and goes idle. `arg` is the singleton
 * context (passed as the osTimer argument at creation). Runs in the RTOS timer
 * thread — the only shared state is the singleton, guarded by magic + bounds.
 * Non-static (external linkage) so -O2 keeps it despite having no direct caller —
 * osTimerNew only ever receives it as a fn-ptr value. */
void seq_tick(void *arg) {
    customCfwContext *ctx = (customCfwContext *)arg;
    if (ctx == 0 || ctx->magic != CFW_CTX_MAGIC) return;
    uint32_t c = ctx->seq_cursor;
    if (c >= ctx->seq_count) {           /* final step's ms elapsed -> sequence done */
        ctx->seq_count = 0;
        FW_BUZZ_RESET();                 /* PWM off */
        return;
    }
    const uint8_t *s = &ctx->seq_steps[c * 5];
    uint32_t freq = (uint32_t)s[0] | ((uint32_t)s[1] << 8);
    uint32_t duty = s[2];
    uint32_t ms   = (uint32_t)s[3] | ((uint32_t)s[4] << 8);
    if (freq < 1) freq = 1;
    if (freq > 20000) freq = 20000;
    if (duty > 100) duty = 100;
    if (ms < 1) ms = 1;
    ctx->seq_cursor = (uint8_t)(c + 1);
    if (duty == 0) FW_BUZZ_RESET();      /* duty 0 = rest: silent for ms */
    else FW_BUZZ_RAW(freq, duty);        /* start this tone */
    if (ctx->seq_timer) FW_TIMER_START(ctx->seq_timer, ms);
}

static void push_display(uint8_t *state, uint8_t *disp, uint32_t w, uint32_t h);
static void unpack4bpp(uint8_t *dst, uint32_t dst_stride, const uint8_t *pix, uint32_t w, uint32_t h, uint32_t src_stride, int bottom_up);
static int load_bmp_fast(uint8_t *state, const uint8_t *bmp, uint32_t len);
static uint8_t *cfw_shadow_buffer(uint8_t *state);
static void cfw_snap_clear(cfw_snap *snap);
static int is_shadow_message(const uint8_t *src, uint32_t srclen);
static int cfw_cleanup_session(void);
static void mic_cleanup_session(void);   /* mic_control.c (same TU): mic hw + lease teardown */

static int inflate_rle(uint8_t *strm, uint8_t *base, uint32_t stride, uint32_t rowbytes, uint32_t rows);

/* What a mode-8 batch's sub-message may carry (Damage FIRMWARE.md §4; mode 26, C1: §5.5 allows it
 * alone or in a batch; mode 27, C2: §6.3 likewise; mode 28, C2: §6.6, a self-test step's too). Checked where
 * the message is accepted AND again on the byte that dispatches. Mode 25 (the deflated cache write) is the top
 * level's only, as 19 is (§5.9). */
static int damage_submode_ok(unsigned mode) {
    return mode == 3u || mode == 6u || mode == 9u ||
           mode == 13u || mode == 14u || mode == 15u ||
           (mode >= 17u && mode <= 24u && mode != 19u) || mode == 26u || mode == 27u || mode == 28u;
}
/* What a self-test step may carry besides a batch (Damage FIRMWARE.md §3): a batch's list without
 * mode 26 — a motion program in a step is refused (8, §5.5): a step presents nothing — nor mode 27
 * (C2, §6.3: refused 8 at the step's top level or in a batch the step carries). A separate
 * list since C1: the step check used the batch's, and 26 joined the batch's. Used by both of the
 * step's checks (image_dispatch below, damage_ext.c damage_self_test). */
static int damage_step_mode_ok(unsigned mode) {
    return damage_submode_ok(mode) && mode != 26u && mode != 27u;
}
static void present_shadow(uint8_t *state, uint32_t w, uint32_t h, cfw_rectlist *rl);
static int image_dispatch(uint8_t *state, const uint8_t *src, uint32_t srclen, int present, cfw_rectlist *rl);


/* True for top-level messages that need exclusive ownership of the stock display
 * gate. Mode 8 mutates/presents the custom shadow; mode 11 uses the gate as a
 * barrier so no direct-framebuffer job can still reference session-owned state. */
static int is_shadow_message(const uint8_t *src, uint32_t srclen) {
    if (src == 0 || srclen == 0) return 0;
    uint8_t mode = src[0] & 0x7fu;
    return mode == 3 || mode == 6 || mode == 8 || mode == 9 || mode == 11 ||
           mode == 13 || mode == 14 || mode == 15 ||
           mode == 17 || mode == 18 || mode == 21 || mode == 22 || mode == 23 ||   /* Damage v2 (damage_draw.c) */
           mode == 26 ||                                  /* Damage C1, motion (damage_motion.c): takes the gate, §5.5 */
           mode == 28;                                    /* Damage C2, the scaled draw: gated as 17 (§6.6) */
}

/* The image worker: static, called from image_deferred (the deferred consumer, which
 * runs on BOTH lenses via the cross-lens-synchronized completion message). NOTE: image
 * handling lives here / in the deferred path on purpose — the sync-completion path
 * (image_complete) runs on only the RECEIVING lens, so doing the work there leaves the
 * other lens blank. image_worker kicks the keepalive once per top-level message, then
 * defers to image_dispatch (which recurses for multi-segment messages). */
static int image_worker(void *state_, uint8_t *src, uint32_t srclen) {
    /* An inbound image message proves the phone is still connected, so kick the
     * EvenHub keepalive back to life exactly as the stock heartbeat handler does.
     * Stock firmware resets the ticks-since-last-heartbeat counter (@0x200745ac)
     * ONLY on the sid-0x0c heartbeat message; the periodic evenhub_ui_event_handler
     * (FUN_00506460, param_1==4) increments it every tick and, once it passes 899,
     * fires FUN_004fee62(0,0) -> "DISPLAY_AUTO_REFLASH heartbeat timeout" -> the
     * "Connection lost" context teardown. A client streaming image updates to
     * maximize throughput would otherwise have to interleave heartbeats to avoid
     * that teardown; resetting here lets a steady image stream keep the context
     * alive on its own. Placed before any dispatch so every mode (image, delta,
     * stereo, sound, BMP) counts as liveness. Runs on the same evenhub task that
     * owns the counter, so no locking is needed. */
    FW_KEEPALIVE_RESET();

    /* Time this whole message. The display-task overlay can run before this worker
     * stores the new value, so its worker duration may lag by one update. */
    cfw_rectlist rl;                               /* per-frame updated-rect list and batch context (stack) */
    rl_init(&rl);

    /* Shadow updates bypass LVGL, but still use the stock display task to refresh
     * the panel. Take its gate before touching the shared shadow and leave it held
     * through the queued refresh; the stock task signals it after display_copy_hook.
     * This prevents the next pipelined delta from changing the shadow while the hook
     * is copying it. Non-image control messages never take the gate. */
    customCfwContext *ctx = getCustomCfwContext();
    int gated = is_shadow_message(src, srclen);
    if (gated) {
        if (ctx == 0) return -1;
        FW_DISPLAY_WAIT();
        if (ctx->direct_pending) {
            /* The gate came free with the previous frame still pending (the wait ended early):
             * the message is dropped whole and nothing of it reaches the shadow. Recorded, so
             * the phone sees it — the ack went out before the decode (Damage FIRMWARE.md §4). */
            damage_refuse(src, DMG_REF_BUSY);
            if ((src[0] & 0x7fu) == 26u) {           /* a motion message refused: its notify (outcome 2, C1) */
                damage_motion_refused(ctx, src, srclen);
                damage_motion_send_ui(ctx);
            }
            return -1;                               /* caller does not own gate */
        }
    }

    uint32_t t;
    cfw_time_start(&t);
    int r = image_dispatch((uint8_t *)state_, src, srclen, 1, &rl);
    uint32_t us = cfw_time_end(&t);

    if (gated && !rl.direct_submitted) {
        /* Nothing was queued for the display task, so whatever this message changed in the
         * shadow — a batch refused part-way, a queue call that failed — is not on the panel.
         * The next hinted present (mode 24) would send only its own rows and leave those
         * changes off the panel, so the panel counts as stale until a full refresh sends the
         * whole frame again (2026-09-15, second review). Damage C4 F3X: an accepted top-level
         * PULSE changed nothing in the shadow and asks for no present (§8.6), so the mark stays
         * as it was and the next present's hint stands; a refused one is marked as every
         * refused gated message is. */
        if (!rl.draws_nothing) ctx->dmg_panel_stale = 1;
        FW_DISPLAY_SIGNAL();
    }
    if (ctx) ctx->last_worker_us = us;
    /* Damage C1: the motion notifies this message captured (closes of drawing instances, a refusal), now
     * that the present is queued or the gate given back and the engine word is down (C1-decisions A.2) */
    if (ctx && (ctx->eng_ui_mask || ctx->eng_commit_mask)) damage_motion_send_ui(ctx);   /* C2: and COMMIT's bodies */
    return r;
}

/* Dispatch one message. `present`=1 means push the result to the panel now; a
 * multi-segment message (mode 8) dispatches each sub-message with present=0 (so they
 * only mutate the shadow) and then presents once, giving an atomic multi-op update
 * (e.g. scroll = rect-copy + delta). The high bit of the mode byte is the "lenses
 * differ" flag; most modes ignore it. */
static int image_dispatch(uint8_t *state, const uint8_t *src, uint32_t srclen, int present, cfw_rectlist *rl) {
    if (src == 0 || srclen < 1) return load_bmp_fast(state, src, srclen);

    int lenses_differ = src[0] & 0x80;             /* high bit: per-lens variant */
    uint8_t mode = src[0] & 0x7f;

    /* The mode byte the caller's allow-list approved is not necessarily this one: the message
     * sits in the receiver's buffer and a later message can reach it, which is why modes 12 and
     * 19 re-read their entry headers inside their write loops (2026-09-15, the second and third
     * reviews). A batch's sub-message and a self-test step are approved the same way, so both
     * lists are applied again HERE, to the byte that dispatches (2026-09-16 review). In the
     * quiet case the byte is the same and the caller has already refused, so no record moves. */
    if (!present && !damage_submode_ok(mode)) { damage_refuse(src, DMG_REF_MODE); return -1; }
    {
        customCfwContext *sctx = peekCustomCfwContext();
        if (sctx && sctx->dmg_st_active &&
            !(damage_step_mode_ok(mode) || (present && mode == 8u))) {
            /* a step may carry only what FIRMWARE.md §3 lists; mode 16 nested inside itself
             * would clear the running step's mark, mode 11 would free the session's cache and
             * slots, and a cache write would reach the LIVE cache from a step */
            damage_refuse(src, DMG_REF_MODE);
            if (mode == 26u) damage_motion_refused(sctx, src, srclen);   /* a motion message's refusal: its notify */
            return -1;
        }
    }
    if (mode == 0x42) return load_bmp_fast(state, src, srclen);       /* raw BMP */

    if (mode == 5) {
        /* play a UI sound on the buzzer; no display change. [5][kind][args...].
         * kinds 0-3 use firmware entry points that copy their args into fw-owned
         * storage (preset table is flash; PlayNote copies into an 8-byte scratch;
         * raw uses a one-shot on the buzzer's own timer), so the recon buffer is
         * free to be reused immediately. kind 4 (tone sequence) steps through our
         * own osTimer whose callback (seq_tick) reads the sequence out of the
         * persistent CFW context. */
        uint8_t kind = (srclen >= 2) ? src[1] : 0xffu;
        customCfwContext *ctx = getCustomCfwContext();

        /* Any new sound supersedes an in-flight tone sequence — otherwise seq_tick
         * would keep reprogramming the PWM underneath it. Stop our sequencer first
         * (same handler thread; mirrors the firmware's stop-before-restart order). */
        if (ctx && ctx->seq_count) {
            if (ctx->seq_timer) FW_TIMER_STOP(ctx->seq_timer);
            ctx->seq_count = 0;
        }

        if (kind == 0 && srclen >= 3) {                 /* preset 0..8 */
            if (src[2] <= 8) FW_BUZZ_PRESET(src[2]);
        } else if (kind == 1 && srclen >= 5) {          /* single tone */
            uint8_t note = src[2], oct = src[3], beat = src[4];
            /* note 1..7 x oct 0..3 keeps the freq-table index in [0,27] so the
             * driver's `1000000 / (0xffff - table[idx])` can never divide by 0 */
            if (note >= 1 && note <= 7 && oct <= 3 && beat != 0)
                FW_BUZZ_NOTE(note, oct, beat);
        } else if (kind == 2) {                         /* stop / silence */
            FW_BUZZ_RESET();
        } else if (kind == 3 && srclen >= 7) {          /* raw tone: freq/duty/ms */
            uint32_t freq = (uint32_t)src[2] | ((uint32_t)src[3] << 8);
            uint32_t duty = src[4];
            uint32_t ms   = (uint32_t)src[5] | ((uint32_t)src[6] << 8);
            if (freq < 1) freq = 1;                     /* freq 0 -> bad PWM period */
            if (freq > 20000) freq = 20000;             /* hw range per AT^BUZZER */
            if (duty > 100) duty = 100;                 /* duty is a 0..100 percent */
            if (ms < 1) ms = 1;
            FW_BUZZ_RAW(freq, duty);                    /* reset+power+PWM; note list now null */
            uint32_t h = *(volatile uint32_t *)BUZZ_TIMER_ADDR;
            if (h) FW_TIMER_START(h, ms);               /* callback stops PWM after ms */
        } else if (kind == 4 && srclen >= 3 && ctx) {   /* tone sequence */
            /* [4][nSteps][ (freqLo,freqHi,duty,msLo,msHi) x nSteps ]. Copy the steps
             * into the persistent context, create our one-shot osTimer once (arg =
             * ctx, so seq_tick can find the state), and kick it — seq_tick plays
             * step 0 and chains the rest, auto-stopping after the last step's ms. */
            uint32_t avail = (srclen - 3) / 5;
            uint32_t n = src[2];
            if (n > avail) n = avail;
            if (n > CFW_SEQ_MAX) n = CFW_SEQ_MAX;
            for (uint32_t i = 0; i < n * 5; i++) ctx->seq_steps[i] = src[3 + i];
            ctx->seq_count = (uint8_t)n;
            ctx->seq_cursor = 0;
            if (n) {
                if (ctx->seq_timer == 0)
                    ctx->seq_timer = FW_TIMER_NEW((void *)&seq_tick, 0, ctx, 0);
                if (ctx->seq_timer) FW_TIMER_START(ctx->seq_timer, 1); /* kick: seq_tick runs step 0 */
                else { ctx->seq_count = 0; FW_BUZZ_RESET(); }          /* timer create failed */
            }
        }
        return 0;
    }

    if (mode == 7) {
        /* Diagnostic control (no display change). [7][sub]:
         *   0 -> clear the sticky flags and frame-order tracking (use between tests)
         *   1 -> hide the flag overlay      2 -> show the flag overlay
         * Runs on both lenses via the normal snapshot/deferred path, so it clears/toggles
         * both eyes. */
        customCfwContext *ctx = getCustomCfwContext();
        uint8_t sub = (srclen >= 2) ? src[1] : 0xffu;
        if (ctx) {
            if (sub == 0) {
                ctx->f_reorder = ctx->f_skip = ctx->f_dup = ctx->f_snap_of = 0;
                cfw_alloc_diag_clear();
                ctx->diag_seen = ctx->fid_resync = 0;
                ctx->last_fid = ctx->high_fid = 0;
                for (uint32_t i = 0; i < CFW_FID_RING; i++) ctx->recent_fids[i] = 0xffff;
                ctx->recent_pos = 0;
                damage_clear_refusal(ctx);                 /* Damage fields 23-25 (damage_draw.c) */
                ctx->dmg_reply_dropped = 0;                /* Damage field 11 bit 5 (damage_ext.c, C1) */
            } else if (sub == 1) {
                ctx->diag_hide = 1;
            } else if (sub == 2) {
                ctx->diag_hide = 0;
            }
        }
        return 0;
    }

    if (mode == 10) {
        /* Compass control (no display change): [10][0] stops, [10][1] starts.
         * The stock compass implementation owns the sensor setup, calibration,
         * sampling, and heading computation. Heading events normally reach the
         * sid-0x08 notifier only through Navigation's UI handler; mode 10 also
         * enables compass_event_forward(), which taps the earlier global display
         * event so Faceclaw does not need the stock Navigation app in foreground.
         * This deferred image handler runs on both lenses, but the stock firmware
         * logs that the left arm cannot open the IMU, so invoke it only on right. */
        if (srclen < 2) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
        customCfwContext *ctx = getCustomCfwContext();
        if (ctx == 0) return -1;
        if (src[1] == 0) {
            ctx->compass_forward = 0;
            return FW_SIDE() == 1 ? FW_COMPASS_STOP() : 0;
        }
        if (src[1] == 1) {
            ctx->compass_forward = 1;
            if (FW_SIDE() == 1) {
                int r = FW_COMPASS_START();
                if (r != 0) ctx->compass_forward = 0;
                return r;
            }
            return 0;
        }
        damage_refuse(src, DMG_REF_VALUE);
        return -1;
    }

    if (mode == 11) {
        /* Custom-session cleanup. image_worker owns the display gate here, so a
         * prior direct refresh has completed and the pointers below cannot still
         * be in use by display_copy_hook. Extra bytes are reserved and ignored. */
        return cfw_cleanup_session();
    }

    if (mode == 12) {
        /* Cache update is not a shadow mutation and therefore does not hold the
         * display gate. The helper validates the entire entry list first. */
        return cfw_texture_cache_update(src + 1, srclen - 1);
    }

    if (mode == 16) {
        /* The Damage self-test (damage_ext.c): drawing messages against a scratch
         * shadow with presents suppressed. Not a shadow message: the live shadow
         * and the display gate are untouched. */
        return damage_self_test(src, srclen);
    }

    if ((mode >= 17 && mode <= 25) || mode == 28) {
        /* The Damage drawing contract v2 (damage_draw.c): shadow ops that present at the top
         * level and mutate only inside a batch, a cache write, and two batch-context ops; and
         * C1's deflated cache write, mode 25 (top level only, not gated, as 19); and C2's scaled
         * draw, mode 28 (gated, as 17). */
        return damage_dispatch_v2(state, src, srclen, present, rl);
    }

    if (mode == 26) {
        /* Damage C1, motion programs (damage_motion.c; Damage FIRMWARE.md §5.5) */
        return damage_op_motion(state, src, srclen, present, rl);
    }

    if (mode == 27) {
        /* Damage C2, lists and bindings (damage_input.c; Damage FIRMWARE.md §6.3): not gated, presents nothing */
        return damage_op_bind(state, src, srclen, present, rl);
    }

    /* Custom shadow geometry is deliberately independent from the EvenHub carrier. */
    uint32_t w = IMAGE_W;
    uint32_t h = IMAGE_H;

    if (mode == 13 || mode == 14 || mode == 15) {
        uint8_t *shadow = cfw_shadow_buffer(state);
        if (shadow == 0) { damage_refuse(src, DMG_REF_NO_SHADOW); return -1; }
        int r;
        if (mode == 13)
            r = cfw_texture_draw_image(shadow, (w + 1u) >> 1, w, h,
                                       src + 1, srclen - 1, rl);
        else if (mode == 14)
            r = cfw_texture_draw_string(shadow, (w + 1u) >> 1, w, h,
                                        src + 1, srclen - 1, rl);
        else
            r = cfw_builtin_draw_string(shadow, (w + 1u) >> 1, w, h,
                                        src + 1, srclen - 1, rl);
        if (r != 0) return r;
        if (present) present_shadow(state, w, h, rl);
        return 0;
    }

    if (mode == 8) {
        /* Multi-segment: [8][count][len16][submsg]... — dispatch each sub with
         * present=0 (mutate the shadow only), then present once, giving an atomic
         * multi-op update (e.g. scroll = rect-copy + delta, no intermediate flash).
         * Sized no larger than an uncompressed 4bpp logical image; no nesting
         * (a sub-message may not itself be a multi-segment message). Only shadow
         * operations (modes 3/6/9/13/14/15) are accepted. */
        if (!present) { damage_refuse(src, DMG_REF_MODE); return -1; }   /* only valid at top level */
        if (srclen < 2) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
        uint32_t bmp_max = 118 + ((((w + 1) >> 1) + 3) & ~3u) * h;
        if (srclen > bmp_max) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
        uint32_t count = src[1];
        uint32_t pos = 2;
        for (uint32_t i = 0; i < count; i++) {
            if (pos + 2 > srclen) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
            uint32_t seglen = rd16(src + pos);
            pos += 2;
            if (seglen < 1 || pos + seglen > srclen) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
            /* Damage v2: all but the cache write. The structural refusal is the BATCH's
             * (§4), so it records the batch's own mode byte; image_dispatch applies the same
             * list to the byte it reads, for the case where the two differ. */
            if (!damage_submode_ok(src[pos] & 0x7fu)) { damage_refuse(src, DMG_REF_MODE); return -1; }
            if (image_dispatch(state, src + pos, seglen, 0, rl) != 0) return -1;   /* the sub-message recorded its reason */
            pos += seglen;
        }
        present_shadow(state, w, h, rl);               /* one atomic present */
        return 0;
    }

    if (mode == 9) {
        /* Rect-copy within the 4bpp shadow: move a block from a source rect to a
         * destination rect (full uint16 coords; the rects may overlap). Both rects must
         * be the same size and wholly in bounds. With the lenses-differ flag there are
         * two rect-sets (left then right) and each lens uses its own. rect_copy_4bpp
         * takes a whole-byte fast path when left/width are even, else a nibble path.
         * Pairs with a follow-up delta (usually in one mode-8 message) to scroll. */
        const uint8_t *r = src + 1;
        uint32_t need = lenses_differ ? 32u : 16u;     /* 8 bytes per rect, 2 or 4 rects */
        if (srclen < 1 + need) { damage_refuse(src, DMG_REF_LENGTH); return -1; }
        if (lenses_differ && FW_SIDE() != 2) r += 16;  /* right lens uses the 2nd set */
        uint32_t sL = rd16(r),     sT = rd16(r + 2),  sW = rd16(r + 4),  sH = rd16(r + 6);
        uint32_t dL = rd16(r + 8), dT = rd16(r + 10), dW = rd16(r + 12), dH = rd16(r + 14);
        if (sW == 0 || sH == 0 || sW != dW || sH != dH) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }   /* copy = same size */
        if (sL + sW > w || sT + sH > h || dL + dW > w || dT + dH > h) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }  /* bounds */
        uint8_t *shadow = cfw_shadow_buffer(state);
        if (shadow == 0) { damage_refuse(src, DMG_REF_NO_SHADOW); return -1; }
        rect_copy_4bpp(shadow, (w + 1) >> 1, sL, sT, dL, dT, sW, sH);
        rl_add(rl, dL, dT, dW, dH);                     /* updated region = destination rect */
        if (present) present_shadow(state, w, h, rl);
        return 0;
    }

    if ((mode != 3 && mode != 6) || srclen < 3) {
        /* a mode this build has no handler for, or a mode-3/6 message too short for its
         * header: recorded, then the stock BMP path as before (which refuses a non-BMP) */
        damage_refuse(src, (mode == 3 || mode == 6) ? DMG_REF_LENGTH : DMG_REF_MODE);
        return load_bmp_fast(state, src, srclen);
    }

    const uint8_t *zsrc = src + 1;
    uint32_t zlen = srclen - 1;

    uint8_t strm[ZS_SIZE];
    for (uint32_t i = 0; i < ZS_SIZE; i++) strm[i] = 0;
    *(const uint8_t **)(strm + ZS_NEXT_IN) = zsrc;
    *(uint32_t *)(strm + ZS_AVAIL_IN) = zlen;
    *(uint32_t *)(strm + ZS_ZALLOC) = (uint32_t)(uintptr_t)&zwrap_alloc;
    *(uint32_t *)(strm + ZS_ZFREE) = (uint32_t)(uintptr_t)&zwrap_free;
    *(uint32_t *)(strm + ZS_OPAQUE) = 0;

    if (mode == 6) {
        /* Full headerless 4bpp frame. Inflate + RLE-decode it into the persistent
         * shadow (this container's display allocation A) that mode-3 deltas composite
         * onto, so a mode-6 keyframe seeds a stable base, then present (unless
         * deferred by a multi-segment wrapper). */
        cfw_diag(0, 0);                               /* keyframe: rebaseline delta fid */
        uint32_t stride = (w + 1) >> 1;                          /* tight 4bpp */
        uint8_t *dst = cfw_shadow_buffer(state);
        if (dst == 0) { damage_refuse(src, DMG_REF_NO_SHADOW); return -1; }   /* no shadow allocation -> can't proceed */
        /* Damage C1 (damage_motion.c; FIRMWARE.md §5.6, C1-decisions A.8): a live keyframe closes every
         * motion instance here, after its length and no-shadow checks and before the inflate — decided
         * from the bytes alone, since a refused stream leaves the runs it wrote; a step's closes nothing */
        if (damage_motion_keyframe(src) != 0) return -1;
        if (!inflate_rle(strm, dst, stride, stride, h)) { damage_refuse(src, DMG_REF_STREAM); return -1; }
        rl_add(rl, 0, 0, w, h);                       /* keyframe updates the whole screen */
        if (present) present_shadow(state, w, h, rl);
        return 0;
    }

    if (mode == 3) {
        /* Bounding-box delta, composited onto a PERSISTENT 4bpp shadow of the last
         * frame kept in this container's display allocation (see cfw_shadow_buffer),
         * then the packed shadow is queued for a direct framebuffer refresh.
         *
         * The stale-base race that used to force a CFW-owned shadow is now fixed at the
         * source: the worker runs on a per-frame SNAPSHOT (drained in order by
         * image_deferred), not the live recon prefix, so successive deltas compose onto
         * the shadow in the right order. The shadow is stable in A; snapshots occupy
         * only B's unused tail until their deferred workers finish.
         *
         *   [3][left/4][top/2][width/4][height/2][fid_lo][fid_hi][zlib(rle(box pixels))]
         * left/width are *4 (=> multiples of 4 => even) so left>>1 and bw>>1 are whole
         * byte offsets: each box row lands in the 4bpp shadow as a plain byte run, no
         * nibble shifting. fid is a uint16 per-frame counter (diagnostics). Rejected
         * (old frame kept) if the box isn't wholly in bounds. The sender must have sent
         * a mode-6 keyframe before/among deltas.
         *
         * lenses-differ variant: [3|80][Lbox 4][Rbox 4][fid 2][shared zlib]. Both boxes
         * must be the same size; each lens draws the SAME decompressed pixels at its own
         * box — a stereo shift (e.g. a raised dialog) with the pixel data sent once. */
        uint32_t box_off, fid_off, z_off;
        if (lenses_differ) {
            if (srclen < 12) { damage_refuse(src, DMG_REF_LENGTH); return -1; }   /* mode + 2 boxes + fid + some zlib */
            if (src[3] != src[7] || src[4] != src[8]) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }   /* boxes must match size */
            box_off = (FW_SIDE() == 2) ? 1 : 5;       /* left set / right set */
            fid_off = 9;
            z_off   = 11;
        } else {
            if (srclen < 8) { damage_refuse(src, DMG_REF_LENGTH); return -1; }   /* 4 box hdr + 2 fid + some zlib */
            box_off = 1;
            fid_off = 5;
            z_off   = 7;
        }
        uint32_t left = (uint32_t)src[box_off]     * 4;
        uint32_t top  = (uint32_t)src[box_off + 1] * 2;
        uint32_t bw   = (uint32_t)src[box_off + 2] * 4;
        uint32_t bh   = (uint32_t)src[box_off + 3] * 2;
        uint16_t fid  = (uint16_t)rd16(src + fid_off);
        if (bw == 0 || bh == 0 || left + bw > w || top + bh > h) { damage_refuse(src, DMG_REF_BOUNDS); return -1; }

        /* Duplicate frame id (re-processed message) -> skip: re-applying a delta
         * out of order corrupts the shadow. Leaves the current frame on screen. */
        if (cfw_diag(1, fid)) return 0;               /* dup fid -> skip (records order/skip) */

        uint32_t sstride = (w + 1) >> 1;              /* 4bpp shadow row stride */
        uint8_t *shadow = cfw_shadow_buffer(state);   /* persistent last frame (buffer A) */
        if (shadow == 0) { damage_refuse(src, DMG_REF_NO_SHADOW); return -1; }   /* no stable base -> keyframe resyncs */
        uint32_t rowbytes = bw >> 1;                  /* whole bytes (bw even) */

        *(const uint8_t **)(strm + ZS_NEXT_IN) = src + z_off;   /* zlib past box(es) + fid */
        *(uint32_t *)(strm + ZS_AVAIL_IN) = srclen - z_off;
        /* Decode the box straight into its slot in the shadow: rows of rowbytes bytes
         * at the shadow's stride. left/bw are multiples of 4 so every row starts (and
         * ends) on a byte boundary. */
        if (!inflate_rle(strm, shadow + top * sstride + (left >> 1), sstride, rowbytes, bh)) {
            damage_refuse(src, DMG_REF_STREAM);
            return -1;                                /* leave the old frame on screen */
        }

        rl_add(rl, left, top, bw, bh);                /* updated region = this lens's box */
        if (present) present_shadow(state, w, h, rl); /* queue one full packed refresh */
        return 0;
    }

    damage_refuse(src, DMG_REF_MODE);
    return -1;
}


/* Publish this container's packed-4bpp shadow to the stock display task. image_worker
 * already owns the stock display gate, so the shadow cannot change until the task has
 * copied it. The display task consumes this job in display_copy_hook immediately before
 * its normal panel refresh, bypassing LVGL and the stock 576x288 compositor copy. */
/* C3 (Damage FIRMWARE.md §7.3) host doors: a present_shadow claim that fails once (`pfail`), and a request run between the
 * owned rects' snapshot and the job's publication (`snapdoor`) — a release point landing there. Nothing on the glasses:
 * the glasses build is byte-identical without them. */
#ifdef CFW_HOST
volatile uint32_t host_present_claim_fail;
void (*volatile host_snap_door)(void);
#define DMG_HOST_SNAP_DOOR() do { if (host_snap_door) host_snap_door(); } while (0)
#else
#define DMG_HOST_SNAP_DOOR() do { } while (0)
#endif

static void present_shadow(uint8_t *state, uint32_t w, uint32_t h, cfw_rectlist *rl) {
    customCfwContext *ctx = getCustomCfwContext();
    uint8_t *shadow = cfw_shadow_buffer(state);
    if (ctx == 0 || shadow == 0 || w != IMAGE_W || h != IMAGE_H) return;
    if (ctx->dmg_st_active) return;                   /* a self-test step: nothing is published */

    /* Damage C3 (FIRMWARE.md §7.3): the owned rect of every slot that owns rides the job — recorded under the engine word,
     * the word let down, before the job is published (damage_motion.c damage_present_owners) */
    ctx->eng_live_shadow = shadow;                    /* C3 (§7.3): the live pointer, published under the gate */
    damage_present_owners(ctx);
    DMG_HOST_SNAP_DOOR();

    /* Damage mode 24: the batch's present hint rides the job (the worker holds the display
     * gate until the copy hook consumes both); no hint means the full refresh. */
    ctx->dmg_hint_q_on = (rl && rl->hint_on) ? 1u : 0u;
    ctx->dmg_hint_q_y0 = rl ? rl->hint_y0 : 0u;
    ctx->dmg_hint_q_y1 = rl ? rl->hint_y1 : 0u;
    ctx->direct_shadow = shadow;
    __atomic_signal_fence(__ATOMIC_SEQ_CST);          /* C3: the job's rects and pointer stored before the publication */
    ctx->direct_pending = 1;                          /* publish last */
    if (FW_DISPLAY_QUEUE(0, 0, 0, 0, PANEL_W, PANEL_H) != 0) {
        ctx->direct_pending = 0;
        ctx->direct_shadow = 0;
        ctx->dmg_hint_q_on = 0;
        ctx->own_q_n = 0;                             /* C3: the rects go with the job */
        return;
    }
    if (rl) rl->direct_submitted = 1;
}


/* Inflate an already-primed z_stream (NEXT_IN/AVAIL_IN set by the caller) and RLE-decode
 * its output into the rectangular 4bpp destination, streaming through a stack chunk so
 * no scratch buffer is allocated for either layer. Returns 1 only when the zlib stream
 * ends AND the RLE stream filled the destination exactly. */
static int inflate_rle(uint8_t *strm, uint8_t *base, uint32_t stride,
                       uint32_t rowbytes, uint32_t rows) {
    if (FW_INIT2(strm, 15, ZLIB_VER, ZS_SIZE) != 0) { FW_END(strm); return 0; }
    rle_state rs;
    rle_init(&rs, base, stride, rowbytes, rows);
    uint8_t chunk[RLE_CHUNK];
    int ok = 0;
    for (;;) {
        *(uint8_t **)(strm + ZS_NEXT_OUT) = chunk;
        *(uint32_t *)(strm + ZS_AVAIL_OUT) = RLE_CHUNK;
        int r = FW_INFLATE(strm, 0);                 /* Z_NO_FLUSH */
        uint32_t got = (uint32_t)(*(uint8_t **)(strm + ZS_NEXT_OUT) - chunk);
        rle_feed(&rs, chunk, got);
        if (rs.err) break;                           /* malformed RLE */
        if (r == 1) { ok = (rs.left == 0 && rs.st == 0); break; }   /* Z_STREAM_END */
        if (r != 0 || got == 0) break;               /* inflate error, or no progress */
    }
    FW_END(strm);
    return ok;
}

/* Replicate FUN_0050164a's tail: clean the display buffer out of dcache, set the
 * LVGL image descriptor for an 8bpp (cf=0x619) w*h image, rebind and invalidate.
 * (Defined after load_image_z so the entry offset, hence the bl target, is fixed.) */
static void push_display(uint8_t *state, uint8_t *disp, uint32_t w, uint32_t h) {
    uint32_t wh = w * h;
    uint32_t desc[2];
    desc[0] = (uint32_t)(uintptr_t)disp;
    desc[1] = wh;
    FW_FLUSH(desc);

    *(uint32_t *)(state + 0x24) = 0x619u;                                  /* cf/header */
    *(uint32_t *)(state + 0x2c) = (*(uint32_t *)(state + 0x2c) & 0xffff0000u) | w;
    *(uint32_t *)(state + 0x28) = (h << 16) | w;
    *(uint32_t *)(state + 0x30) = wh;
    *(uint32_t *)(state + 0x34) = (uint32_t)(uintptr_t)disp;

    uint32_t obj = *(uint32_t *)(state + 4);
    FW_SETSRC(obj, state + 0x24);
    FW_INVAL(obj);
}


/* Expand a w*h block of 4bpp pixels (2 px/byte, high nibble = left pixel) into an
 * 8bpp destination: nibble n (0..15) -> n*17 (== (n<<4)|n) so 0->0, 15->255.
 * `src_stride` is bytes per source row; `dst_stride` is bytes per destination row
 * (= the full display width when writing a sub-rectangle); `bottom_up` flips the
 * source row order (BMP). */
static void unpack4bpp(uint8_t *dst, uint32_t dst_stride, const uint8_t *pix, uint32_t w, uint32_t h, uint32_t src_stride, int bottom_up) {
    for (uint32_t y = 0; y < h; y++) {
        uint32_t srcY = bottom_up ? (h - 1 - y) : y;
        const uint8_t *row = pix + srcY * src_stride;
        uint8_t *out = dst + y * dst_stride;
        for (uint32_t x = 0; x < w; x++) {
            uint8_t b = row[x >> 1];
            uint8_t nib = (x & 1) ? (b & 0x0f) : (uint8_t)(b >> 4);
            out[x] = (uint8_t)(nib * 17);
        }
    }
}

/* Fast replacement for the stock BMP loader FUN_0050164a: decode a 4bpp indexed
 * BMP straight into the 8bpp display buffer via unpack4bpp, ignoring the palette
 * (always the gray ramp) and skipping the per-pixel color calls + CRC pass. Only
 * width/height/bpp/pixel-offset are read from the header. Falls back to the stock
 * loader for anything that isn't a 4bpp BMP matching the container dimensions. */
static int load_bmp_fast(uint8_t *state, const uint8_t *bmp, uint32_t len) {
    /* A legacy BMP deliberately hands presentation back to LVGL/the stock
     * compositor, so subsequent widget repaints must not preserve a prior direct
     * frame even if Faceclaw's ownership lease is still alive. */
    customCfwContext *ctx = peekCustomCfwContext();
    /* A Damage self-test step (damage_ext.c, mode 16) dispatches against a stack-built
     * container state whose only buffer is the scratch shadow. A message that falls
     * through to this loader there — a mode-3/6 message too short for its own header,
     * alone or inside a batch — is refused outright: the live direct frame stays, and
     * the stock loader never sees a state with no LVGL object behind it. */
    if (ctx && ctx->dmg_st_active) return -1;
    if (ctx) ctx->direct_active = 0;

    if (bmp == 0 || len < 0x36 || bmp[0] != 0x42 || bmp[1] != 0x4d)  /* "BM" */
        return FW_LOADBMP(state, (void *)bmp, len);
    if (rd16(bmp + 0x1c) != 4)                                       /* not 4bpp */
        return FW_LOADBMP(state, (void *)bmp, len);

    uint32_t dataoff = rd32(bmp + 0x0a);
    int32_t bh_signed = (int32_t)rd32(bmp + 0x16);
    uint32_t w = rd32(bmp + 0x12);
    uint32_t h = (bh_signed < 0) ? (uint32_t)(-bh_signed) : (uint32_t)bh_signed;
    int bottom_up = bh_signed > 0;

    /* Dimensions must match the container's display buffer, else let the stock
     * loader handle (and reject) it — avoids writing past the display buffer. */
    if (w != *(uint16_t *)(state + 0x40) || h != *(uint16_t *)(state + 0x42) ||
        (uint64_t)dataoff >= len)
        return FW_LOADBMP(state, (void *)bmp, len);

    uint32_t stride = (((w + 1) >> 1) + 3) & ~3u;   /* BMP rows padded to 4 bytes */
    uint8_t *disp = *(uint8_t **)(state + 0x8);
    unpack4bpp(disp, w, bmp + dataoff, w, h, stride, bottom_up);
    push_display(state, disp, w, h);
    return 0;
}

/* Wrapper for the one global display-dispatch call handling sensor event 9 /
 * UI event 0x41 (IMU_COMPASS_DIRECTION). The stock call is always preserved.
 * Navigation normally consumes this event and invokes FW_COMPASS_NOTIFY itself,
 * but its handler is absent while EvenHub/Faceclaw is active. Mode 10 marks the
 * CFW context so we invoke that same stock notifier directly with the already-
 * computed heading. This runs only on the right arm and allocates no CFW state. */
int compass_event_forward(uint32_t display, uint32_t event, void *value) {
    int r = FW_DISPLAY_EVENT_FORWARD(display, event, value);
    customCfwContext *ctx = peekCustomCfwContext();
    if (event == 0x41 && value != 0 && FW_SIDE() == 1 && ctx && ctx->compass_forward) {
        int32_t heading = *(int32_t *)value;
        if (heading >= 0) FW_COMPASS_NOTIFY((uint32_t)heading);
    }
    return r;
}

/* Return the full-panel packed-4bpp shadow stored in this container's display
 * allocation A. The 576x288 carrier allocates 165888 bytes for A; the 640x480
 * shadow needs 153600, leaving 12288 bytes unused. Buffer B is an independent,
 * same-sized allocation shared by live reconstruction at its head and snapshots
 * packed into its tail. */
static uint8_t *cfw_shadow_buffer(uint8_t *state) {
    uint8_t *a = *(uint8_t **)(state + 0x8);
    if (a == 0) return 0;
    uint32_t carrier_w = *(uint16_t *)(state + 0x40);
    uint32_t carrier_h = *(uint16_t *)(state + 0x42);
    uint32_t capacity = carrier_w * carrier_h;
    if (capacity < IMAGE_BYTES) return 0;
    return a;
}


/* Return the singleton to its stock-compatible idle state without freeing it.
 * Idempotent: successfully deleted timer handles and released snapshot slots are
 * cleared immediately, while a timer whose delete command fails remains in the
 * context so a later cleanup can retry it. The sticky allocation diagnostic is
 * deliberately retained so cleanup cannot erase evidence of an earlier OOM. */
static int cfw_cleanup_session(void) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (ctx == 0) return 0;

    /* Publish fail-open ownership first. image_worker holds the display gate,
     * making it safe to discard any direct job/pointer left by this session. */
    ctx->direct_lease_deadline = 0;
    ctx->direct_active = 0;
    ctx->direct_pending = 0;
    ctx->direct_shadow = 0;
    ctx->direct_failed = 0;
    damage_session_cleanup(ctx);                     /* a release point: the instances and the cache go (C1) */
    ctx->eng_live_shadow = 0;                        /* C3: the session's container may go; no owner is left to read it */

    /* Suppress callbacks before asking the timer service to stop/delete them;
     * a callback already dispatched on the timer thread will then be harmless. */
    ctx->seq_count = 0;
    ctx->seq_cursor = 0;
    if (ctx->seq_timer) {
        FW_TIMER_STOP(ctx->seq_timer);
        if (FW_TIMER_DELETE(ctx->seq_timer) == 0) ctx->seq_timer = 0;
    }
    FW_BUZZ_RESET();

    /* Stop any CFW microphone session (capture hardware, streaming lease, and
     * its watchdog timer) so a departing custom app cannot leave the mics on. */
    mic_cleanup_session();

    int compass_was_forwarding = ctx->compass_forward != 0;
    ctx->compass_forward = 0;
    if (compass_was_forwarding && FW_SIDE() == 1) FW_COMPASS_STOP();

    int launch_dashboard = ctx->wake_dashboard_pending != 0;
    ctx->wake_lease_deadline = 0;
    ctx->wake_dashboard_pending = 0;
    ctx->wake_nonce = 0;
    if (ctx->wake_fallback_timer) {
        FW_TIMER_STOP(ctx->wake_fallback_timer);
        if (FW_TIMER_DELETE(ctx->wake_fallback_timer) == 0)
            ctx->wake_fallback_timer = 0;
    }

    for (uint32_t i = 0; i < CFW_SNAP_RING; i++) {
        cfw_snap_clear(&ctx->snaps[i]);
    }
    ctx->snap_seq = 0;

    /* Diagnostics are inert while hidden. Keep their sticky history for later
     * inspection, but make sure no Faceclaw overlay reaches the stock session. */
    ctx->diag_hide = 1;

    if (launch_dashboard) FW_APP_START(1, 0, 0, 0);
    return 0;
}

static void copy_panel(uint8_t *fb, const uint8_t *shadow) {
    uint32_t *dst = (uint32_t *)(void *)fb;
    const uint32_t *src = (const uint32_t *)(const void *)shadow;
    for (uint32_t i = 0; i < PANEL_BYTES / 4u; i++) dst[i] = src[i];
}

/* C3 (Damage FIRMWARE.md §7.3, §7.12): pixels [x0, x1) of one packed row copied from `src` to `dst` at the same place —
 * whole bytes, a nibble at each odd edge (high nibble = the left pixel). The direct path's copy outside the owned rects,
 * the backdrop `new`, REVEAL of `new` at the same place, LAND's copy. */
static void damage_copy_span(uint8_t *dst, const uint8_t *src, int32_t x0, int32_t x1) {
    if (x0 >= x1) return;
    if (x0 & 1) { uint32_t i = (uint32_t)x0 >> 1; dst[i] = (uint8_t)((dst[i] & 0xF0u) | (src[i] & 0x0Fu)); x0++; }
    for (; x0 + 1 < x1; x0 += 2) dst[(uint32_t)x0 >> 1] = src[(uint32_t)x0 >> 1];
    if (x0 < x1) { uint32_t i = (uint32_t)x0 >> 1; dst[i] = (uint8_t)((dst[i] & 0x0Fu) | (src[i] & 0xF0u)); }
}

/* A rect (l, t, r, b) of the shadow into the framebuffer at the same place (C3: the backdrop `new`, LAND's copy). */
static void damage_copy_rect(uint8_t *dst, const uint8_t *src, int32_t l, int32_t t, int32_t r, int32_t b) {
    for (int32_t y = t; y < b; y++)
        damage_copy_span(dst + (uint32_t)y * (PANEL_W / 2u), src + (uint32_t)y * (PANEL_W / 2u), l, r);
}

/* C3 (Damage FIRMWARE.md §7.3): the direct path's copy with owned rects in the job — the shadow into the framebuffer
 * everywhere but inside the `n` rects (l, t, w, h; at most four, each inside the panel), nibble-exact at odd edges. A row
 * no rect covers is copied whole; in one that some do, the spans between them (sorted by their left edge, overlaps
 * merged by the running right edge). */
static void copy_panel_except(uint8_t *fb, const uint8_t *shadow, const uint16_t (*rects)[4], uint32_t n) {
    for (uint32_t y = 0; y < PANEL_H; y++) {
        int32_t l[DMG_ENG_SLOTS], r[DMG_ENG_SLOTS];
        uint32_t k = 0;
        for (uint32_t i = 0; i < n; i++) {
            if (y < rects[i][1] || y >= (uint32_t)rects[i][1] + rects[i][3]) continue;
            int32_t a = rects[i][0], b = (int32_t)rects[i][0] + rects[i][2];
            uint32_t j = k++;
            for (; j > 0u && l[j - 1u] > a; j--) { l[j] = l[j - 1u]; r[j] = r[j - 1u]; }   /* insertion, by the left edge */
            l[j] = a; r[j] = b;
        }
        uint8_t *d = fb + y * (PANEL_W / 2u);
        const uint8_t *s = shadow + y * (PANEL_W / 2u);
        int32_t x = 0;
        for (uint32_t i = 0; i < k; i++) {
            damage_copy_span(d, s, x, l[i]);
            if (r[i] > x) x = r[i];
        }
        damage_copy_span(d, s, x, (int32_t)PANEL_W);
    }
}

/* Replaces both display-task calls to the stock 576x288 packed-buffer copier.
 * A pending custom job copies the full 640x480 shadow straight into the
 * physical 640x480 4bpp framebuffer. Once that succeeds, unrelated stock widget
 * repaints are suppressed while Faceclaw's fail-open framebuffer lease is valid:
 * the display task refreshes the already-correct physical buffer instead of
 * overwriting it with stale LVGL content. Lease release/expiry and legacy BMP
 * presentation restore the transparent stock pass-through. */
void display_copy_hook(void) {
    customCfwContext *ctx = peekCustomCfwContext();
    if (ctx == 0 || !ctx->direct_pending || ctx->direct_shadow == 0) {
        if (ctx && ctx->direct_active) {
            uint32_t deadline = ctx->direct_lease_deadline;
            if (deadline != 0 && (int32_t)(deadline - FW_MS_TICK) > 0) {
                /* Damage mode 24: this refresh sends the preserved frame; a hint latched for a
                 * direct frame whose own refresh was skipped (the panel off) covers that frame's
                 * rows only, so it goes and the refresh is full */
                ctx->dmg_hint_r_on = 0;
                /* Damage C1 (damage_motion.c, FIRMWARE.md §5.3): an engine refresh draws its due steps
                 * over the preserved frame, and cleans the cache itself; C3 (§7.3): the shadow it reads is the one
                 * present_shadow last published, read under the engine word (an armed destroy withdraws it first) */
                damage_engine_present(ctx, DMG_PATH_PRESERVE, 0);
                return;                                  /* preserve the physical direct frame */
            }
            ctx->direct_active = 0;                       /* fail open to the stock compositor */
        }
        /* F1.3 (damage_ext.c): the framebuffer is about to hold stock content, so the
         * refresh that follows is not a Damage frame's transfer. A mark left by a direct
         * copy whose refresh the display task skipped (panel off) must not stamp it. The
         * panel is about to show stock content, so the next Damage frame goes whole: a
         * partial refresh would leave stock pixels around its rows (2026-09-15, second
         * review — it did, on the host, after a BMP fallback). */
        if (ctx) {
            ctx->dmg_direct_presented = 0; ctx->dmg_hint_r_on = 0; ctx->dmg_hint_q_on = 0; ctx->dmg_panel_stale = 1;
            /* Damage C1 (FIRMWARE.md §5.3): no step can be drawn over stock content, so every drawing
             * instance turns done, with no notify, before the stock copy (the tail call stays) */
            damage_engine_present(ctx, DMG_PATH_STOCK, 0);
        }
        FW_DISPLAY_COPY();
        return;
    }

    const uint8_t *shadow = ctx->direct_shadow;
    uint8_t *fb = FW_DISPLAY_FB;
    uint32_t t;
    cfw_time_start(&t);
    /* Read the overlay switch ONCE: mode 7 sub 1/2 runs on the image task and is not gated, so
     * three reads could disagree inside one copy and leave the overlay's rows on the panel
     * (2026-09-15, second review). The one value decides the draw, the hint and the mark. */
    uint8_t hide = ctx->diag_hide;
    int ok = fb != 0;
    uint32_t eng = 0;
    /* Damage C3 (FIRMWARE.md §7.3): the job's owned rects, read once (present_shadow wrote them before it published the
     * job); consumed with the job */
    uint16_t own[DMG_ENG_SLOTS][4];
    uint32_t nown = ctx->own_q_n;
    if (nown > DMG_ENG_SLOTS) nown = DMG_ENG_SLOTS;
    for (uint32_t i = 0; i < nown; i++)
        for (uint32_t f = 0; f < 4u; f++) own[i][f] = ctx->own_q[i][f];
    ctx->own_q_n = 0;
    if (ok) {
        if (nown == 0u) copy_panel(fb, shadow);          /* no owner: C2's copy, the whole panel */
        else copy_panel_except(fb, shadow, (const uint16_t (*)[4])own, nown);
        /* Damage C1 (damage_motion.c, FIRMWARE.md §5.3): every drawing instance's due step over the copied
         * shadow, under the overlay; the FW_FLUSH below covers it */
        eng = damage_engine_present(ctx, DMG_PATH_DIRECT, shadow);
        if (!hide) cfw_draw_flags(ctx, fb, PANEL_W, PANEL_H);
    }

    /* Damage mode 24: the job's hint is latched for the refresh that follows this copy — a
     * later job's hint, queued once the gate is given back, waits for its own copy. The rows
     * cover this frame's changes only, so the hint is honoured only while the panel still shows
     * the whole previous frame: when the previous direct frame was never transferred (its
     * refresh skipped, the panel off — its mark still stands), when the shadow changed without
     * being presented or stock content reached the framebuffer (dmg_panel_stale), or when the
     * diagnostic overlay is drawn into the framebuffer, the refresh is full (2026-09-15 review,
     * and its second pass). Damage C1 (FIRMWARE.md §5.3): a present that drew a step goes whole too, and
     * one that drew an instance's last step leaves the mark standing, so the next present goes whole as
     * well (C1-decisions A.12) — the panel may hold step T where the shadow differs. Damage C3 (FIRMWARE.md §7.3; V2F
     * E-1): so does a present that left owned rects out of its copy — the framebuffer there may differ from the shadow
     * (an owner closed after present_shadow took the rects, by a cache write or a fresh acquire, which take no gate),
     * so the next present goes whole and no hinted refresh can leave the owner's last pose on the panel. */
    ctx->dmg_hint_r_on = (ctx->dmg_hint_q_on && !ctx->dmg_direct_presented && !ctx->dmg_panel_stale &&
                          hide && !ctx->dmg_overlay_in_fb && !(eng & DMG_PRESENT_DREW)) ? 1u : 0u;
    ctx->dmg_panel_stale = ((eng & DMG_PRESENT_LAST) || nown) ? 1u : 0u;   /* this frame goes whole unless its own hint stands */
    ctx->dmg_overlay_in_fb = hide ? 0u : 1u;             /* hidden now: once this full refresh sends the frame, the overlay is gone */
    ctx->dmg_hint_r_y0 = ctx->dmg_hint_q_y0;
    ctx->dmg_hint_r_y1 = ctx->dmg_hint_q_y1;
    ctx->dmg_hint_q_on = 0;
    ctx->direct_pending = 0;                         /* consume before returning gate */
    ctx->direct_shadow = 0;
    if (ok) {
        uint32_t desc[2] = {(uint32_t)(uintptr_t)fb, PANEL_BYTES};
        FW_FLUSH(desc);
        ctx->direct_active = 1;
        ctx->dmg_present_seq++;                      /* F1.3: the refresh that follows is this frame's */
        ctx->dmg_direct_presented = 1;
    } else {
        ctx->direct_active = 0;
        ctx->direct_failed = 1;
        ctx->dmg_hint_r_on = 0;
        ctx->dmg_panel_stale = 1;                    /* stock content is going to the panel instead */
        /* and the F1.3 mark, as the stock path above does: the framebuffer holds stock content,
         * so the refresh that follows is not a Damage frame's transfer. Left standing, a mark
         * from an earlier direct copy whose refresh was skipped (the panel off) made
         * damage_refresh_hook stamp this stock refresh and send a presented notify for a frame
         * that never went — the record Phase 2's test stop prices with (2026-09-16 review). */
        ctx->dmg_direct_presented = 0;
        damage_engine_present(ctx, DMG_PATH_STOCK, 0);  /* Damage C1: the fb == 0 copy is the stock path too (§5.3) */
        FW_DISPLAY_COPY();
    }
    ctx->last_present_us = cfw_time_end(&t);
}


/* ---- snapshot / restore: fix the producer/consumer race on the shared recon buffer ----
 *
 * Confirmed model: each lens independently reassembles the image into its OWN recon
 * buffer B (frames forwarded lens->lens over the BLE cmdPipe). At reconstruction-
 * complete (BOTH lenses) the code checks lens identity; only the RIGHT lens emits a
 * completion message, which is forwarded so BOTH lenses' DEFERRED handlers run it —
 * that deferred step is the cross-lens TIMING SYNC (both eyes flip together). The bug:
 * B is a single slot, and a new frame's reassembly can overwrite B before the pending
 * deferred handler reads it -> old frame lost (skip), new one read twice (dup).
 *
 * Fix: snapshot the (small) compressed message at completion, on BOTH lenses, into a
 * per-state FIFO (snapshot_side, hooked at the both-lens `bl FUN_0045a8ec`). Snapshot
 * bytes are packed from the END of that state's oversized reconstruction allocation;
 * the beginning remains the stock receiver's live assembly area. The deferred handler
 * (image_deferred, both lenses) consumes the oldest tail range, never the overwritten
 * live prefix. Both lenses do identical work on identical data, preserving sync. */

static void cfw_snap_clear(cfw_snap *snap) {
    snap->state = 0;
    snap->buf = 0;
    snap->len = 0;
    snap->seq = 0;
}

/* Find a len-byte hole as high as possible in B, avoiding all queued ranges for
 * this reconstruction buffer. The new range may overlap the just-completed live
 * prefix: cfw_snapshot uses a backward copy in that case, like memmove. A later
 * reconstruction that reaches a queued range invalidates it below. */
static uint8_t *cfw_snap_tail_alloc(customCfwContext *ctx, uint8_t *state,
                                    uint8_t *b, uint32_t capacity,
                                    uint32_t live_len, uint32_t len) {
    uintptr_t base = (uintptr_t)b;
    uintptr_t live_end = base + live_len;
    uintptr_t end = base + capacity;

    for (uint32_t i = 0; i < CFW_SNAP_RING; i++) {
        cfw_snap *snap = &ctx->snaps[i];
        if (snap->state != state) continue;
        uintptr_t start = (uintptr_t)snap->buf;
        if (start < base || start > end || snap->len > end - start) {
            if (snap->seq != CFW_SNAP_BUSY_SEQ) cfw_snap_clear(snap);
            continue;
        }
        /* The stock receiver has already written the live prefix. If it reached
         * a queued tail range, that old frame is no longer usable. */
        if (start < live_end && snap->seq != CFW_SNAP_BUSY_SEQ) {
            cfw_snap_clear(snap);
            ctx->f_snap_of = 1;
        }
    }

    uintptr_t ceiling = end;
    while (ceiling >= base && len <= ceiling - base) {
        uintptr_t candidate = ceiling - len;
        uintptr_t below = ceiling;
        int overlap = 0;
        for (uint32_t i = 0; i < CFW_SNAP_RING; i++) {
            cfw_snap *snap = &ctx->snaps[i];
            if (snap->state != state || snap->buf == 0) continue;
            uintptr_t start = (uintptr_t)snap->buf;
            uintptr_t finish = start + snap->len;
            if (candidate < finish && start < ceiling) {
                if (start < below) below = start;
                overlap = 1;
            }
        }
        if (!overlap) return (uint8_t *)candidate;
        ceiling = below;
    }
    return 0;
}

/* Snapshot a just-completed CompressMode=0 message (B = *(state+0xc), len =
 * *(state+0x20), capacity = *(state+0x44)) into B's tail FIFO, then return the
 * lens id (real FUN_0045a8ec) so the caller's RIGHT gate still works.
 * Stock-compressed messages bypass this FIFO. Reached via snapshot_side, which
 * supplies r7/r8. */
int cfw_snapshot(uint8_t *state, uint32_t container_id) {
    (void)container_id;
    /* CompressMode is stock-owned on 2.2.6.10: mode 1/2 payloads are RLE/LZ4
     * and are decompressed by evenhub_ui immediately before image_deferred.
     * Do not snapshot their still-compressed reconstruction buffer here; the
     * deferred hook must consume the stock decoder's temporary `src` instead. */
    uint32_t compress_mode = state ? *(uint32_t *)(state + 0x18) : 0;
    customCfwContext *ctx = compress_mode == 0 ? getCustomCfwContext() : 0;
    if (ctx && state) {
        uint8_t *b = *(uint8_t **)(state + 0xc);
        uint32_t len = *(uint32_t *)(state + 0x20);
        if (b && len) {
            uint32_t capacity = *(uint32_t *)(state + 0x44);
            int slot = -1, oldest_i = -1;
            uint32_t oldest = 0xffffffffu;
            for (int i = 0; i < CFW_SNAP_RING; i++) {
                if (ctx->snaps[i].state == 0) { slot = i; break; }
                if (ctx->snaps[i].seq != CFW_SNAP_BUSY_SEQ &&
                    ctx->snaps[i].seq < oldest) {
                    oldest = ctx->snaps[i].seq; oldest_i = i;
                }
            }
            if (slot < 0 && oldest_i >= 0) {          /* full: evict globally-oldest */
                cfw_snap_clear(&ctx->snaps[oldest_i]);
                ctx->f_snap_of = 1;
                slot = oldest_i;
            }

            uint8_t *copy = 0;
            while (slot >= 0 && len <= capacity)
            {
                copy = cfw_snap_tail_alloc(ctx, state, b, capacity, len, len);
                if (copy) break;

                /* Make room by dropping this state's oldest queued (not busy)
                 * range. Other states have independent reconstruction buffers. */
                int victim = -1;
                oldest = 0xffffffffu;
                for (int i = 0; i < CFW_SNAP_RING; i++) {
                    if (ctx->snaps[i].state == state &&
                        ctx->snaps[i].seq != CFW_SNAP_BUSY_SEQ &&
                        ctx->snaps[i].seq < oldest) {
                        oldest = ctx->snaps[i].seq;
                        victim = i;
                    }
                }
                if (victim < 0) break;
                cfw_snap_clear(&ctx->snaps[victim]);
                ctx->f_snap_of = 1;
            }
            if (copy && slot >= 0) {
                /* Tail destinations can overlap the completed live prefix for a
                 * near-capacity message, so copy backward when it is higher. */
                if (copy > b) {
                    for (uint32_t i = len; i-- > 0; ) copy[i] = b[i];
                } else if (copy < b) {
                    for (uint32_t i = 0; i < len; i++) copy[i] = b[i];
                }
                ctx->snaps[slot].state = state;
                ctx->snaps[slot].buf = copy;
                ctx->snaps[slot].len = len;
                uint32_t seq = ctx->snap_seq++;
                if (seq == CFW_SNAP_BUSY_SEQ) seq = ctx->snap_seq++;
                ctx->snaps[slot].seq = seq;
            } else {
                ctx->f_snap_of = 1;
            }
        }
    }
    return (int)FW_SIDE();   /* real FUN_0045a8ec: 1=RIGHT/2=LEFT, drives the RIGHT gate */
}

/* Naked shim reached by the redirected `bl FUN_0045a8ec` at the completion sites
 * (0x500a04 / 0x500df8, both lenses). r7 = state, r8 = containerId at that point, so
 * pass them to cfw_snapshot and tail-branch — cfw_snapshot returns the lens id, which
 * flows back to the caller for the RIGHT gate. It preserves r4-r11, so state/... survive. */
#ifndef CFW_HOST   /* ARM assembly entry shim: left out of the x86 host build (host/README.md) */
__attribute__((naked)) int snapshot_side(void) {
    __asm volatile(
        "mov r0, r7\n\t"       /* state */
        "mov r1, r8\n\t"       /* containerId */
        "b   cfw_snapshot\n\t" /* tail-call; resolved intra-.text by build.py */
    );
}
#endif

/* Replaces the deferred consumer's worker call (bl at 0x496a0e, both lenses). Stock-
 * compressed updates use the stock-decoded call arguments directly. Otherwise DRAINS
 * all of this lens's pending snapshots for `state` in FIFO (seq) order, running the
 * worker on each (ignoring the live B, which may be overwritten), then releases their
 * tail ranges. Draining all —
 * not just one — is required because the cross-lens timing sync can COALESCE several
 * completion messages into a single deferred call; handling only one would let the FIFO
 * fall arbitrarily far behind (-> ring overflow). If nothing is pending (a coalesced
 * extra call, whose frames were already drained), do nothing: NOT falling back to the
 * live buffer is what suppresses the spurious dup (that buffer was already shown via its
 * snapshot). Only if we have no context at all do we best-effort the live buffer. */
int image_deferred(uint8_t *state, uint8_t *src, uint32_t len) {
    /* Stock CompressMode 1/2 is decoded immediately before this hook, into a
     * temporary buffer passed as src/len. The earlier reconstruction snapshot
     * contains compressed bytes, so bypass the CFW FIFO and custom dispatcher
     * and preserve the exact stock set-image-data path. Treat any other nonzero
     * mode the same way: stock already decided whether to decode or use it raw. */
    if (state && *(uint32_t *)(state + 0x18) != 0)
        return FW_LOADBMP(state, src, len);

    customCfwContext *ctx = getCustomCfwContext();
    if (ctx == 0) return image_worker(state, src, len);   /* no ctx (OOM): best-effort */
    int r = 0;
    for (;;) {
        int slot = -1;
        uint32_t oldest = 0xffffffffu;
        for (int i = 0; i < CFW_SNAP_RING; i++)
            if (ctx->snaps[i].state == state && ctx->snaps[i].seq < oldest) {
                oldest = ctx->snaps[i].seq; slot = i;
            }
        if (slot < 0) break;                              /* drained all pending for this state */
        uint8_t *buf = ctx->snaps[slot].buf;
        uint32_t blen = ctx->snaps[slot].len;
        ctx->snaps[slot].seq = CFW_SNAP_BUSY_SEQ;         /* keep its tail range reserved */
        r = image_worker(state, buf, blen);
        cfw_snap_clear(&ctx->snaps[slot]);                /* range is reusable now */
    }
    (void)src; (void)len;
    return r;                                             /* 0 if nothing pending (no dup) */
}
