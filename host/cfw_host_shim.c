/*
 * x86 host harness for the patch sources (host/README.md).
 *
 * Context: the Damage build of the G2 custom firmware (../DAMAGE.md) is compiled
 * for the glasses with clang into one appended code block. To check its drawing
 * behaviour on this PC, the same sources are compiled for 32-bit x86 and run here
 * against conformance vectors — message sequences with the expected shadow CRC per
 * lens — that Damage's Kotlin simulator runs too (Damage FIRMWARE.md §9).
 *
 * How the firmware's fixed addresses are honoured on the host:
 *   - the sources call firmware functions through constant addresses and read RAM
 *     at constant addresses; this file maps those address ranges at their exact
 *     values (MAP_FIXED_NOREPLACE, 32-bit process) before anything runs;
 *   - at each firmware function address it writes a 7-byte x86 jump
 *     (`mov eax, imm32; jmp eax`) to a host function with the same prototype;
 *   - the host functions model only what the drawing path needs: zlib inflate is
 *     the host's zlib (the firmware carries zlib 1.1.4; the output of a valid
 *     stream is the same, error paths on damaged streams may differ), the display
 *     task's refresh runs synchronously (the hook copies the shadow to a host
 *     framebuffer, then the gate is given back), timers, sound, radio and sensors
 *     are counted and otherwise do nothing.
 *
 * Commands on stdin, one per line; answers on stdout:
 *   lens L|R         which lens this process models (FW_SIDE: 2 = left, 1 = right)
 *   tick N           set the firmware millisecond tick
 *   control HEX      a sid-0x09 field-101 body (the lease ops)
 *   msg HEX          one completed image message: into buffer B, snapshot, deferred
 *                    handler — the firmware's own entry points — answers "rc N"
 *   crc              answers "crc SHADOW FB presents P gate TAKES/GIVES bmp N" (N = calls into the
 *                    stock BMP loader, which the host refuses)
 *   panel 0|1        the display task's panel-on word (0x004744a8): while 0, a type-3 refresh runs the
 *                    copy hook but skips the refresh call, as FUN_00473c44 does
 *   split 1|0        1: a job's copy hook runs and the gate goes back but its refresh waits (the window
                    the next frame is queued in); 0: run it, then any job that waited behind it
   refresh          one stock type-3 refresh with no Damage job pending: the copy hook's stock path,
 *                    then the refresh call through damage_refresh_hook (a pass-through unless a mark
 *                    was left) with a stock job's arguments (0, 0, 0, 0, 576, 288: FUN_00474066's four
 *                    callers) — the path every stock repaint takes on the glasses
 *   partial          answers "partial N XOFF YOFF X0 Y0 X1 Y1": the modeled partial entry's call count
 *                    and the arguments of its last call
 *   hold 1|0         1: a queued display job waits (the display task is busy elsewhere), so a stock
 *                    `refresh` meanwhile is the job whose copy hook takes the pending Damage frame and
 *                    whose refresh call carries the stock arguments; 0: the held job runs now
 *   flags            answers "flags reorder skip dup snapof alloc"
 *   settings HEX     a whole sid-0x09 request payload through settings_decode_wrapper
 *   respond HEX      a stock settings response body through settings_send_wrapper
 *   dmg              answers "dmg FLAGS STATUS GEN LATCHED PRESENTS TRANSFER_US ST_SEQ ST_REFUSED
 *                    ST_CRC CACHE DIRECT_ACTIVE REF_SEEN REF_MODE REF_REASON REF_SEQ CACHE_BYTES
 *                    LAST_PATH PARTIALS SLOT_BYTES" — the Damage extension's state (damage_ext.c,
 *                    damage_draw.c) and the direct-frame flag, read straight from the context:
 *                    what the left lens holds but cannot report. PARTIALS counts the refreshes
 *                    that went through the modeled JBD4010 partial entry (mode 24).
 *   ops jbd|a6ng|none
 *   trcena 0|1       DEMCR bit 24 (the cycle counter's trace enable) cleared or set (C2 F2's fix round)
 *   doortrc          the next held-word door clears TRCENA inside a fire's timed interval (C2 F2's last fix round)
 *                    the active panel operations record (RAM 0x20074530): the modeled JBD4010
 *                    record at 0x0070b024 (its +0x28 the full refresh, +0x2c the partial entry —
 *                    the default), the A6N-G record at 0x0070afe4 (the partial entry must not be
 *                    called), or none. The modeled partial entry advances the cycle counter by
 *                    100 µs per row plus 300 µs, so a partial and a full transfer read differently.
 *   heap             answers "heap FREES": the heap-13 frees so far (the cache, the scratch, the slots,
 *                    the inflate's own blocks)
 *   eng claim        C1: the engine's busy word claimed as the copy hook or the ui_task claims it; answers
 *                    "eng claim R" (1 won, 0 lost)
 *   eng letdown      its let-down (a PENDING word is settled)
 *   eng plant        every engine slot set DRAWING, as open instances would be
 *   eng              answers "eng WORD OWED CACHE OPEN": the word, the cache-release-owed byte, a cache
 *                    allocated, the slots not EMPTY
 *   alive REC        C1, the context-survival check: REC planted as the live context's record, then peek,
 *                    its twin and get; answers "alive PEEK TWIN SAME UNCHANGED RECORD"
 *   arena            C1: plants a TLSF block chain in arenas 20 and 27 (free 0x1000, used 0x2000, free the
 *                    rest) and their descriptors, so telemetry fields 8/9 and 28/29 have something to walk
 *   toolong          C1: one package too long for its buffer through the patch code's sender
 *   engnull N        C1 (F2a): bit 0 makes osEventFlagsNew answer a null handle, bit 1 osThreadNew
 *   engos            answers "engos FLAGSNEW THREADNEW SETS STACK8 STACKBYTES PRIORITY CBBYTES ATTRBITS": the
 *                    calls into the engine's three RTOS entry points and the last thread attribute block
 *   C4 F3 (Damage FIRMWARE.md §8.6, §8.10): the stock brightness entry's stand-in (0x00473FF7) answers "bright N" for
 *                    each level this lens posts, at the post; `brightness N` sets the stock byte (0x20072DA8 + 1, 50 at
 *                    start; any byte 0..255, F3X) and posts nothing; `stockgate N` sets the stock display thread's byte (0x20074F2C, 1 at start);
 *                    `pulsegen N` plants Pulse's generation byte (an odd one: a writer in the middle of a write);
 *                    `pulsetear` makes the next wake's two generation reads differ (a whole write lands between them);
 *                    `pulseposts N` plants telemetry 43's count (its u32 wrap);
 *                    `pulse` answers "pulse COUNT GEN MARK LAST HASDUE DUE POSTS T0 PERIOD DEPTH ATTACK DECAY"
 *   inst N           answers "inst N STATE T D ORDINAL T0 FIRSTLO FIRSTHI CAPLO CAPHI ENDCRC TAG PERIOD PROG4
 *                    TRACKS SEQ UIMASK CAP4[0..TRACKS-1]": engine slot N, read from the context
 *   px X Y W H       answers "px HEX": the shadow's pixels of that rect, one hex digit each, row by row
 *   cachehex OFF LEN answers "cachehex HEX": the texture cache's bytes (empty with no cache)
 *   shadow 0|1       0: the modeled container has no display allocation (the no-shadow refusal, 4); 1: back
 *   wake             C1 (F2b): one iteration of the engine thread (its plan, the gate try, the queue put, the plan
 *                    again; the put runs the display task synchronously); answers "wake W", the wait it planned
 *                    in ticks, -1 for ever (the thread's own wait is not run here)
 *   plan             answers "plan ACT WAIT PERIOD": the pure plan over the context's slots and outstanding mark
 *                    at the current tick (WAIT -1 for ever)
 *   engslot N STATE T0 P T D   plants engine slot N as the thread reads it (nothing else of the slot)
 *   engout 0|1       plants the outstanding-refresh mark
 *   gate busy 0|1    1: the gate try FUN_00441C44 answers 0 (not taken), as when another task holds the gate
 *   gate null 0|1    1: the gate's handle word (0x200746BC, named by the literal at 0x0047390C) reads 0
 *   qfail 0|1        1: FUN_00474066's put fails (-1) and nothing is queued, as with a full display queue
 *   engstat          answers "engstat OUTSTANDING FRAMES FOLDS SEQ OWEDMASK STEPUS USSEEN STALE HINT TRIES
 *                    TRYWAIT": the engine's counters (fields 32/33/34), the stale mark and the latched hint,
 *                    the gate tries and the last try's wait
 *   cnt N            answers "cnt N DRAWN FOLDED": slot N's notify fields 6 and 7 as they stand
 *   fpx X Y W H      answers "fpx HEX": the framebuffer's pixels (what the copy hook and the engine drew)
 *   ppx X Y W H      answers "ppx HEX": the panel's (what the last refresh sent)
 *   ctxslot 0|1      0: the context's slot word hidden (peek answers 0, the hook's no-context path); 1: restored
 *   stalewake        one engine wake on a context the survival check refuses (its record put ahead for the
 *                    call); answers "stalewake W"
 *   features         C1 (F3): answers "features N", the DamageCaps feature bits this build reports (field 110's
 *                    3, DMG_FEATURES): run_vectors.py runs a vector carrying a "features" key only on a build
 *                    whose bits are the key's
 *   threadfail 0|1   C1 (F3): 1 makes osThreadNew answer a null handle (bit 1 of `engnull`; the flags kept)
 *   inflatelapse N [HEX...]  C1 (FX3): the next inflate call sets the tick to N and runs the lease check first, as
 *                    another task noticing a lapse during the ui_task's inflate (mode 25's window); C1 (FX5,
 *                    C1-R5 A-N8): then each HEX (at most 4, a whole sid-0x09 request as `settings` takes it)
 *                    goes through settings_decode_wrapper, as the settings task handling it during the
 *                    inflate (an FB_RELEASE and a fresh acquire, a FLAGS_SET); "error inflatelapse hex" if one
 *                    is not hex or there are more than 4
 *   cachepoke OFF HEX  C1 (FX3): bytes into the cache with no close and no generation bump — a planted
 *                    state no cache write can make (close-on-meet); answers nothing, "error cachepoke" with
 *                    no cache or past its end
 *   allocfail N      C1 instruments: the Nth heap-13 allocation from now answers null, once (0: none), as heap 13
 *                    does when it is exhausted (the allocation-failure refusals, 11)
 *   cachetail OFF HEX  C1 instruments: bytes into the zeroed slack every heap-13 block carries past its end, at
 *                    OFF past the cache's end — what a read past the cache would find (the walk's bound guards);
 *                    "error cachetail" with no cache or past the slack
 *   C2 F1 (Damage FIRMWARE.md §6): `input DEV ID VALUE` (a record through the input hook; answers "input RV"),
 *                    `page 0|1`, `kcount`, `sendfail 0|1`, `sendword`, `bind`, `blist N`, `bentry N`, `loc N`, `ctxany`,
 *                    `bindseq N`, `door HEX`, `doorword` — each described where it is handled (host/README.md lists them)
 *   C3 F1 (Damage FIRMWARE.md §7.3): `own N` (slot N's owns mark, version, record flags, owned rect), `pfail` (present_shadow's
 *                    next claim fails), `snapdoor HEX` (a request between the owned rects' snapshot and the job's publication),
 *                    `visits` (the output pixels the engine's renderers visited since the last ask; then reset)
 *   C3 F2: `fastforce 0|1|2` (every opening walk on its own choice, the fast path, C2's), `keepcut N`, `walked`,
 *                    `fastdiff SEED N` (the renderers' differential test), and `own N` gains the path bit;
 *                    `destroy` (the C3 destroy site, then common_image_destroy's stand-in), `create`, `ctxcrc`;
 *   C3 F4: `glyphcut N` (every glyph's stream cut to N bytes), `glyphwalks` (glyph records walked; then reset)
 *   C4 F1: `glyphdiff 1|0` and `glyphdiff` (C3's glyph walk and the new one on every glyph draw; the mismatches),
 *                    `glyphrand SEED N` (the walk's random differential), `glyphpieces` (run pieces the walk visited),
 *                    `rowspainted` (ROWS rows past the cull)
 *   C3 F5: `ring N` (list N's RING flag), `puttick N` (the next display put's present takes N ticks), `cost N` (slot N's
 *                    kept step budget cost C), `stackplant USED` (a display-task TCB and stack: the 0xA5 fill below its top
 *                    USED bytes)
 * Every message the patch code sends answers "send TYPE SID HEX" — from the RIGHT lens
 * only: the stock senders refuse on the left lens (FUN_00475b14 -> FUN_0046f258 -> 8), and
 * so does h_send, so a test sees what the phone would.
 *
 * The display task's refresh (FUN_004ca564, the sixth firmware call a type-3 refresh
 * makes) is modeled by h_panel_refresh: it counts, and advances the DWT cycle counter by
 * 1,234 µs worth of the primed 250,000 cycles/ms, so the F1.3 transfer stamp is a
 * known number here (0 for the copy and the worker, whose regions see no cycles).
 */
#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <zlib.h>

/* ---- the doors into the patch unit (cfw_host_patches.c) ---- */
void host_settings_control(const uint8_t *data, uint32_t len);
void host_context_prime(void);
int host_flags(uint8_t *out);
int cfw_snapshot(uint8_t *state, uint32_t container_id);
int image_deferred(uint8_t *state, uint8_t *src, uint32_t len);
void display_copy_hook(void);
int settings_decode_wrapper(void *stream, const void *fields, void *dest);
int settings_send_wrapper(int type, int sid, unsigned char *buf, unsigned len);
int damage_refresh_hook(uint32_t a, uint32_t b, uint32_t c, uint32_t d, uint32_t e, uint32_t f);
void host_damage_state(uint32_t *out);
int host_engine_claim(void);
void host_engine_letdown(void);
void host_engine_plant(void);
void host_engine_state(uint32_t *out);
int host_survival(uint32_t rec, uint32_t *out);
void host_send_toolong(void);
uint32_t host_motion_inst(uint32_t n, uint32_t *out);
const uint8_t *host_cache(uint32_t *size);
uint32_t host_engine_wake(void);
int host_engine_plan(uint32_t now, uint32_t *out);
void host_engine_slot(uint32_t n, uint32_t state, uint32_t t0, uint32_t period, uint32_t T, uint32_t d);
void host_engine_outstanding(uint32_t v);
void host_engine_stat(uint32_t *out);
void host_engine_counts(uint32_t n, uint32_t *out);
void host_ctx_slot(int show);
uint32_t host_engine_wake_stale(void);
uint32_t host_features(void);
int cfw_fb_lease_active(void);          /* settings_ext.c: the lease check, which settles a lapse it notices */
/* C2 (Damage FIRMWARE.md §6) */
void host_bind_state(uint32_t *out);
uint32_t host_bind_list(uint32_t n, uint32_t *out);
uint32_t host_bind_entry(uint32_t n, uint32_t *out);
uint32_t host_engine_word(void);
uint32_t host_local(uint32_t n, uint32_t *out);
uint32_t host_ctx_present(void);
void host_bind_seq(uint32_t v);
extern void (*volatile host_word_door)(void);   /* damage_input.c, host only: run while a holder holds the word */
extern volatile uint32_t host_present_claim_fail;   /* zlib_glue.c, host only (C3): present_shadow's claim fails once */
extern void (*volatile host_snap_door)(void);       /* zlib_glue.c, host only (C3): run between the rects' snapshot and the publication */
extern volatile uint32_t host_pulse_tear;           /* damage_motion.c, host only (C4 F3): the next wake's generation reads differ */
int host_pulse_state(uint32_t *out);                /* cfw_host_patches.c (C4 F3): Pulse's context fields */
void host_pulse_gen(uint32_t v);
void host_pulse_posts(uint32_t v);
uint32_t host_own(uint32_t n, uint32_t *out);
extern volatile uint32_t host_visits;               /* damage_draw.c, host only (C3): output pixels the renderers visited */
extern volatile uint32_t host_walked, host_fast_force, host_keep_cut, host_fast_fallbacks;   /* damage_draw.c, host only (C3 F2) */
uint32_t host_keep(uint32_t n, uint32_t t, uint32_t s, uint32_t *out);
void damage_container_destroy(void *handle);        /* zlib_glue.c's neighbour: the C3 destroy site (damage_motion.c) */
uint32_t host_ctx_crc(void);
extern volatile uint32_t host_glyph_cut, host_glyph_walks;   /* damage_effects.c, host only (C3 F4) */
extern volatile uint32_t host_glyph_diff, host_glyph_diff_draws, host_glyph_diff_bad, host_glyph_pieces, host_rows_painted;   /* damage_effects.c, host only (C4 F1) */
uint32_t host_glyph_rand(uint32_t seed, uint32_t cases, uint32_t *first, uint32_t *big, uint32_t *above, uint32_t *below);
uint32_t host_bind_ring(uint32_t n);
unsigned long long host_cost(uint32_t n);
uint32_t host_fast_diff(uint32_t seed, uint32_t cases, uint32_t *first, uint32_t *scaled, uint32_t *rows);
extern volatile uint32_t host_shrink_old;                                    /* damage_effects.c, host only (AF1) */
uint32_t host_shrink_diff(uint32_t seed, uint32_t cases, uint32_t *first, uint32_t *oddl, uint32_t *oddw, uint32_t *odde);
int damage_input_hook(const uint8_t *record, uint32_t len);   /* damage_input.c: the patched site's target */

/* ---- fixed regions (addresses from the patch sources) ---- */
#define CODE_BASE   0x00438000u   /* stock main app load address */
#define CODE_LEN    0x003C8000u   /* up to 0x00800000 */
#define RAM_BASE    0x20000000u
#define RAM_LEN     0x00400000u   /* covers 0x2034dc30, the highest RAM address used */
#define DWT_PAGE    0xE0001000u
#define DEBUG_PAGE  0xE000E000u

/* host-chosen places inside the RAM mapping for the modeled container */
#define BUF_A       0x20100000u   /* display buffer A: the 640x480 packed shadow lives here */
#define BUF_B       0x20130000u   /* reconstruction buffer B */
#define HOST_FB     0x20160000u   /* the physical framebuffer the hook copies into */
#define HOST_PANEL  0x20190000u   /* what the lens shows: the panel the refresh transfers into */
#define BUF_A2      0x201C0000u   /* C3: the other place `create` puts buffer A (a rebuilt container's) */
#define POOL_BASE   0x20300000u   /* FW_MALLOC's pool (the context must sit in firmware SRAM) */
#define POOL_END    0x20340000u
#define CARRIER_BYTES 165888u     /* 576 x 288, the EvenHub carrier's allocation */

#define FW_MS_TICK_ADDR   0x20074a34u
#define FW_DISPLAY_FB_PTR 0x200007b8u
#define ZLIB_VER_ADDR     0x0078d654u

static uint32_t lens_side = 1;          /* FW_SIDE(): 1 right, 2 left */
static uint32_t cur_a = BUF_A;          /* C3: where the modeled container's buffer A is now (`create`) */
static int panel_on = 1;                /* the display task's panel-on word (0x004744a8) */
static int hold_jobs = 0, held_job = 0;
static int queue_fail = 0;               /* C1 (F2b) `qfail`: FUN_00474066's put fails */
static uint32_t put_tick = 0;            /* C3 F5 `puttick N`: the next put's copy hook is followed by N ticks */
static int split_jobs = 0, refresh_pending = 0;   /* the copy and the refresh of one job, apart */
static uint32_t pending_refresh[6];
static uint32_t held_args[6];
static unsigned presents, gate_takes, gate_gives, bmp_calls, stock_copies, panel_refreshes, partial_refreshes;
static unsigned heap_frees;
static uint32_t partial_last_a, partial_last_b, partial_last_x0, partial_last_y0, partial_last_x1, partial_last_y1;
#define OPS_JBD4010 0x0070b024u
#define OPS_A6NG    0x0070afe4u
#define PANEL_OPS_WORD 0x20074530u
static uint32_t pool_next = POOL_BASE;
static uint32_t timer_handles;
static uint8_t state[0x48];

static void die(const char *what) {
    fprintf(stderr, "cfw_host: %s (errno %d: %s)\n", what, errno, strerror(errno));
    exit(2);
}

static void map_fixed(uint32_t base, uint32_t len, int prot) {
    void *p = mmap((void *)(uintptr_t)base, len, prot,
                   MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    if (p == MAP_FAILED || (uintptr_t)p != base) {
        char msg[96];
        snprintf(msg, sizeof msg, "cannot map 0x%08x+0x%x at its fixed address", base, len);
        die(msg);
    }
}

/* ---- host functions standing in for firmware entry points ---- */
static int h_inflate_init2(void *strm, int bits, const char *ver, int size) {
    (void)ver; (void)size;   /* the firmware passes "1.1.4" and 0x38; the host zlib wants its own */
    return inflateInit2_((z_streamp)strm, bits, ZLIB_VERSION, (int)sizeof(z_stream));
}
/* C1 FX3 `inflatelapse N`: the next inflate call first sets the tick to N and runs the lease check, as
 * another task that notices the lapse while the ui_task is inside an inflate (mode 25's window, C1-R2
 * A-N1); C1 FX5 (C1-R5 A-N8): then the settings requests the command carried go through
 * settings_decode_wrapper in order, as the settings task handling them during the inflate; then the
 * inflate runs. One call only. */
#define INFLATE_DOOR_MSGS 4
static int inflate_lapse, inflate_door_n;
static uint32_t inflate_lapse_tick;
static uint8_t inflate_door_msg[INFLATE_DOOR_MSGS][256];
static size_t inflate_door_len[INFLATE_DOOR_MSGS];
static int h_inflate(void *strm, int flush) {
    if (inflate_lapse) {
        inflate_lapse = 0;
        *(volatile uint32_t *)(uintptr_t)FW_MS_TICK_ADDR = inflate_lapse_tick;
        cfw_fb_lease_active();
        for (int k = 0; k < inflate_door_n; k++) {
            uint32_t stream[4] = {0, (uint32_t)(uintptr_t)inflate_door_msg[k], (uint32_t)inflate_door_len[k], 0};   /* pb_istream_t */
            settings_decode_wrapper(stream, 0, 0);
        }
        inflate_door_n = 0;
    }
    return inflate((z_streamp)strm, flush);
}
static int h_inflate_end(void *strm) { return inflateEnd((z_streamp)strm); }
static int h_loadbmp(void *s, void *b, uint32_t l) { (void)s; (void)b; (void)l; bmp_calls++; return -1; }
static void h_flush(void *d) { (void)d; }
static void h_set_src(uint32_t o, void *d) { (void)o; (void)d; }
static void h_invalidate(uint32_t o) { (void)o; }
static uint32_t h_side(void) { return lens_side; }
static void h_buzz1(uint32_t a) { (void)a; }
static void h_buzz3(uint32_t a, uint32_t b, uint32_t c) { (void)a; (void)b; (void)c; }
static void h_void(void) {}
static void h_buzz_raw(uint32_t f, uint32_t d) { (void)f; (void)d; }
static int h_timer_start(uint32_t h, uint32_t ms) { (void)h; (void)ms; return 0; }
static uint32_t h_timer_new(void *cb, uint32_t t, void *a, void *at) { (void)cb; (void)t; (void)a; (void)at; return ++timer_handles; }
static int h_timer_stop(uint32_t h) { (void)h; return 0; }
static void h_app_start(unsigned id, void *a, unsigned l, void *cb) { (void)id; (void)a; (void)l; (void)cb; }
static uint8_t *h_lookup(uint32_t id) { (void)id; return 0; }
static int h_complete_emit(uint32_t id, void *hdr, int k, uint32_t p) { (void)id; (void)hdr; (void)k; (void)p; return 0; }
static void h_display_wait(void) { gate_takes++; }
static void h_display_signal(void) { gate_gives++; }
/* The panel: what the wearer sees. A full refresh transfers the whole framebuffer into it,
 * the JBD4010's partial entry only the rows it is given (Damage FIRMWARE.md §4, mode 24), so
 * a hint that misses a changed row shows up here — the same model the Kotlin simulator keeps. */
static void panel_rows(uint32_t y0, uint32_t y1) {
    uint32_t stride = 320u;
    if (y1 > 479u) y1 = 479u;
    if (y0 > y1) return;
    memcpy((void *)(uintptr_t)(HOST_PANEL + y0 * stride), (const void *)(uintptr_t)(HOST_FB + y0 * stride),
           (size_t)(y1 - y0 + 1u) * stride);
}
static int h_panel_refresh(uint32_t a, uint32_t b, uint32_t c, uint32_t d, uint32_t e, uint32_t f) {
    (void)a; (void)b; (void)c; (void)d; (void)e; (void)f;
    panel_refreshes++;
    panel_rows(0, 479);
    *(volatile uint32_t *)(uintptr_t)0xE0001004u += 250u * 1234u;   /* DWT CYCCNT: 1,234 µs at 250 cycles/µs */
    return 0;
}
/* The JBD4010 record's +0x2c (FUN_00592cb4 on the glasses): (x offset, y offset, x0, y0, x1, y1),
 * the rows inclusive. Counted, and timed as 100 µs per row plus 300 µs. The A6N-G record's
 * +0x2c is a trap: the code must never call it (it moves no pixels on the glasses). */
static int h_panel_partial(uint32_t a, uint32_t b, uint32_t c, uint32_t y0, uint32_t e, uint32_t y1) {
    partial_refreshes++;
    panel_rows(y0, y1);
    partial_last_a = a; partial_last_b = b; partial_last_x0 = c; partial_last_x1 = e;
    partial_last_y0 = y0; partial_last_y1 = y1;
    *(volatile uint32_t *)(uintptr_t)0xE0001004u += 250u * (100u * (y1 - y0 + 1u) + 300u);
    return 0;
}
static int h_panel_partial_a6ng(uint32_t a, uint32_t b, uint32_t c, uint32_t d, uint32_t e, uint32_t f) {
    (void)a; (void)b; (void)c; (void)d; (void)e; (void)f;
    fprintf(stderr, "cfw_host: the A6N-G record's partial entry was called\n");
    exit(3);
}
static int h_display_queue(uint32_t a, uint32_t b, uint32_t c, uint32_t d, uint32_t w, uint32_t hh) {
    /* the display task: FUN_00473c44 type 3 runs the copy hook, gives the gate, then
     * (panel on) calls the refresh — through damage_refresh_hook since the F1.3 site */
    if (queue_fail) return -1;            /* C1 (F2b): a full display queue (FUN_00474066 returns -1) */
    if (hold_jobs || refresh_pending) {   /* the task is busy: this job waits its turn */
        held_job = 1;
        held_args[0] = a; held_args[1] = b; held_args[2] = c; held_args[3] = d; held_args[4] = w; held_args[5] = hh;
        return 0;
    }
    presents++;
    display_copy_hook();
    if (put_tick) {                        /* C3 F5 `puttick N`: the present took N ticks (the late step's pins) */
        *(volatile uint32_t *)(uintptr_t)FW_MS_TICK_ADDR += put_tick;
        put_tick = 0;
    }
    gate_gives++;
    if (split_jobs) {                     /* the refresh waits for `split 0`: the worker runs meanwhile */
        refresh_pending = 1;
        pending_refresh[0] = a; pending_refresh[1] = b; pending_refresh[2] = c;
        pending_refresh[3] = d; pending_refresh[4] = w; pending_refresh[5] = hh;
        return 0;
    }
    if (panel_on) damage_refresh_hook(a, b, c, d, w, hh);   /* 0x00473cca: no refresh while the panel is off */
    return 0;
}
/* A stock type-3 refresh (no Damage job pending): the copy hook takes its stock path,
 * then the refresh call — through the F1.3 site — as for every stock repaint. The stock
 * gate take/give pair is stock-internal and not counted here. */
static void h_stock_refresh(void) {
    display_copy_hook();
    if (panel_on) damage_refresh_hook(0, 0, 0, 0, 576, 288);
}
/* The stock 576x288 compositor copy: on the glasses it puts stock widget content into the
 * framebuffer. Modeled as a pattern that is visibly not ours, so a partial refresh that leaves
 * stock pixels around its rows is visible in the panel's CRC (2026-09-15, second review). */
static void h_display_copy(void) {
    stock_copies++;
    memset((void *)(uintptr_t)HOST_FB, 0x5A, 153600u);
}
static int h_int_void(void) { return 0; }
static int h_event_forward(uint32_t d, uint32_t e, void *v) { (void)d; (void)e; (void)v; return 0; }
static int h_compass_notify(uint32_t h) { (void)h; return 0; }
static void *h_malloc(uint32_t n) {
    uint32_t p = (pool_next + 3u) & ~3u;
    if (p + n > POOL_END) return 0;
    pool_next = p + n;
    return (void *)(uintptr_t)p;
}
static void h_free(void *p) { (void)p; }
/* C1 instruments (tools/mutate.py's sweep): `allocfail N` makes the Nth heap-13 allocation from now answer
 * null, once, as heap 13 does when it is exhausted; and every block carries HEAP_SLACK zeroed bytes past its
 * end that nobody owns, so a read past a block (what a bound guard exists to stop) stays in mapped memory and
 * reads 0 or what `cachetail` planted there, the same on every run. */
#define HEAP_SLACK 4096u
static unsigned alloc_fail_at;
static void *h_heap_malloc(uint32_t desc, uint32_t n) {
    (void)desc;
    if (alloc_fail_at && --alloc_fail_at == 0) return 0;
    uint8_t *p = malloc((size_t)n + HEAP_SLACK);
    if (p) memset(p + n, 0, HEAP_SLACK);
    return p;
}
static void h_heap_free(uint32_t desc, void *p) { (void)desc; if (p) heap_frees++; free(p); }
/* C2: `sendfail 1` makes every send's put fail (FUN_00475B14 returns -1 when its 500-tick put fails, Damage
 * FIRMWARE.md §6.1): nothing goes, and the attempt prints as "unsent TYPE SID HEX". Every send also reads the
 * engine's busy word (`sendword`): the word is down at each of the input hook's sends (§6.2). */
static int send_fail;
static unsigned send_calls, send_held;
static int h_send(int t, int sid, unsigned char *b, unsigned l) {
    send_calls++;
    if (host_engine_word() != 0u && host_engine_word() != 0xFFu) send_held++;
    if (lens_side == 2) return 8;     /* FUN_00475b14 / FUN_00475c1a: the left lens does not send */
    printf("%s %d %d ", send_fail ? "unsent" : "send", t, sid);
    for (unsigned i = 0; i < l; i++) printf("%02x", b[i]);
    printf("\n");
    return send_fail ? -1 : 0;
}
static int h_pb_decode(void *s, const void *f, void *d) { (void)s; (void)f; (void)d; return 1; }
static unsigned h_wear(void) { return 2; }
static int evenhub_mode = 0xe0;          /* C2 `page 0|1`: 0 puts a stock page in front (mode 0x01), 1 EvenHub */
static int *h_mode(void *g) { (void)g; return &evenhub_mode; }
static int h_sysevt(int a, int b, int c, int d, int e, int f) { (void)a; (void)b; (void)c; (void)d; (void)e; (void)f; return 0; }
static void h_longpress(unsigned c, unsigned a) { (void)c; (void)a; }
static int h_font_dsc(const void *f, void *d, uint32_t l, uint32_t n) { (void)f; (void)d; (void)l; (void)n; return 0; }
static const uint8_t *h_font_bitmap(void *d, void *b) { (void)d; (void)b; return 0; }
static void h_font_release(void *d) { (void)d; }
static void h_mic_sel(uint32_t s) { (void)s; }
static int h_pcm_register(uint32_t s, uint32_t a, void *cb) { (void)s; (void)a; (void)cb; return -1; }
static int h_pcm_unregister(uint32_t s, uint32_t a) { (void)s; (void)a; return -1; }
static void h_algo(const void *p, int16_t *s, int16_t *a) { (void)p; (void)s; (void)a; }
static int h_audio_notify(const void *b, uint32_t l) { (void)b; (void)l; return -1; }
/* C1 (F2a): the engine's RTOS entry points (Damage FIRMWARE.md §5.2). Creation is counted and answers a
 * handle (or null under `engnull`); the thread never runs here — a wait reaching the host is an error. */
static unsigned os_flags_new, os_thread_new, os_flags_set, os_null;
static uint32_t os_attr[9];
static uint32_t h_flags_new(const uint32_t *attr) { (void)attr; os_flags_new++; return (os_null & 1u) ? 0u : 0x0E000001u; }
static uint32_t h_thread_new(void *fn, void *arg, const uint32_t *attr) {
    (void)fn; (void)arg;
    os_thread_new++;
    memcpy(os_attr, attr, sizeof os_attr);
    return (os_null & 2u) ? 0u : 0x0E000002u;
}
static uint32_t h_flags_set(uint32_t id, uint32_t f) { (void)id; os_flags_set++; return f; }
/* C4 F3 (Damage FIRMWARE.md §8.6): the stock brightness entry 0x00473FF6 (Async_GraphicsDev_BrightCtrl; table word 0x00776A50
 * = 0x00473FF7) posts a type-4 message with the level in r0 and returns nothing the caller uses. Here each post is
 * answered at once as "bright N" (the vectors' `B`); nothing else is modeled. The stock byte (0x20072DA8 + 1, the level
 * 0x0046C1C8 stores) and the stock display thread's byte (0x20074F2C: 1 an app started) are plain host memory. */
#define STOCK_BRIGHT_BYTE 0x20072DA9u
#define STOCK_GATE_BYTE   0x20074F2Cu
static void h_bright_post(uint32_t level) { printf("bright %u\n", level); }
/* C1 (F2b): the gate try FUN_00441C44 (xQueueSemaphoreTake: 1 taken, 0 not) and FUN_00474066's put failing.
 * A take is counted with the worker's takes, so a vector's gate stays balanced (the put's job gives it back,
 * a failed put's FUN_0047386A gives it too). */
#define GATE_LITERAL 0x0047390Cu
#define GATE_WORD    0x200746BCu
#define GATE_HANDLE  0x0E000003u
static int gate_busy;
static int gate_pending;               /* C3 X3 `gate pending 1`: a waiting try takes the gate with a held job left held */
static unsigned gate_tries;
static uint32_t gate_try_wait = 0xFFFFFFFFu;
static int h_display_queue(uint32_t a, uint32_t b, uint32_t c, uint32_t d, uint32_t w, uint32_t hh);
static uint32_t h_gate_try(uint32_t h, uint32_t ticks) {
    gate_tries++;
    gate_try_wait = ticks;
    if (h == 0) { fprintf(stderr, "cfw_host: the gate try was called with a null handle\n"); exit(3); }
    if (gate_busy) return 0;
    /* C3: a try that waits (the destroy site's, 1,000 ticks) while a held job is queued: the display task runs that job
     * meanwhile — its copy hook, then its give — and the take follows (the engine thread's tries wait 0: unchanged).
     * C3 X3 (V2F E-2): with `gate pending 1` the take succeeds and the held job stays held — the gate free with a job
     * pending, as after the worker published once its own take ended without the gate and the display task then
     * started another transfer */
    if (ticks && held_job && !gate_pending) {
        held_job = 0;
        hold_jobs = 0;                                    /* the display task is no longer busy elsewhere */
        h_display_queue(held_args[0], held_args[1], held_args[2], held_args[3], held_args[4], held_args[5]);
    }
    gate_takes++;
    return 1;
}
/* C3 F2 (Damage FIRMWARE.md §7.3, §7.13): common_image_destroy FUN_004DCA3C's stand-in — counted, the queue's presents
 * at the call recorded, the current buffer A overwritten with the marker 0xEE (every pixel 14) before its "free", and the
 * state's +0x8 cleared as stock clears it (0x004DCB2A); `create` gives the container a new, zeroed buffer A */
static unsigned destroy_calls, destroy_presents_at, destroy_takes_at;
static void h_image_destroy(void *handle) {
    destroy_calls++;
    destroy_presents_at = presents;
    destroy_takes_at = gate_takes;
    uint32_t a;
    memcpy(&a, (uint8_t *)handle + 0x08, 4);
    if (a) memset((void *)(uintptr_t)a, 0xEE, 153600u);
    a = 0;
    memcpy((uint8_t *)handle + 0x08, &a, 4);
}
static uint32_t h_flags_wait(uint32_t id, uint32_t f, uint32_t o, uint32_t t) {
    (void)id; (void)f; (void)o; (void)t;
    fprintf(stderr, "cfw_host: the engine thread's wait was called; the thread does not run on the host\n");
    exit(3);
}

/* C2: the stock input dispatcher FUN_00442D86 behind the input hook (Damage FIRMWARE.md §6.2): a counting stub
 * returning a fixed value (`kcount`: its calls since the last ask, how many found the engine's word held, how many
 * were handed a record pointer, length or record bytes other than the `input` command's — the hook never
 * consumes and hands the gesture on unchanged). */
#define RECORD_ADDR 0x2034DC30u        /* the ui_task loop's record (§6.1: the literal at 0x004444A4) */
#define DISPATCH_RV 0x2A
static unsigned k_calls, k_held, k_bad;
static uint32_t k_len;
static uint8_t k_rec[10];
static int h_dispatch(const uint8_t *record, uint32_t len) {
    k_calls++;
    if (host_engine_word() != 0u && host_engine_word() != 0xFFu) k_held++;
    if ((uint32_t)(uintptr_t)record != RECORD_ADDR || len != k_len || memcmp(record, k_rec, 10) != 0) k_bad++;
    return DISPATCH_RV;
}

/* C2: the test door a holder of the engine's word runs just before its let-down (damage_input.c DMG_HOST_DOOR):
 * `door HEX` arms it once with a whole sid-0x09 request, which goes through settings_decode_wrapper there — the
 * settings task handling it (an FB_RELEASE, a fresh acquire, a FLAGS_SET) while the ui_task holds the word; the
 * word's value is recorded as the door saw it (`doorword`). */
static uint8_t door_msg[256];
static size_t door_len;
static unsigned door_runs;
static uint32_t door_word = 0xFFFFFFFFu;
static void h_door(void) {
    host_word_door = 0;
    door_runs++;
    door_word = host_engine_word();
    uint32_t stream[4] = {0, (uint32_t)(uintptr_t)door_msg, (uint32_t)door_len, 0};   /* pb_istream_t */
    settings_decode_wrapper(stream, 0, 0);
}

/* C3 F1: the snapshot door (zlib_glue.c DMG_HOST_SNAP_DOOR) — `snapdoor HEX` arms it once with a whole sid-0x09 request,
 * which goes through settings_decode_wrapper after present_shadow recorded the owned rects and let the word down and
 * before it published the job (a release point landing between the snapshot and the copy, §7.14) */
static uint8_t snap_msg[256];
static size_t snap_len;
static void h_snap_door(void) {
    host_snap_door = 0;
    door_runs++;
    uint32_t stream[4] = {0, (uint32_t)(uintptr_t)snap_msg, (uint32_t)snap_len, 0};   /* pb_istream_t */
    settings_decode_wrapper(stream, 0, 0);
}

/* C2 F2's last fix round: the door clears DEMCR's TRCENA, as stock's power path does (FUN_004D403E), inside a fire's
 * timed interval (the door runs while the fire holds the word, before its let-down) */
static void h_door_trc(void) {
    host_word_door = 0;
    door_runs++;
    *(volatile uint32_t *)(uintptr_t)0xE000EDFCu &= ~(1u << 24);
}

struct jump { uint32_t addr; void *to; };
static const struct jump jumps[] = {
    {0x005beac3u, h_inflate_init2}, {0x005beb91u, h_inflate}, {0x005bea87u, h_inflate_end},
    {0x004dc5afu, h_loadbmp}, {0x0047510fu, h_flush}, {0x00498681u, h_set_src}, {0x00440657u, h_invalidate},
    {0x0045a569u, h_side},
    {0x00502b5bu, h_buzz1}, {0x00502bf9u, h_buzz3}, {0x00502ac5u, h_void}, {0x00502c89u, h_buzz_raw},
    {0x00449499u, h_timer_start}, {0x004493b1u, h_timer_new}, {0x004494d9u, h_timer_stop}, {0x0044953fu, h_timer_stop},
    {0x00464b2fu, h_app_start}, {0x004e0cbbu, h_void}, {0x004e0ccfu, h_lookup}, {0x004da383u, h_complete_emit},
    {0x0047381fu, h_display_wait}, {0x0047386bu, h_display_signal}, {0x00474067u, h_display_queue},
    {0x004dca3du, h_image_destroy},                       /* C3 F2: common_image_destroy's stand-in */
    {0x0046ca15u, h_display_copy}, {0x004ca565u, h_panel_refresh},
    {0x005455e5u, h_int_void}, {0x0054566du, h_int_void}, {0x0045f8fdu, h_event_forward}, {0x0058705du, h_compass_notify},
    {0x00474cd3u, h_malloc}, {0x00474d17u, h_free}, {0x00484181u, h_heap_malloc}, {0x0048429fu, h_heap_free},
    {0x00475b15u, h_send}, {0x00475c1bu, h_send}, {0x00490121u, h_pb_decode}, {0x0049eb8fu, h_wear},
    {0x0045f8e7u, h_mode}, {0x004da16bu, h_sysevt}, {0x0046ae9du, h_longpress},
    {0x004d56c1u, h_font_dsc}, {0x004d5613u, h_font_bitmap}, {0x004d5665u, h_font_release},
    {0x0058f69bu, h_mic_sel}, {0x0058f74bu, h_void}, {0x0058f7b1u, h_mic_sel}, {0x0058f807u, h_void},
    {0x0057ab79u, h_pcm_register}, {0x0057acd1u, h_pcm_unregister}, {0x00591bfdu, h_algo}, {0x00475d79u, h_audio_notify},
    {0x004490e3u, h_thread_new}, {0x00449591u, h_flags_new}, {0x004495e5u, h_flags_set}, {0x0044969du, h_flags_wait},
    {0x00441c45u, h_gate_try},
    {0x00473ff7u, h_bright_post},                         /* C4 F3: the stock brightness entry (above) */
    {0x00442d87u, h_dispatch},
};

static void install(void) {
    map_fixed(CODE_BASE, CODE_LEN, PROT_READ | PROT_WRITE | PROT_EXEC);
    map_fixed(RAM_BASE, RAM_LEN, PROT_READ | PROT_WRITE);
    map_fixed(DWT_PAGE, 0x1000, PROT_READ | PROT_WRITE);
    map_fixed(DEBUG_PAGE, 0x1000, PROT_READ | PROT_WRITE);
    size_t n = sizeof jumps / sizeof jumps[0];
    for (size_t i = 0; i < n; i++) {
        for (size_t j = 0; j < n; j++) {
            uint32_t a = jumps[i].addr, b = jumps[j].addr;
            if (i != j && a <= b && b - a < 7) die("two firmware entry points closer than a 7-byte jump");
        }
        uint8_t *p = (uint8_t *)(uintptr_t)jumps[i].addr;
        uint32_t to = (uint32_t)(uintptr_t)jumps[i].to;
        p[0] = 0xB8; memcpy(p + 1, &to, 4); p[5] = 0xFF; p[6] = 0xE0;   /* mov eax, to; jmp eax */
    }
    memcpy((void *)(uintptr_t)ZLIB_VER_ADDR, "1.1.4", 6);
    /* the two panel operations records (damage_ext.c reads +0x2c through the active one) */
    *(uint32_t *)(uintptr_t)(OPS_JBD4010 + 0x2cu) = (uint32_t)(uintptr_t)h_panel_partial;
    *(uint32_t *)(uintptr_t)(OPS_A6NG + 0x2cu) = (uint32_t)(uintptr_t)h_panel_partial_a6ng;
    *(uint32_t *)(uintptr_t)PANEL_OPS_WORD = OPS_JBD4010;
    *(uint32_t *)(uintptr_t)FW_DISPLAY_FB_PTR = HOST_FB;
    *(uint8_t **)(uintptr_t)0x200744d0u = (uint8_t *)(uintptr_t)0x20000100u;   /* UI_CTX: any non-null */
    *(uint8_t *)(uintptr_t)0x2034dc30u = 4;                                    /* EVT_SRC: the ring */
    *(uint32_t *)(uintptr_t)GATE_LITERAL = GATE_WORD;                          /* the gate's literal (C1 F2b) */
    *(uint32_t *)(uintptr_t)GATE_WORD = GATE_HANDLE;                           /* and its handle, created */
    *(uint8_t *)(uintptr_t)STOCK_BRIGHT_BYTE = 50;                             /* C4 F3: the stock byte, 50 at start */
    *(uint8_t *)(uintptr_t)STOCK_GATE_BYTE = 1;                                /* and the stock gate held (§8.10) */
    /* the modeled image container (zlib_glue.c: state+0x8 A, +0xc B, +0x18 CompressMode,
     * +0x20 length, +0x40/+0x42 carrier size, +0x44 capacity) */
    uint32_t a = BUF_A, b = BUF_B, cap = CARRIER_BYTES;
    uint16_t w = 576, h = 288;
    memcpy(state + 0x08, &a, 4); memcpy(state + 0x0c, &b, 4);
    memcpy(state + 0x40, &w, 2); memcpy(state + 0x42, &h, 2); memcpy(state + 0x44, &cap, 4);
}

/* A TLSF arena's physical block chain as malloc.c tlsf_arena_walk reads it: the size/status words
 * start 0xc74 bytes in (the control structure), bit 0 = free; a free block of 0x1000, a used one of
 * 0x2000, a free one of the rest, and the zero word at the arena's end - 4. */
static void plant_arena(uint32_t base, uint32_t size) {
    uint32_t p = base + 0x0c74u, end = base + size;
    *(uint32_t *)(uintptr_t)p = 0x1000u | 1u; p += 0x1004u;
    *(uint32_t *)(uintptr_t)p = 0x2000u;      p += 0x2004u;
    uint32_t rest = end - 8u - p;
    *(uint32_t *)(uintptr_t)p = rest | 1u;    p += rest + 4u;
    *(uint32_t *)(uintptr_t)p = 0u;
}

/* One pass over the line (2026-11-12): a `sscanf(s + i, "%2x")` per byte measured the rest of the
 * line on every call, so a 154 KB message (Damage's `v1-batchmax` vector) took seconds to read. Same
 * bytes out for a line of hex digits; a character that is not a hex digit, an odd count or more bytes
 * than `cap` is still an error line (the old reader also let a sign, a space or one digit before a
 * non-digit through, as "0g" read 0x00). */
static int unhex(const char *s, uint8_t *out, size_t cap, size_t *n) {
    size_t len = strlen(s), k = 0;
    while (len && (s[len - 1] == '\n' || s[len - 1] == '\r')) len--;
    if (len % 2) return 0;
    for (size_t i = 0; i < len; i += 2) {
        unsigned v = 0;
        for (int j = 0; j < 2; j++) {
            char c = s[i + j];
            unsigned d = c >= '0' && c <= '9' ? (unsigned)(c - '0')
                       : c >= 'a' && c <= 'f' ? (unsigned)(c - 'a' + 10)
                       : c >= 'A' && c <= 'F' ? (unsigned)(c - 'A' + 10) : 16u;
            if (d > 15) return 0;
            v = v << 4 | d;
        }
        if (k >= cap) return 0;
        out[k++] = (uint8_t)v;
    }
    *n = k;
    return 1;
}

int main(void) {
    install();
    host_context_prime();
    static char line[1 << 20];
    static uint8_t buf[1 << 19];
    setvbuf(stdout, 0, _IOLBF, 0);
    while (fgets(line, sizeof line, stdin)) {
        size_t n;
        if (!strncmp(line, "lens ", 5)) {
            lens_side = line[5] == 'L' ? 2 : 1;
        } else if (!strncmp(line, "tick ", 5)) {
            *(uint32_t *)(uintptr_t)FW_MS_TICK_ADDR = (uint32_t)strtoul(line + 5, 0, 10);
        } else if (!strncmp(line, "control ", 8)) {
            if (!unhex(line + 8, buf, sizeof buf, &n)) { printf("error control hex\n"); continue; }
            host_settings_control(buf, (uint32_t)n);
        } else if (!strncmp(line, "msg ", 4)) {
            if (!unhex(line + 4, buf, sizeof buf, &n) || n > CARRIER_BYTES) { printf("error msg hex\n"); continue; }
            uint32_t len = (uint32_t)n, mode0 = 0;
            memcpy((void *)(uintptr_t)BUF_B, buf, n);
            memcpy(state + 0x20, &len, 4);
            memcpy(state + 0x18, &mode0, 4);
            cfw_snapshot(state, 0);
            int rc = image_deferred(state, (uint8_t *)(uintptr_t)BUF_B, len);
            printf("rc %d\n", rc);
        } else if (!strncmp(line, "settings ", 9)) {
            if (!unhex(line + 9, buf, sizeof buf, &n)) { printf("error settings hex\n"); continue; }
            uint32_t stream[4] = {0, (uint32_t)(uintptr_t)buf, (uint32_t)n, 0};   /* pb_istream_t */
            settings_decode_wrapper(stream, 0, 0);
        } else if (!strncmp(line, "respond ", 8)) {
            static unsigned char resp[256];
            if (!unhex(line + 8, resp, sizeof resp, &n)) { printf("error respond hex\n"); continue; }
            settings_send_wrapper(1, 9, resp, (unsigned)n);
        } else if (!strncmp(line, "crc", 3)) {
            uLong s = crc32(0L, (const Bytef *)(uintptr_t)cur_a, 153600u);
            uLong f = crc32(0L, (const Bytef *)(uintptr_t)HOST_FB, 153600u);
            uLong pn = crc32(0L, (const Bytef *)(uintptr_t)HOST_PANEL, 153600u);
            printf("crc %08lx %08lx presents %u gate %u/%u bmp %u panel %08lx\n", s, f, presents, gate_takes, gate_gives, bmp_calls, pn);
        } else if (!strncmp(line, "panel ", 6)) {
            panel_on = line[6] != '0';
        } else if (!strncmp(line, "fb ", 3)) {
            /* the framebuffer the copy hook writes into: 0 makes the copy FAIL, which is the
             * branch that hands the panel back to stock (2026-09-16 review) */
            *(uint32_t *)(uintptr_t)FW_DISPLAY_FB_PTR = line[3] != '0' ? HOST_FB : 0u;
        } else if (!strncmp(line, "refresh", 7)) {
            h_stock_refresh();
        } else if (!strncmp(line, "split ", 6)) {
            /* 1: a job's copy hook runs and the gate goes back, but its refresh waits — the window
             * in which the worker queues the NEXT frame, so a later job's hint cannot reach this
             * job's refresh. 0: run the pending refresh, then whatever job waited behind it. */
            split_jobs = line[6] != '0';
            if (!split_jobs && refresh_pending) {
                refresh_pending = 0;
                if (panel_on) damage_refresh_hook(pending_refresh[0], pending_refresh[1], pending_refresh[2],
                                                  pending_refresh[3], pending_refresh[4], pending_refresh[5]);
                if (held_job) {
                    held_job = 0;
                    h_display_queue(held_args[0], held_args[1], held_args[2], held_args[3], held_args[4], held_args[5]);
                }
            }
        } else if (!strncmp(line, "hold ", 5)) {
            hold_jobs = line[5] != '0';
            if (!hold_jobs && held_job) {
                held_job = 0;
                h_display_queue(held_args[0], held_args[1], held_args[2], held_args[3], held_args[4], held_args[5]);
            }
        } else if (!strncmp(line, "partial", 7)) {
            printf("partial %u %u %u %u %u %u %u\n", partial_refreshes, partial_last_a, partial_last_b,
                   partial_last_x0, partial_last_y0, partial_last_x1, partial_last_y1);
        } else if (!strncmp(line, "flags", 5)) {
            uint8_t fl[5] = {0};
            host_flags(fl);
            printf("flags %u %u %u %u %u\n", fl[0], fl[1], fl[2], fl[3], fl[4]);
        } else if (!strncmp(line, "dmg", 3)) {
            uint32_t d[20] = {0};
            host_damage_state(d);
            d[17] = partial_refreshes;
            printf("dmg %u %u %u %u %u %u %u %u %08x %u %u %u %u %u %u %u %u %u %u %u\n", d[0], d[1], d[2], d[3], d[4], d[5],
                   d[6], d[7], d[8], d[9], d[10], d[11], d[12], d[13], d[14], d[15], d[16], d[17], d[18], d[19]);
        } else if (!strncmp(line, "heap", 4)) {
            printf("heap %u\n", heap_frees);
        } else if (!strncmp(line, "stalewake", 9)) {
            printf("stalewake %d\n", (int32_t)host_engine_wake_stale());
        } else if (!strncmp(line, "ctxslot ", 8)) {
            host_ctx_slot(line[8] != '0');
        } else if (!strncmp(line, "wake", 4)) {
            printf("wake %d\n", (int32_t)host_engine_wake());
        } else if (!strncmp(line, "plan", 4)) {
            uint32_t o[3] = {0};
            if (!host_engine_plan(*(volatile uint32_t *)(uintptr_t)FW_MS_TICK_ADDR, o)) { printf("error plan no context\n"); continue; }
            printf("plan %u %d %u\n", o[0], (int32_t)o[1], o[2]);
        } else if (!strncmp(line, "engslot ", 8)) {
            unsigned v[6];
            if (sscanf(line + 8, "%u %u %u %u %u %u", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5]) != 6) { printf("error engslot\n"); continue; }
            host_engine_slot(v[0], v[1], v[2], v[3], v[4], v[5]);
        } else if (!strncmp(line, "engout ", 7)) {
            host_engine_outstanding(line[7] != '0');
        } else if (!strncmp(line, "gate busy ", 10)) {
            gate_busy = line[10] != '0';
        } else if (!strncmp(line, "gate pending ", 13)) {
            gate_pending = line[13] != '0';
        } else if (!strncmp(line, "gate null ", 10)) {
            *(uint32_t *)(uintptr_t)GATE_WORD = line[10] != '0' ? 0u : GATE_HANDLE;
        } else if (!strncmp(line, "qfail ", 6)) {
            queue_fail = line[6] != '0';
        } else if (!strncmp(line, "engstat", 7)) {
            uint32_t e[9] = {0};
            host_engine_stat(e);
            printf("engstat %u %u %u %u %u %u %u %u %u %u %d\n", e[0], e[1], e[2], e[3], e[4], e[5], e[6], e[7], e[8],
                   gate_tries, (int32_t)gate_try_wait);
        } else if (!strncmp(line, "cnt ", 4)) {
            uint32_t c[2] = {0}, slot = (uint32_t)strtoul(line + 4, 0, 10);
            host_engine_counts(slot, c);
            printf("cnt %u %u %u\n", slot, c[0], c[1]);
        } else if (!strncmp(line, "fpx ", 4) || !strncmp(line, "ppx ", 4)) {
            unsigned x0, y0, w, hh;
            uint32_t base = line[0] == 'f' ? HOST_FB : HOST_PANEL;
            if (sscanf(line + 4, "%u %u %u %u", &x0, &y0, &w, &hh) != 4 || x0 + w > 640u || y0 + hh > 480u) { printf("error %cpx\n", line[0]); continue; }
            printf("%cpx ", line[0]);
            for (unsigned y = y0; y < y0 + hh; y++)
                for (unsigned x = x0; x < x0 + w; x++) {
                    uint8_t b = ((uint8_t *)(uintptr_t)base)[y * 320u + (x >> 1)];
                    printf("%x", (x & 1u) ? (b & 15u) : (b >> 4));
                }
            printf("\n");
        } else if (!strncmp(line, "features", 8)) {
            printf("features %u\n", host_features());
        } else if (!strncmp(line, "threadfail ", 11)) {
            os_null = line[11] != '0' ? (os_null | 2u) : (os_null & ~2u);
        } else if (!strncmp(line, "engnull ", 8)) {
            os_null = (unsigned)strtoul(line + 8, 0, 10);
        } else if (!strncmp(line, "brightness ", 11)) {
            unsigned v = (unsigned)strtoul(line + 11, 0, 10);
            if (v > 255u) { printf("error brightness %u: a byte, 0..255\n", v); continue; }
            /* C4 F3X (D18): any byte — the byte is stock's (0x0046C1C8 stores 2..100, even); 0 and 1 reach the dip's
             * floor at 2 (FIRMWARE.md §8.6). No post. */
            *(volatile uint8_t *)(uintptr_t)STOCK_BRIGHT_BYTE = (uint8_t)v;
        } else if (!strncmp(line, "stockgate ", 10)) {
            *(volatile uint8_t *)(uintptr_t)STOCK_GATE_BYTE = (uint8_t)strtoul(line + 10, 0, 10);
        } else if (!strncmp(line, "pulsegen ", 9)) {
            host_pulse_gen((uint32_t)strtoul(line + 9, 0, 10));
        } else if (!strncmp(line, "pulseposts ", 11)) {
            host_pulse_posts((uint32_t)strtoul(line + 11, 0, 10));
        } else if (!strncmp(line, "pulsetear", 9)) {
            host_pulse_tear = 1;
        } else if (!strncmp(line, "pulse", 5)) {
            uint32_t v[12] = {0};
            if (!host_pulse_state(v)) { printf("error pulse no context\n"); continue; }
            printf("pulse %u %u %u %u %u %u %u %u %u %d %u %u\n", v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8],
                   (int32_t)v[9], v[10], v[11]);
        } else if (!strncmp(line, "engos", 5)) {
            printf("engos %u %u %u %u %u %u %u %u\n", os_flags_new, os_thread_new, os_flags_set, (os_attr[4] & 7u) == 0u,
                   os_attr[5], os_attr[6], os_attr[3], os_attr[1]);
        } else if (!strncmp(line, "eng claim", 9)) {
            printf("eng claim %d\n", host_engine_claim());
        } else if (!strncmp(line, "eng letdown", 11)) {
            host_engine_letdown();
        } else if (!strncmp(line, "eng plant", 9)) {
            host_engine_plant();
        } else if (!strncmp(line, "eng", 3)) {
            uint32_t e[4] = {0};
            host_engine_state(e);
            printf("eng %u %u %u %u\n", e[0], e[1], e[2], e[3]);
        } else if (!strncmp(line, "alive ", 6)) {
            uint32_t a[5] = {0};
            if (!host_survival((uint32_t)strtoul(line + 6, 0, 10), a)) { printf("error alive no context\n"); continue; }
            printf("alive %u %u %u %u %u\n", a[0], a[1], a[2], a[3], a[4]);
        } else if (!strncmp(line, "arena", 5)) {
            /* arena 20: the word stock keeps its base in (damage_ext.c reads 0x20074abc); arena 27: its
             * heap descriptor at 0x20000338 (+4 the pool, +0x10 the size, +0x14 the base: malloc.c) */
            *(uint32_t *)(uintptr_t)0x20074abcu = 0x20208e70u;
            plant_arena(0x20208e70u, 0x00070800u);
            uint32_t *d27 = (uint32_t *)(uintptr_t)0x20000338u;
            d27[1] = 0x20279670u; d27[4] = 0x0002cc00u; d27[5] = 0x20279670u;
            plant_arena(0x20279670u, 0x0002cc00u);
        } else if (!strncmp(line, "inst ", 5)) {
            uint32_t v[32] = {0}, slot = (uint32_t)strtoul(line + 5, 0, 10);
            uint32_t k = host_motion_inst(slot, v);
            printf("inst %u", slot);
            for (uint32_t i = 0; i < k; i++) printf(" %u", v[i]);
            printf("%s\n", k ? "" : " none");
        } else if (!strncmp(line, "px ", 3)) {
            unsigned x0, y0, w, hh;
            if (sscanf(line + 3, "%u %u %u %u", &x0, &y0, &w, &hh) != 4 || x0 + w > 640u || y0 + hh > 480u) { printf("error px\n"); continue; }
            printf("px ");
            for (unsigned y = y0; y < y0 + hh; y++)
                for (unsigned x = x0; x < x0 + w; x++) {
                    uint8_t b = ((uint8_t *)(uintptr_t)cur_a)[y * 320u + (x >> 1)];
                    printf("%x", (x & 1u) ? (b & 15u) : (b >> 4));
                }
            printf("\n");
        } else if (!strncmp(line, "cachehex ", 9)) {
            unsigned off, len;
            uint32_t size = 0;
            const uint8_t *c = host_cache(&size);
            if (sscanf(line + 9, "%u %u", &off, &len) != 2) { printf("error cachehex\n"); continue; }
            printf("cachehex ");
            for (unsigned i = 0; c && i < len && off + i < size; i++) printf("%02x", c[off + i]);
            printf("\n");
        } else if (!strncmp(line, "inflatelapse ", 13)) {
            char *rest = 0;
            int ok = 1;
            inflate_lapse_tick = (uint32_t)strtoul(line + 13, &rest, 10);
            inflate_door_n = 0;
            for (char *tok = strtok(rest, " \r\n"); tok; tok = strtok(0, " \r\n")) {
                if (inflate_door_n == INFLATE_DOOR_MSGS ||
                    !unhex(tok, inflate_door_msg[inflate_door_n], sizeof inflate_door_msg[0], &inflate_door_len[inflate_door_n])) {
                    ok = 0; break;
                }
                inflate_door_n++;
            }
            if (!ok) { inflate_door_n = 0; printf("error inflatelapse hex\n"); continue; }
            inflate_lapse = 1;
        } else if (!strncmp(line, "cachepoke ", 10)) {
            /* C1 FX3: bytes into the cache with no close and no generation bump — a planted state (a
             * cache write closes every instance whose read ranges it meets, so none can reach it) */
            unsigned off;
            uint32_t size = 0;
            uint8_t *c = (uint8_t *)(uintptr_t)host_cache(&size);
            const char *sp = strchr(line + 10, ' ');
            if (sscanf(line + 10, "%u", &off) != 1 || !sp || !unhex(sp + 1, buf, sizeof buf, &n) || !c || off > size || n > size - off) {
                printf("error cachepoke\n"); continue;
            }
            memcpy(c + off, buf, n);
        } else if (!strncmp(line, "cachetail ", 10)) {
            /* C1 instruments: bytes into the zeroed slack just past the cache's end — what a read past the
             * cache finds; a planted state, since no message writes there */
            unsigned off;
            uint32_t size = 0;
            uint8_t *c = (uint8_t *)(uintptr_t)host_cache(&size);
            const char *sp = strchr(line + 10, ' ');
            if (sscanf(line + 10, "%u", &off) != 1 || !sp || !unhex(sp + 1, buf, sizeof buf, &n) || !c ||
                off > HEAP_SLACK || n > HEAP_SLACK - off) {
                printf("error cachetail\n"); continue;
            }
            memcpy(c + size + off, buf, n);
        } else if (!strncmp(line, "allocfail ", 10)) {
            alloc_fail_at = (unsigned)strtoul(line + 10, 0, 10);
        } else if (!strncmp(line, "destroy", 7)) {
            /* C3 F2: evenhub_container_list_destroy's call through the site (0x00493DAC): answers "destroy CALLS PRESENTS
             * TAKES" — the stand-in's calls, and the queue's presents and the gate takes when it ran */
            damage_container_destroy(state);
            printf("destroy %u %u %u\n", destroy_calls, destroy_presents_at, destroy_takes_at);
        } else if (!strncmp(line, "create", 6)) {
            cur_a = cur_a == BUF_A ? BUF_A2 : BUF_A;     /* C3 F2: a new container's buffer A, zeroed (0x004DC2A4) */
            memset((void *)(uintptr_t)cur_a, 0, 153600u);
            memcpy(state + 0x08, &cur_a, 4);
        } else if (!strncmp(line, "ctxcrc", 6)) {
            printf("ctxcrc %08x gate %u/%u\n", host_ctx_crc(), gate_takes, gate_gives);   /* C3 F2: the context's bytes */
        } else if (!strncmp(line, "shadow ", 7)) {
            uint32_t a = line[7] != '0' ? cur_a : 0u;
            memcpy(state + 0x08, &a, 4);
        } else if (!strncmp(line, "toolong", 7)) {
            host_send_toolong();
        } else if (!strncmp(line, "bind", 4) && (line[4] == '\n' || line[4] == '\0')) {
            uint32_t b[7] = {0};
            host_bind_state(b);
            printf("bind %u %u %u %u %u %u %u\n", b[0], b[1], b[2], b[3], b[4], b[5], b[6]);
        } else if (!strncmp(line, "stackplant ", 11)) {
            /* C3 F5: a display-task TCB and stack in modeled RAM — pxCurrentTCB (0x20074A20) names a TCB at 0x20070000 whose
             * pxStack (+0x30) is 0x20071000; the stack's 0x800 B hold the 0xA5 fill below its top USED bytes, which hold 0x5A */
            unsigned used = (unsigned)strtoul(line + 11, 0, 10);
            uint8_t *stk = (uint8_t *)(uintptr_t)0x20071000u;
            memset(stk, 0xA5, 0x800);
            if (used > 0x800) used = 0x800;
            memset(stk + 0x800 - used, 0x5A, used);
            *(uint32_t *)(uintptr_t)(0x20070000u + 0x30u) = 0x20071000u;
            *(uint32_t *)(uintptr_t)0x20074A20u = 0x20070000u;
        } else if (!strncmp(line, "cost ", 5)) {
            unsigned n = (unsigned)strtoul(line + 5, 0, 10);
            printf("cost %u %llu\n", n, host_cost(n));               /* C3 F5: slot N's kept step budget cost */
        } else if (!strncmp(line, "puttick ", 8)) {
            put_tick = (uint32_t)strtoul(line + 8, 0, 10);       /* C3 F5: time passing in the next put's present */
        } else if (!strncmp(line, "ring ", 5)) {
            unsigned n = (unsigned)strtoul(line + 5, 0, 10);
            printf("ring %u %u\n", n, host_bind_ring(n));          /* C3 F5: list N's RING flag */
        } else if (!strncmp(line, "blist ", 6) || !strncmp(line, "bentry ", 7) || !strncmp(line, "loc ", 4)) {
            uint32_t v[16] = {0};
            const char *word = line[1] == 'l' ? "blist" : line[1] == 'e' ? "bentry" : "loc";
            uint32_t n = (uint32_t)strtoul(strchr(line, ' ') + 1, 0, 10);
            uint32_t k = line[1] == 'l' ? host_bind_list(n, v) : line[1] == 'e' ? host_bind_entry(n, v) : host_local(n, v);
            printf("%s %u", word, n);
            for (uint32_t i = 0; i < k; i++) printf(" %u", v[i]);
            printf("%s\n", k ? "" : " none");
        } else if (!strncmp(line, "input ", 6)) {
            /* C2: one input record through the hook on this lens (the runner sends it only to the lenses that get
             * it: `"only": "L"` is a gesture LEFT alone handled). Answers "input RV", the hook's return. */
            unsigned dv, id, val;
            if (sscanf(line + 6, "%u %u %u", &dv, &id, &val) != 3 || dv > 0xFFFFu) { printf("error input\n"); continue; }
            uint8_t *r = (uint8_t *)(uintptr_t)RECORD_ADDR;
            r[0] = (uint8_t)dv; r[1] = (uint8_t)(dv >> 8);
            for (int i = 0; i < 4; i++) { r[2 + i] = (uint8_t)(id >> (8 * i)); r[6 + i] = (uint8_t)(val >> (8 * i)); }
            memcpy(k_rec, r, 10); k_len = 10;
            printf("input %d\n", damage_input_hook(r, 10));
        } else if (!strncmp(line, "page ", 5)) {
            evenhub_mode = line[5] != '0' ? 0xe0 : 0x01;
        } else if (!strncmp(line, "kcount", 6)) {
            printf("kcount %u %u %u\n", k_calls, k_held, k_bad);
            k_calls = k_held = k_bad = 0;
        } else if (!strncmp(line, "sendfail ", 9)) {
            send_fail = line[9] != '0';
        } else if (!strncmp(line, "sendword", 8)) {
            printf("sendword %u %u\n", send_calls, send_held);
            send_calls = send_held = 0;
        } else if (!strncmp(line, "bindseq ", 8)) {
            host_bind_seq((uint32_t)strtoul(line + 8, 0, 10));
        } else if (!strncmp(line, "ctxany", 6)) {
            printf("ctxany %u\n", host_ctx_present());
        } else if (!strncmp(line, "door ", 5)) {
            if (!unhex(line + 5, door_msg, sizeof door_msg, &door_len)) { printf("error door hex\n"); continue; }
            host_word_door = h_door;
        } else if (!strncmp(line, "snapdoor ", 9)) {
            /* C3 F1: a request run between present_shadow's snapshot of the owned rects and the job's publication */
            if (!unhex(line + 9, snap_msg, sizeof snap_msg, &snap_len)) { printf("error snapdoor hex\n"); continue; }
            host_snap_door = h_snap_door;
        } else if (!strncmp(line, "shrinkold ", 10)) {
            host_shrink_old = (uint32_t)strtoul(line + 10, 0, 10);   /* AF1: 1 C3's pixel-at-a-time SHRINK writer, 0 the map */
        } else if (!strncmp(line, "shrinkdiff ", 11)) {
            /* AF1: the column map's differential, "shrinkdiff SEED N": answers "shrinkdiff N MISMATCHES FIRST ODDL ODDW ODDEDGE" */
            unsigned seed, cases;
            if (sscanf(line + 11, "%u %u", &seed, &cases) != 2) { printf("error shrinkdiff\n"); continue; }
            uint32_t first = 0, oddl = 0, oddw = 0, odde = 0, bad = host_shrink_diff(seed, cases, &first, &oddl, &oddw, &odde);
            printf("shrinkdiff %u %u %u %u %u %u\n", cases, bad, first, oddl, oddw, odde);
        } else if (!strncmp(line, "fastforce ", 10)) {
            host_fast_force = (uint32_t)strtoul(line + 10, 0, 10);   /* C3 F2: 1 the fast path at every opening walk, 2 C2's */
        } else if (!strncmp(line, "glyphcut ", 9)) {
            host_glyph_cut = (uint32_t)strtoul(line + 9, 0, 10);     /* C3 F4: every glyph's stream cut to N bytes (0: none) */
        } else if (!strncmp(line, "glyphdiff", 9)) {
            /* C4 F1: `glyphdiff 1|0` both walks on every glyph draw from now (counts reset); `glyphdiff` answers
             * "glyphdiff DRAWS MISMATCHES" since the last set */
            if (line[9] == ' ') { host_glyph_diff = line[10] != '0'; host_glyph_diff_draws = 0; host_glyph_diff_bad = 0; }
            else printf("glyphdiff %u %u\n", host_glyph_diff_draws, host_glyph_diff_bad);
        } else if (!strncmp(line, "glyphrand ", 10)) {
            /* C4 F1: the walk's random differential, "glyphrand SEED N": answers "glyphrand N MISMATCHES FIRST BIG ABOVE BELOW" */
            unsigned seed, cases;
            if (sscanf(line + 10, "%u %u", &seed, &cases) != 2) { printf("error glyphrand\n"); continue; }
            uint32_t first = 0, big = 0, above = 0, below = 0, bad = host_glyph_rand(seed, cases, &first, &big, &above, &below);
            printf("glyphrand %u %u %u %u %u %u\n", cases, bad, first, big, above, below);
        } else if (!strncmp(line, "rowspainted", 11)) {
            printf("rowspainted %u\n", host_rows_painted);   /* C4 F1: ROWS rows past the cull; then reset */
            host_rows_painted = 0;
        } else if (!strncmp(line, "glyphpieces", 11)) {
            printf("glyphpieces %u\n", host_glyph_pieces);   /* C4 F1: run pieces the glyph walk visited; then reset */
            host_glyph_pieces = 0;
        } else if (!strncmp(line, "glyphwalks", 10)) {
            printf("glyphwalks %u\n", host_glyph_walks);    /* C3 F4: glyph records walked since the last ask; then reset */
            host_glyph_walks = 0;
        } else if (!strncmp(line, "keepcut ", 8)) {
            host_keep_cut = (uint32_t)strtoul(line + 8, 0, 10);      /* C3 F2: every kept length cut to N bytes (0: none) */
        } else if (!strncmp(line, "fastfall", 8)) {
            printf("fastfall %u\n", host_fast_fallbacks);   /* C3 F2: draws whose kept start was below their first row */
        } else if (!strncmp(line, "keep ", 5)) {
            unsigned n, t, sg;
            uint32_t v[4] = {0};
            if (sscanf(line + 5, "%u %u %u", &n, &t, &sg) != 3 || !host_keep(n, t, sg, v)) { printf("error keep\n"); continue; }
            printf("keep %u %u %u %u %u %u %u\n", n, t, sg, v[0], v[1], v[2], v[3]);   /* POS LEN PASSED ROW */
        } else if (!strncmp(line, "walked", 6)) {
            printf("walked %u\n", host_walked);              /* C3 F2: RLE bytes the fast renderers read; then reset */
            host_walked = 0;
        } else if (!strncmp(line, "fastdiff ", 9)) {
            /* C3 F2: the differential test, "fastdiff SEED N": answers "fastdiff N MISMATCHES FIRST SCALED ROWS" */
            unsigned seed, cases;
            if (sscanf(line + 9, "%u %u", &seed, &cases) != 2) { printf("error fastdiff\n"); continue; }
            uint32_t first = 0, scaled = 0, rows = 0, bad = host_fast_diff(seed, cases, &first, &scaled, &rows);
            printf("fastdiff %u %u %u %u %u\n", cases, bad, first, scaled, rows);
        } else if (!strncmp(line, "visits", 6)) {
            printf("visits %u\n", host_visits);          /* C3 F1: since the last ask, then reset */
            host_visits = 0;
        } else if (!strncmp(line, "pfail", 5)) {
            host_present_claim_fail = 1;                 /* C3 F1: present_shadow's next claim fails (a whole copy, 33 + 1) */
        } else if (!strncmp(line, "own ", 4)) {
            /* C3 F1: "own N STATE OWNS VERSION PFLAGS L T R B" (this lens's owned rect) */
            uint32_t v[8] = {0}, n = (uint32_t)strtoul(line + 4, 0, 10), k = host_own(n, v);
            printf("own %u", n);
            for (uint32_t i = 0; i < k; i++) printf(" %u", v[i]);
            printf("%s\n", k ? "" : " none");
        } else if (!strncmp(line, "doortrc", 7)) {
            host_word_door = h_door_trc;                 /* C2 F2's last fix round: stock's TRCENA clear inside a fire */
        } else if (!strncmp(line, "doorword", 8)) {
            printf("doorword %u %u\n", door_runs, door_word);
        } else if (!strncmp(line, "ops ", 4)) {
            *(uint32_t *)(uintptr_t)PANEL_OPS_WORD = !strncmp(line + 4, "jbd", 3) ? OPS_JBD4010
                                                   : !strncmp(line + 4, "a6ng", 4) ? OPS_A6NG : 0u;
        } else if (!strncmp(line, "trcena ", 7)) {
            /* C2 F2's fix round: DEMCR's TRCENA (bit 24) cleared (0) or set (1), as stock's power path clears it
             * (FUN_004D403E); the next image message's cfw_time_start sets it again, as on the glasses */
            volatile uint32_t *demcr = (volatile uint32_t *)(uintptr_t)0xE000EDFCu;
            *demcr = line[7] != '0' ? (*demcr | (1u << 24)) : (*demcr & ~(1u << 24));
        } else if (line[0] != '\n' && line[0] != '#') {
            printf("error unknown command\n");
        }
    }
    return 0;
}
