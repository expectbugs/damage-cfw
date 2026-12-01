#pragma once
#include <stdint.h>

/* Persistent CFW-owned state that must survive image-container teardown/rebuild.
 * The image container (its display buffer A @ state+0x8 and recon buffer B @
 * state+0xc) is freed and reallocated on rebuild. The packed shadow lives in A
 * only for the lifetime of the current streaming layout and must be seeded by a
 * mode-6 keyframe after every rebuild. The bookkeeping that does
 * need to survive rebuilds is anchored by a pointer in 1 KiB of SRAM explicitly
 * removed from the top of the stock primary TLSF arena by patch_compress.py. The
 * stock arena is [0x20279670,0x202a6670); the patched size is 0x2cc00, reserving
 * [0x202a6270,0x202a6670) for CFW. Its first word holds the context pointer and
 * its second holds a magic-guarded sticky allocation-failure diagnostic. This is
 * deliberately carved out rather than
 * inferred padding: 0x20003ffc, used before EVENCFW/11, is actually the +0 callback
 * of the BLE-RX lifecycle object and stock code can BLX through it. The struct's
 * `magic` guards against warm-reset garbage; the slot ptr is range-checked before
 * dereference. */

#define CFW_FID_RING  16     /* recent mode-3 frame ids kept for duplicate detection */
#define CFW_SNAP_RING 12     /* in-flight compressed-message snapshots (per producer race depth) */
#define CFW_SNAP_BUSY_SEQ 0xffffffffU /* range is reserved by the deferred worker */
#define CFW_SEQ_MAX   48     /* max steps in a buzzer tone sequence (mode-5 kind 4) */

/* The mode-3 frame-order diagnostics as one block, so the Damage self-test
 * (damage_ext.c) can swap its own in for a step and restore the live one after. */
typedef struct {
    uint16_t last_fid;
    uint16_t high_fid;
    uint8_t  diag_seen;
    uint8_t  fid_resync;
    uint8_t  f_reorder;
    uint8_t  f_skip;
    uint8_t  f_dup;
    uint8_t  recent_pos;
    uint16_t recent_fids[CFW_FID_RING];
} damage_diag_state;

/* One snapshotted compressed image message. Taken at reconstruction-complete (both
 * lenses), consumed FIFO in the deferred handler. Keyed by the owning image-state
 * pointer so multiple containers (e.g. faceclaw's 4 tiles) don't cross-feed. */
typedef struct {
    uint8_t *state;      /* owning image-state (key); 0 = empty slot */
    uint8_t *buf;        /* copy packed into this state's reconstruction-buffer tail */
    uint32_t len;
    volatile uint32_t seq; /* push order, or CFW_SNAP_BUSY_SEQ while being consumed */
} cfw_snap;

/* One save-under slot (Damage FIRMWARE.md §4, mode 23): the captured rect and its pixels
 * as tight packed rows ((w+1)/2 bytes per row, high nibble = left pixel), from heap 13. */
#define DMG_SLOTS 4
typedef struct {
    uint8_t *buf;        /* 0 = empty */
    uint16_t l, t, w, h;
    uint32_t bytes;
} damage_slot;

/* Reasons of an image-lane refusal (telemetry field 24; Damage FIRMWARE.md §4). */
#define DMG_REF_LENGTH     1u   /* a message or entry shorter or longer than its shape */
#define DMG_REF_BOUNDS     2u   /* a rect, box, clip, row range or level outside its range */
#define DMG_REF_NO_LEASE   3u
#define DMG_REF_NO_SHADOW  4u   /* no shadow buffer (the container's display allocation) */
#define DMG_REF_RECORD     5u   /* a cache offset, record or table outside the cache, or a malformed record */
#define DMG_REF_CODE       6u   /* a string byte that is neither an adjust nor a glyph */
#define DMG_REF_SCRATCH    7u   /* a save-under slot: out of range, empty on restore, over budget; or the self-test's scratch */
#define DMG_REF_MODE       8u   /* a mode this build has no handler for, or one not allowed where it sits */
#define DMG_REF_DRAW2      9u   /* a v2 op while flag bit 2 is not armed */
#define DMG_REF_NO_BATCH  10u   /* a clip or a present hint outside a batch */
#define DMG_REF_NO_MEMORY 11u   /* an allocation from heap 13 failed */
#define DMG_REF_VALUE     12u   /* a sub-op, a LUT, a level or another value outside its range */
#define DMG_REF_STREAM    13u   /* a zlib or RLE stream that does not decode to its size (an inflate whose
                                 * state heap 13 could not give it among them) */
#define DMG_REF_BUSY      14u   /* the display gate came free with the previous frame still pending: the
                                 * message is dropped whole, nothing of it reaches the shadow (C1: also a
                                 * cache write that could not claim the engine's busy word, which on the
                                 * glasses cannot happen — damage_motion.c) */
#define DMG_REF_FLAG      15u   /* the op's own flag not armed: ENGINE for 26, ZWRITE for 25 (FIRMWARE.md §5.8) */
#define DMG_REF_NO_INSTANCE 16u /* no such instance (mode 26 RETARGET; FIRMWARE.md §5.8) */
#define DMG_REF_TAP_LOCAL 17u   /* C2: a tap fire whose close set holds a local instance, nothing closed (§6.8) */
#define DMG_REF_LOST      18u   /* C2: a fire on a list whose cursor is lost (§6.3, §6.8) */
#define DMG_REF_OWNED     19u   /* C3: a fire whose close set holds an owning instance, nothing closed (§7.3, §7.9) */

/* ---- C1: the engine's state (Damage FIRMWARE.md §5; damage_motion.c) ---------------------------
 * Four instance slots, each a program of up to eight tracks. The ui_task writes a slot while it
 * holds the engine's busy word; the copy hook reads it, and writes what it drew, only when it wins
 * the word; the engine thread reads t0, P, T, d and the state word without it (§5.11 row 1). */
#define DMG_ENG_SLOTS   4u
#define DMG_ENG_TRACKS  8u
#define DMG_INST_EMPTY   0u
#define DMG_INST_DRAWING 1u
#define DMG_INST_DONE    2u

/* One track's drawn state: what a lens last drew (the hook writes it), or where a RETARGET restarts
 * from (§5.5: "from the state this lens last drew"). x is per lens (0 LEFT, 1 RIGHT). 32-bit (F2a): an
 * s16 position plus an s16 offset leaves the s16 range, and a RETARGET restarts from the value as drawn. */
typedef struct {
    int32_t  x[2];
    int32_t  y;
    int32_t  ext;        /* REVEAL's extent */
    uint8_t  lvl;
    uint8_t  set;        /* 1 once written */
    uint16_t h;          /* C2 (FIRMWARE.md §6.6): a DRAW's rows as drawn — H scaled, the source's height not; 0 other verbs */
    uint16_t w;          /* C3 (FIRMWARE.md §7.5, built by F5): a version-2 DRAW's width as drawn — W scaled, the source's not */
    uint16_t wspare;
} damage_track_state;

/* C3 F4/F5 (FIRMWARE.md §7.6, §7.12): one font as a GLYPHS walk met it — the codes walked and each one's RLE length (a v1
 * record's token bytes, at most 255 × 255 one-byte tokens, so a u16); four kept a walk, a fifth for a font met past them. */
#define DMG_GLYPH_FONTS 5u
typedef struct {
    uint8_t  used, spare;
    uint16_t f4;
    uint8_t  mark[28];          /* 224 code bits, code c at c - 32 */
    uint16_t len[224];
} damage_glyph_font;

/* A program segment decoded with its parameters substituted (FIRMWARE.md §5.4), and a track's state at a step — the
 * engine's (damage_motion.c); here so the context's scratch can hold the paint's (C3 F5, eng_eval). */
typedef struct {
    uint8_t  verb, steps, ease, kind, lvl0, lvl1, opt, z0, anchor, z1, bad;
    uint16_t src, table, h0, h1;
    uint16_t w0, w1, aux0, aux1;   /* C3: a version-2 segment's (0 for version 1) */
    int32_t  x[2], y, dx[2], dy;   /* per lens: [0] LEFT (xL, dxL), [1] RIGHT (xR, dxR) */
} damage_seg;

typedef struct damage_eval_s {
    damage_seg g;           /* the segment whose state is painted */
    int32_t x[2], y, lvl, ext, F, sw, sh;
    int32_t H;              /* C2: a scaled DRAW's rows, 1..2048; 0 unscaled (h0 = h1 = 0) */
    int32_t W;              /* C3 F5 (§7.5): a version-2 DRAW's columns, 1..2048; 0 unscaled (w0 = w1 = 0) */
    uint32_t seg;           /* C3 F2: the segment's index in its track (its kept start's) */
    uint32_t j;             /* C3 F3: its local step */
} damage_eval;

/* C3 X2 (FIRMWARE.md §7.4): one piece of a piece row of PIECES layer old that writes a column — its destination columns
 * [lo, hi) and its horizontal move dx (its source columns [lo - dx, hi - dx)); every one of them lies inside the track's
 * area (x + w <= 640), so each fits s16. One band's pieces at a time, at most gw <= 64 (§7.4's grid, 12 at the values). */
#define DMG_PIECES_GW_MAX 64u
typedef struct { int16_t lo, hi, dx; } damage_piece_cols;

/* C3 (FIRMWARE.md §7.12, F2): one DRAW or REVEAL segment of a record, kept by the walk that opened the instance (or a
 * RETARGET's): the stream position of the first source row any of its steps can show inside its area — a byte offset into
 * the RLE stream and the pixels of that token already passed — the source row it begins, and the stream's length (a
 * renderer reads only inside it). The record's width and height are its header's, inside the read range (§5.6). At most
 * 64 an instance (8 tracks of 8 segments), by track × 8 + segment. */
typedef struct {
    uint32_t pos;
    uint32_t len;
    uint16_t passed;
    uint16_t row;
} damage_seg_start;
#define DMG_ENG_SEGS 64u

typedef struct {
    uint16_t area[2][4];          /* per lens (0 LEFT, 1 RIGHT): l, t, w, h — a non-per-lens track holds one rect twice */
    uint16_t cap4;                /* this track's capture in the cache (off4); 0xFFFF = no capture (§5.4, C1-decisions A.5) */
    uint8_t  backdrop;            /* the record's byte: 0..15 a level, 0x20 self, 0xFF none */
    uint8_t  segs;                /* its segments, 1..8 */
    uint16_t seg_off;             /* its first segment's byte offset inside the program record */
    uint8_t  perlens;             /* 1: a per-lens pair, xR/dxR used */
    uint8_t  decay;               /* ANIM AF2b (FIRMWARE.md §14.2): the track header's reserved byte — with backdrop 0x22 the
                                   * decay byte (f bits 4-7, s bits 0-3), 0 with every other backdrop (it was a spare byte:
                                   * no layout change) */
    damage_track_state last;
    damage_track_state from;
} damage_track;

typedef struct {
    volatile uint8_t state;       /* DMG_INST_*: read once per present by the hook, once per plan by the thread */
    uint8_t  tracks;              /* 1..8 */
    uint8_t  period;              /* P in OS ticks, 16..128 */
    volatile uint8_t d;           /* the last step the hook drew (0 = none since t0); written under the word */
    uint8_t  T;                   /* steps, 1..255 after substitution */
    uint8_t  local;               /* C2: opened by a bound fire (FIRMWARE.md §6.4): never written into the shadow, holds
                                   * at step T; cleared by a COMMIT's adoption, or a new instance in the slot. Meaningful
                                   * only while the state is not EMPTY */
    uint8_t  entry_timed;         /* C2: the cycle counter ran at the hook's entry (entry_dwt is a stamp, field 37) */
    uint8_t  spare;
    uint16_t prog4;               /* the program record (off4) */
    uint16_t tag;
    uint16_t cap4;                /* the PLAY's capture offset (off4) */
    int16_t  param[4];            /* P0..P3 */
    volatile uint32_t t0;         /* the OS tick this lens handled the PLAY (or RETARGET) */
    uint32_t ordinal;             /* END ordinal: 0 the PLAY, n the n-th RETARGET */
    uint32_t first_lo, first_hi;  /* the first read range, bytes: program, records, tables (§5.6) */
    uint32_t cap_lo, cap_hi;      /* the capture range, bytes (empty when lo == hi) */
    uint32_t end_crc;             /* RIGHT's CRC-32 of its shadow over the areas after the END write (§5.6) */
    uint16_t drawn, folded;       /* steps drawn and folded since t0 (notify fields 6, 7) */
    uint32_t step_us_max;         /* the largest step-drawing µs (notify field 9) */
    uint32_t entry_dwt;           /* C2: a local instance's input-hook entry stamp (DWT), for telemetry field 37 */
    damage_track track[DMG_ENG_TRACKS];
    /* --- C3 (FIRMWARE.md §7): every part's per-instance fields, so the later stages add no layout change --- */
    uint8_t  version;             /* the program record's version, 1 or 2 (§7.2), set by its walk */
    uint8_t  pflags;              /* a version-2 record's flags byte (bit 0 OWN, bit 1 LAND); 0 for version 1 */
    uint8_t  owns;                /* the owns mark (§7.3): meaningful only while the state is not EMPTY; written under
                                   * the word by the ui_task (a PLAY of an OWN program) and the copy hook (LAND, the stock
                                   * path), read under it by present_shadow and the closes */
    uint8_t  fast;                /* F2 (§7.12): the path bit, chosen by the walk that opened the instance */
    uint8_t  after;               /* F5 (§7.7): PLAY-AFTER's recorded slot, 0xFF none */
    uint8_t  by_after;            /* F5 (§7.7): opened by a PLAY-AFTER (telemetry 40 bits 4-7) */
    uint16_t after_tag;           /* F5: the recorded instance's tag */
    uint32_t after_ordinal;       /* F5: its ordinal */
    uint32_t cost[2];             /* F5 (§7.12): the instance's C, unsigned 64-bit, low word first (two words: the
                                   * context block is 4-aligned, cfw_malloc) */
    /* the kept starts of its record segments (F2) are the context's eng_start[slot] (at the tail, so the engine's busy
     * word keeps an offset a 12-bit immediate reaches: tools/verify.py step 8) */
} damage_instance;

/* One notify-114 body before it is encoded (§5.8): `has` bit 0 = slot known, bit 1 = tag known (an
 * outcome-2 body carries 2 and 3 only when the refused message held them, C1-decisions A.2). */
typedef struct {
    uint32_t seq;
    uint32_t ordinal;
    uint32_t crc;
    uint32_t us;
    uint32_t uptime;
    uint16_t tag;
    uint16_t drawn;
    uint16_t folded;
    uint8_t  slot;
    uint8_t  outcome;             /* 0 drew its last step · 1 closed before it · 2 refused */
    uint8_t  reason;              /* outcome 2 */
    uint8_t  has;
    uint8_t  spare[2];
} damage_motion_note;

/* The telemetry record's worst case (C1-decisions A.19): every field this build can send — 1..12,
 * 14..39 (C2: 35..39, FIRMWARE.md §6.8) — at its largest varint (5 bytes) with its tag (1 byte below
 * field 16, 2 bytes from 16 on). A field added to damage_send_telemetry is added here; damage_ext.c
 * checks both buffers against it. */
#define DMG_TELEMETRY_TAG1_FIELDS 14u    /* 1..12, 14, 15 */
#define DMG_TELEMETRY_TAG2_FIELDS 28u    /* 16..43 (C3: 40, FIRMWARE.md §7.9; F5: 41, the display task's stack margin;
                                          * C4 F3: 42, 43, Pulse's last level and posts, §8.7) */
#define DMG_TELEMETRY_BODY_MAX (DMG_TELEMETRY_TAG1_FIELDS * (1u + 5u) + DMG_TELEMETRY_TAG2_FIELDS * (2u + 5u))
#define DMG_PACKAGE_OVERHEAD   8u        /* 08 03 10 00, the field's tag (2 B for 110..127), its length (2 B to 16,383) */

/* ---- C2: local input and bindings (Damage FIRMWARE.md §6; damage_input.c) ------------------------
 * Per lens, in the context: 8 binding entries and 4 lists, written by image mode 27 on the ui_task while
 * it holds the engine's busy word, and read by the input hook's fire under the same word. */
#define DMG_BIND_ENTRIES 8u
#define DMG_BIND_LISTS   4u
#define DMG_BIND_LOST    0xFFFFu          /* a list's cursor that is lost (§6.3 LIST) */
#define DMG_BIND_NONE    0xFFFFu          /* LIST's "no item table"; a tap entry's prog: report-only */

typedef struct {
    uint8_t  live;        /* 1: the entry is present (its presence is its own mark, never `prog`: §6.3) */
    uint8_t  devType;     /* 0xFF any (a scroll entry) · 4 the ring (a tap entry) */
    uint8_t  eventId;     /* 4 or 5 a scroll entry · 0 a tap entry */
    uint8_t  list;        /* 0..3 */
    int8_t   step;        /* the cursor's move: a scroll entry's is not 0, a tap entry's is 0 */
    uint8_t  slot;        /* 0..3, one per list */
    uint8_t  period;      /* 16..128 */
    uint8_t  spare;
    uint16_t prog4;       /* the program record (off4); 0xFFFF on a tap entry: report-only, no program */
    uint8_t  kind[4];     /* per parameter: 0 arg · 1 the item table's entry at c' + arg · 2 c' × pitch + arg */
    int16_t  arg[4];
} damage_bind_entry;

typedef struct {
    uint16_t items;       /* off4 of a table of `count` u16 off4 entries, or 0xFFFF none */
    uint16_t count;       /* 1..1024; 0 = not live (the empty table) */
    uint16_t cursor;      /* 0..count-1, or 0xFFFF lost */
    int16_t  pitch;
    uint16_t newest;      /* the S of the list's newest fire, while has_newest */
    uint8_t  mark;        /* the last LIST's mark (report field 17) */
    uint8_t  has_newest;  /* 0: no fire since the table was last emptied */
    uint8_t  ring;        /* C3 (FIRMWARE.md §7.8, built by F5): the RING flag; a plain LIST and the empty table clear it */
    uint8_t  ring_spare;
} damage_bind_list;

/* The notify-115 body's worst case (C1-decisions A.19's form): fields 1..15 with 1-byte tags, 16, 17 and (C3, §7.8)
 * 18 with 2-byte tags, each value at its largest varint (5 bytes). */
#define DMG_APPLIED_BODY_MAX (15u * (1u + 5u) + 3u * (2u + 5u))

typedef struct {
    uint32_t magic;      /* CFW_CTX_MAGIC when valid */
    /* --- snapshot FIFO: fixes the producer/consumer race on the shared recon buffer.
     * snapshot_side() copies each completed message here (both lenses); image_deferred
     * drains this lens's pending snapshots and runs the worker on each, ignoring the
     * live (possibly-overwritten) recon buffer B. (The 4bpp shadow of the last frame,
     * needed by mode-3 deltas, reuses each container's display buffer A — see
     * cfw_shadow_buffer — so it's per-container and costs no extra RAM.) */
    cfw_snap snaps[CFW_SNAP_RING];
    uint32_t snap_seq;   /* next push sequence number */
    /* --- diagnostics, overlaid as a text line (verify the fix; should stay clear). Mode
     * 7 clears the flags / toggles the overlay visibility (diag_hide). --- */
    uint16_t last_fid;   /* last frame id seen (mode-3 messages) */
    uint16_t high_fid;   /* highest frame id seen */
    uint8_t  diag_seen;  /* recorded at least one frame yet */
    uint8_t  fid_resync; /* keyframe rebaselines the next delta's fid (no false skip) */
    uint8_t  diag_hide;  /* 1 = don't draw the flag overlay (default 0 = visible) */
    uint32_t last_worker_us;  /* image_worker() duration of the PREVIOUS message (overlay) */
    uint32_t last_present_us; /* present_shadow() duration of the PREVIOUS present (overlay) */
    uint32_t cyc_per_ms;      /* calibrated DWT cycles per WALL-CLOCK ms (0 = not yet done); the OS
                               * tick it is measured across is 1.024 per ms and debug.c scales for it */
    uint8_t  f_reorder;  /* FLAG: ever saw a frame id go backward */
    uint8_t  f_skip;     /* FLAG: ever saw a frame id gap (skipped) */
    uint8_t  f_dup;      /* FLAG: ever saw a duplicate frame id (in the recent ring) */
    uint8_t  f_snap_of;  /* FLAG: snapshot ring overflowed (dropped an in-flight frame) */
    uint16_t recent_fids[CFW_FID_RING]; /* ring of the last N mode-3 frame ids seen */
    uint8_t  recent_pos; /* next write index into recent_fids */
    /* --- buzzer tone sequencer (mode-5 kind 4). Plays a list of (freq,duty,ms)
     * steps back-to-back on OUR OWN one-shot osTimer — the firmware buzzer timer's
     * callback is the fixed note-walker, which can't emit arbitrary frequencies.
     * State lives in this singleton so it survives the handler return and is
     * reachable from seq_tick (the timer callback, in the RTOS timer thread). --- */
    uint32_t seq_timer;                   /* our osTimer handle; created lazily, reused, never freed */
    uint8_t  seq_count;                   /* steps in the current sequence (0 = idle) */
    uint8_t  seq_cursor;                  /* index of the next step to play */
    uint8_t  seq_steps[CFW_SEQ_MAX * 5];  /* freqLo,freqHi,duty,msLo,msHi per step */
    /* --- Faceclaw wake takeover. A volatile, fail-open ownership lease lets
     * Faceclaw defer the stock dashboard only while its phone process is
     * demonstrably alive. See settings_ext.c for the private sid-0x09 control
     * protocol and the double-tap / Even AI entry hooks. */
    uint32_t wake_lease_deadline;          /* FW_MS_TICK deadline; 0 = no owner */
    uint32_t wake_fallback_timer;          /* one-shot stock-dashboard fallback */
    uint16_t wake_nonce;                   /* current pending wake, 0 = none */
    uint8_t  wake_dashboard_pending;       /* dashboard request held for Faceclaw */
    volatile uint8_t compass_forward;      /* mode 10: forward global heading events to BLE */
    uint8_t  wake_notify_buf[16];          /* stable storage for sid-0x09 notify */
    uint8_t  wear_notify_buf[12];          /* stable storage for sid-0x10 wear notify */
    /* Direct-framebuffer job. The EvenHub worker holds the stock display gate
     * before it mutates the shadow and until the display task consumes this
     * pointer, so no second snapshot or full-size display buffer is required.
     * C3 (Damage FIRMWARE.md §7.3; V2F E-2): the worker's take (FUN_0047381E, 1,000 ticks) can end without the gate,
     * and the job is then published without it; a container destroy that finds an owner open withdraws a pending job
     * (this pointer and the mark cleared) whichever way its own take went, so no copy reads a freed buffer A. */
    const uint8_t *direct_shadow;
    volatile uint8_t direct_pending;
    uint8_t direct_failed;
    uint8_t direct_active;                    /* physical framebuffer currently owns the image */
    uint32_t direct_lease_deadline;            /* fail-open repaint-guard deadline */
    /* Phone-owned texture data, allocated lazily on the first mode-12 write and
     * released with the Faceclaw framebuffer lease. Protocol references into
     * this block are uint16 offsets. */
    uint8_t *texture_cache;
    /* --- Microphone control + multi-channel routing (SybilSight "glasses ->
     * microphones"). See the contract comment in mic_control.c; the stock-entry
     * recovery evidence lives in evenRealities-openCFW/g2/docs/research/
     * (g2-service-audio-recovery.md, g2-service-algo-recovery.md,
     * g2-production-mic-recovery.md). Config is advertised/read back over
     * sid-0x09 fields 103/104; capture + streaming are gated behind
     * MIC_FLAG_ARM_HW plus a fail-open renewal lease. Appended at the tail so
     * every existing field offset is unchanged. --- */
    uint8_t  mic_active;                    /* 1 = a CFW mic configuration is in effect */
    uint8_t  mic_source;                    /* 0 = codec DMIC/I2S, 1 = Ambiq PDM mics */
    uint8_t  mic_channels;                  /* requested channel count (1 = mono, 2 = dual) */
    uint8_t  mic_chan_mask;                 /* per-mic enable bitmask (bit0=front, bit1=rear) */
    uint8_t  mic_codec;                     /* requested: 0 = LC3 encoded, 1 = raw PCM passthrough */
    uint8_t  mic_format;                    /* PCM width: 0=16-bit, 1=24-bit, 2=32-bit */
    uint8_t  mic_flags;                     /* MIC_FLAG_* (beamform append, arm hardware) */
    uint8_t  mic_hw_armed;                  /* 1 = capture + tap are live */
    uint16_t mic_rate_hz_div;               /* requested sample rate, units of 100 Hz (160 = 16 kHz) */
    uint16_t mic_bitrate_100;               /* LC3 target bitrate, units of 100 bps (0 = default) */
    uint32_t mic_frames;                    /* stream frames emitted since session start */
    uint32_t mic_lease_deadline;            /* FW_MS_TICK streaming-lease deadline; 0 = none */
    uint32_t mic_watchdog_timer;            /* one-shot osTimer tearing down a lapsed session */
    uint8_t  mic_notify_buf[32];            /* stable storage for the field-104 sid-0x09 notify */
    /* --- Damage settings extension (damage_ext.c; Damage FIRMWARE.md §0/§3, draft).
     * Appended at the tail so every existing field offset is unchanged. --- */
    uint32_t dmg_flags;                     /* flags armed by the phone; cleared with the lease */
    uint8_t  dmg_status;                    /* the status register (FIRMWARE.md §1.2): the last recording op's */
    uint8_t  dmg_reply_buf[(DMG_TELEMETRY_BODY_MAX + DMG_PACKAGE_OVERHEAD + 3u) & ~3u];   /* stable storage for
                                             * the field-111 telemetry reply: the worst case fits (C1) */
    /* F1.3: the panel-transfer stamp. display_copy_hook marks a direct copy; the
     * refresh wrapper consumes the mark and times the stock refresh call. */
    uint8_t  dmg_direct_presented;          /* a direct frame was copied; the next refresh is its transfer */
    uint32_t dmg_present_seq;               /* direct frames copied into the framebuffer */
    uint32_t dmg_last_transfer_us;          /* the panel transfer that followed the last direct copy */
    uint8_t  dmg_notify_buf[64];            /* stable storage for the field-113 presented notify */
    /* F1.5: cache-keep. The CACHE_KEEP flag, read when the flags clear at a lease
     * lapse or release, is latched here for the fresh acquire that follows. */
    uint8_t  dmg_cache_keep_latched;
    uint8_t  dmg_lease_settled;             /* the current lapse or release has been settled once */
    uint32_t dmg_cache_gen;                 /* mode-12 writes that changed the cache since boot */
    /* The self-test (mode 16): a scratch shadow the drawing ops run against with
     * presents suppressed, its own frame-order diagnostics, and the last step's result. */
    /* The three below are written and read from different tasks — a step on the EvenHub
     * task, a release from the settings task or the input thread — so they are volatile:
     * the mark-then-read in damage_self_test and the check-then-free in
     * damage_self_test_release keep their program order. The window that remains between
     * the two is the one the installed firmware already has for its texture cache. */
    uint8_t *volatile dmg_st_shadow;        /* PANEL_BYTES from heap 13, or 0 */
    /* DMG_BUSY_*: one word, so a release point's "defer it" and the step's "I am done" cannot
     * interleave. A separate active flag and pending flag left a window between the epilogue's
     * last test of pending and its store of active = 0: a release landing there saw the mark up,
     * deferred into a flag nothing would honour, and the scratch survived a release point
     * (2026-09-16 review). Nonzero still reads as "a step is running" everywhere else. */
    volatile uint8_t dmg_st_active;         /* DMG_BUSY_IDLE | DMG_BUSY_ACTIVE | DMG_BUSY_PENDING */
    uint8_t  dmg_st_refused;                /* the last step's message was refused */
    uint32_t dmg_st_seq;                    /* steps run since the begin */
    uint32_t dmg_st_crc;                    /* CRC-32 of the scratch shadow after the last step */
    damage_diag_state dmg_st_diag;          /* the self-test's fid ring and flags (swapped in per step) */
    /* --- Damage drawing contract v2 (damage_draw.c; Damage FIRMWARE.md §4, Phase 2).
     * Appended at the tail so every earlier field offset is unchanged. --- */
    uint32_t dmg_cache_bytes;               /* the cache's allocated size while it is up — written before the
                                             * pointer is published and cleared after it is withdrawn, so a
                                             * reader that sees the pointer sees its size; 0 otherwise */
    uint8_t  dmg_ref_seen;                  /* fields 23-25: an image-lane refusal has been recorded */
    uint8_t  dmg_ref_mode;                  /* the refused message's mode byte, as received */
    uint8_t  dmg_ref_reason;                /* DMG_REF_* */
    uint8_t  dmg_last_path;                 /* the last Damage transfer: 0 the full refresh, 1 the partial rows (mode 24) */
    uint32_t dmg_ref_seq;                   /* dmg_present_seq when the refusal was recorded */
    damage_slot dmg_slots[DMG_SLOTS];       /* save-under (mode 23): the live session's slots */
    damage_slot dmg_st_slots[DMG_SLOTS];    /* the self-test's slots: mode 23 takes these while a step runs */
    uint32_t dmg_slot_bytes;                /* bytes the live slots hold, against DMG_SAVE_BUDGET */
    uint32_t dmg_st_slot_bytes;
    /* Mode 24, the present hint: queued with the direct job under the display gate
     * (present_shadow), latched by the copy hook for the refresh that follows it, consumed
     * by damage_refresh_hook. Two copies, so a later job's hint cannot reach an earlier
     * job's refresh (the gate is given back between the copy and the refresh). */
    uint8_t  dmg_hint_q_on;
    uint8_t  dmg_hint_r_on;
    uint16_t dmg_hint_q_y0, dmg_hint_q_y1;
    uint16_t dmg_hint_r_y0, dmg_hint_r_y1;
    /* Phase 2 review (2026-09-15). */
    uint32_t dmg_cache_req;                 /* op 5 CACHE_SIZE: the size the next allocation takes (0 = the
                                             * 64 KiB default); set by the settings task only, cleared at
                                             * every release point whether a cache was kept or not */
    volatile uint32_t dmg_ref_gen;          /* the refusal record's write count: odd while the image lane
                                             * writes fields 23-25, so the settings task never sends a mix */
    /* The same shape for the two other records the settings task reads while another task
     * writes them (2026-09-16 review). Without them a reply could carry one frame's
     * microseconds with the previous frame's path, or a step's count with the previous step's
     * CRC — and the step count is what `glassdrive.py selftest:` matches a vector against. */
    volatile uint32_t dmg_frame_gen;        /* fields 15/26: the display task's transfer stamp and path */
    volatile uint32_t dmg_st_gen;           /* fields 20-22: the self-test's count, result and scratch CRC */
    uint8_t  dmg_overlay_in_fb;             /* the last direct copy drew the diagnostic overlay into the
                                             * framebuffer: the next refresh after it is hidden is full */
    /* Second Phase 2 review (2026-09-15). A partial refresh (mode 24) sends only the hinted
     * rows and leaves the rest of the panel as it was, so it is honoured only while the panel
     * still shows the whole previous shadow. This is set wherever that stops being true: a
     * gated message that changed the shadow without queueing a present (a refused batch, a
     * queue call that failed), a stock copy into the framebuffer, and every lease release
     * point. Written by the image worker and the display task under the display gate, and by
     * a release point on another task — a set that crosses a copy is lost, and the fresh
     * acquire that must follow a release sets it again before DRAW2 can be armed. */
    volatile uint8_t dmg_panel_stale;
    /* The live save-under slots (mode 23) are used by the image worker and freed at release
     * points on other tasks. The worker marks the slots busy around every access; a release
     * that lands meanwhile defers its free to the worker's epilogue, as a self-test step does
     * for the scratch. The window between a release's check and the worker's mark is the one
     * the installed firmware already has for its texture cache. */
    volatile uint8_t dmg_slots_active;      /* DMG_BUSY_*, as dmg_st_active above */
    /* --- C1: the engine and the riders (Damage FIRMWARE.md §5; damage_motion.c). Appended at the tail
     * as every phase did; all of C1's fields are here so its later pieces add no layout change. --- */
    damage_instance eng_inst[DMG_ENG_SLOTS];
    /* The engine's busy word (DMG_BUSY_*): claimed only by a compare-exchange from IDLE (the copy hook,
     * the ui_task); a release point decides against it inside a short masked section; PENDING is
     * settled by the holder (§5.11 row 3). The owed byte: a release point that found the word held
     * and releases the cache records it here for the holder's settlement. */
    volatile uint8_t eng_busy;
    volatile uint8_t eng_cache_owed;
    volatile uint8_t eng_outstanding;       /* one engine refresh queued and not yet through the copy hook */
    uint8_t  eng_step_us_seen;              /* field 34 is sent once a step was drawn this boot */
    uint32_t eng_thread;                    /* the engine thread's handle (0 = not made yet) */
    uint32_t eng_flags;                     /* its event flags' handle (0 = not made yet) */
    uint32_t eng_thread_cb[0x80u / 4u];     /* the thread's static control block (osThreadNew needs >= 0x70 B, §5.2) */
    uint32_t eng_flags_cb[0x30u / 4u];      /* the flags' (osEventFlagsNew needs >= 0x20 B) */
    uint32_t eng_stack[512u + 2u];          /* the thread's 2 KiB stack, plus 8 B so it can start 8-byte aligned
                                             * whatever the block's own alignment (C1-decisions A.21) */
    damage_motion_note eng_owed[DMG_ENG_SLOTS];     /* the copy hook's owed notify, one per slot (§5.8) */
    volatile uint8_t eng_owed_mask;         /* bit n: eng_owed[n] waits for the refresh hook */
    uint8_t  eng_ui_mask;                   /* bit n (0..3): eng_ui[n] holds a close; bit 4: eng_ui[4] a refusal */
    uint8_t  eng_spare[2];
    damage_motion_note eng_ui[DMG_ENG_SLOTS + 1u];  /* the ui_task's captures, sent after its let-down (A.2) */
    volatile uint32_t eng_seq;              /* the notify-114 sequence: one atomic add per body (field 31 the last) */
    volatile uint32_t eng_frames;           /* field 32: the thread's successful puts (A.11) */
    volatile uint32_t eng_folds;            /* field 33: passed-over steps, failed tries and puts, lost claims */
    uint32_t eng_last_step_us;              /* field 34: the last present's step-drawing µs */
    uint8_t  eng_hook_buf[64];              /* the display task's field-114 send buffer */
    uint8_t  eng_ui_buf[64];                /* the ui_task's */
    /* The context-survival check (§5.9): the OS tick at the last get. peek reads it BEFORE the tick and
     * refuses a context whose record is ahead of the tick (written by a boot that has since restarted). */
    volatile uint32_t dmg_alive_tick;
    volatile uint8_t dmg_reply_dropped;     /* telemetry field 11 bit 5: a package did not fit and was not sent */
    /* --- C2: local input and bindings (Damage FIRMWARE.md §6; damage_input.c). Appended at the tail as every
     * phase did; all of C2's fields are here so its later pieces add no layout change. --- */
    volatile uint8_t bind_live;             /* 0 when the context is made and after every release point (one store
                                             * in damage_engine_decide); the first mode 27 accepted while it is 0
                                             * empties every entry and list, then sets it (§6.3) */
    uint8_t  bind_fire_us_seen;             /* field 37 is sent once a fire drew this boot, timed (0: the last one was not) */
    uint8_t  eng_commit_mask;               /* bit n (0..3): eng_commit[n] holds a COMMIT's outcome-3 body */
    uint8_t  bind_spare;
    volatile uint16_t bind_seq;             /* S: one atomic add per matched event; 0 after every release point */
    uint16_t bind_spare2;
    uint32_t bind_matched;                  /* field 35: matched events since boot (every S taken) */
    uint32_t bind_send_fails;               /* field 38: reports whose send returned non-zero since boot */
    uint32_t bind_fire_us;                  /* field 37: the last fire that drew, hook entry to its step 1 drawn */
    damage_bind_entry bind_entry[DMG_BIND_ENTRIES];
    damage_bind_list  bind_list[DMG_BIND_LISTS];
    damage_motion_note eng_commit[DMG_ENG_SLOTS];   /* the ui_task's outcome-3 captures (§6.5), sent after its let-down */
    uint8_t  bind_send_buf[(DMG_APPLIED_BODY_MAX + DMG_PACKAGE_OVERHEAD + 3u) & ~3u];   /* the ui_task's field-115 send
                                             * buffer: the worst case fits (checked in damage_input.c) */
    /* --- C3: effects (Damage FIRMWARE.md §7). Appended at the tail as every phase did; every part's context fields are
     * here so the later stages add no layout change. --- */
    uint8_t  eng_bytetab[256];              /* §7.12's byte table: two pixels a byte through a track's level ramp, built
                                             * per track and step by the copy hook (display task only, under the word) */
    const uint8_t *eng_live_shadow;         /* C3 (§7.3): the shadow pointer present_shadow last published (the ui_task, holding
                                             * the gate); withdrawn (0) by a container destroy that finds an owner open
                                             * (damage_container_destroy, the one new site) — under the gate when its take
                                             * succeeded, without it when the take failed, and under the engine word, or under no
                                             * word in the guard branch where the claim fails — and at mode 11; read by the copy
                                             * hook under the word — it names a live buffer A whenever it is read */
    uint8_t  own_q_n;                       /* the queued job's owned rects (§7.3): how many; written by present_shadow (the
                                             * image worker, holding the gate) before the job is published, read once by the
                                             * copy hook's direct path */
    uint8_t  c3_spare[3];
    uint16_t own_q[DMG_ENG_SLOTS][4];       /* each: l, t, w, h on this lens */
    /* C3's scratch (C3-decisions M): every buffer or table of more than about 64 B the engine's draws need lives here, not on
     * the display task's 2 KiB stack (tools/verify.py step 7). Used only by the holder of the engine word — the copy hook's
     * steps, or a PLAY's or RETARGET's END paint on the ui_task — and by one draw at a time inside it (the tracks of one
     * present are drawn in turn), so no two users meet. */
    uint8_t  eng_marks[2][80];              /* SHRINK's kept-row marks at k and b (640 bits each); PIECES layer old's done-row
                                             * mark (eng_marks[0]) */
    damage_glyph_font eng_glyph[DMG_GLYPH_FONTS];   /* GLYPHS' walk (F4, F5): the fonts met in this walk, the codes walked
                                             * and each one's RLE length (the budget's Lg) — each (font, code) once a walk */
    damage_eval eng_eval;                   /* the paint's track state (100 B), one track at a time (C3 F5) */
    uint16_t disp_stack_free;               /* C3 F5: the display task's stack bytes never written (its 0xA5 fill), read by
                                             * the display task itself at each refresh while EFFECTS is armed (telemetry 41) */
    uint8_t  disp_stack_seen, disp_spare;
    uint8_t  eng_rowbuf[320];               /* the 320-B row buffer (a 640-px row): PIECES layer old and SHRINK (a source row before it is
                                             * overwritten), the fast DRAW path's scaled draw (a decoded source row); AF1: the
                                             * vacate ramp's 256-B byte table SHRINK (after its rows), FLOW old and (AF2) BURN
                                             * build in it */
    damage_piece_cols eng_piece[DMG_PIECES_GW_MAX];   /* C3 X2: PIECES layer old's pieces of one band, worked out once a band
                                             * and read by every destination row of it (384 B a lens; written and read inside
                                             * one damage_pieces_old call, under the engine word; nothing outlives the call) */
    damage_seg_start eng_start[DMG_ENG_SLOTS + 1u][DMG_ENG_SEGS];   /* F2 (§7.12): per slot, each DRAW/REVEAL segment of a
                                             * record's kept start; row 4 the candidate of the message or fire whose walk
                                             * keeps them, copied into its slot's row when the instance opens (3.75 KiB a
                                             * lens; written and read under the engine word) */
    /* --- C4 F3: Pulse (Damage FIRMWARE.md §8.6; damage_motion.c). Appended at the tail. ---
     * The schedule has two writers, serialized by the engine word: a PULSE's handling (the ui_task, holding it) and a
     * release point's clear (damage_engine_decide's ending branch). Every write is: pulse_gen + 1 (odd), the fields, pulse_gen
     * + 1 (even). Its one reader, the engine thread, never takes the word: it copies the fields between two reads of
     * pulse_gen and uses the copy only when both reads are equal and even. */
    uint32_t pulse_t0;                      /* T0: the handling's tick + t0 (u32, wrapping; compared by signed difference) */
    uint32_t pulse_period;                  /* ticks x 256 a beat */
    uint16_t pulse_count;                   /* 0: no schedule */
    uint16_t pulse_decay;
    int8_t   pulse_depth;                   /* -25..-1 a dip, 1..25 a swell (percent of b) */
    uint8_t  pulse_attack;
    volatile uint8_t pulse_gen;             /* the generation byte (seq_cst atomics, as eng_busy) */
    /* the engine thread's alone: the swelled mark, the last posted level (telemetry 42; 0 none this boot), whether Pulse
     * has a due time and the time itself (read by the plan), the posts since boot (telemetry 43, u32 wrapping) */
    uint8_t  pulse_mark;
    uint8_t  pulse_last;
    uint8_t  pulse_has_due;
    uint8_t  pulse_spare[2];
    uint32_t pulse_due;
    uint32_t pulse_posts;
    /* ---- ANIM AF1 (Damage FIRMWARE.md §12.5, §12.15): the engine's scratch, the display task's under the word: SHRINK's
     * column map (the drop order's position of every column, 640 x 2 B, built once a track a present) and PIECES layer
     * old's vacate ramp (its 256-B byte table, beside G's in eng_bytetab) ---- */
    uint16_t eng_scratch16[640];
} customCfwContext;

/* The busy handshake between a task that is USING a buffer and a task that wants it FREED.
 * One word with three states, moved with the atomics the part has (LDREXB/STREXB), because a
 * check on one flag and a store to another can interleave (2026-09-16 review). */
#define DMG_BUSY_IDLE    0u
#define DMG_BUSY_ACTIVE  1u
#define DMG_BUSY_PENDING 2u   /* in use, and a release point asked for the free */

#define CFW_CTX_SLOT  0x202a6270U    /* first word of the CFW-reserved TLSF tail */
#define CFW_ALLOC_DIAG_SLOT 0x202a6274U /* second word: magic | sticky failure bit */
#define CFW_ALLOC_DIAG_MAGIC 0xA110CA7EU
#define CFW_CTX_MAGIC 0xC0FFEE71U    /* bumped for the context layout change (Damage Phase 2 fields;
                                      * again 2026-09-16: the two busy flags became one state word;
                                      * again for C1: the engine, the larger reply, the survival record;
                                      * again for C2: the binding table, S, the local instance;
                                      * again for C3: the instance's version-2 fields, the byte table, the job's
                                      * owned rects, the RING flag;
                                      * again for C4 F3: Pulse's schedule and the thread's Pulse state;
                                      * again for ANIM AF1: the engine's scratch) */

#define FW_MS_TICK  (*(volatile uint32_t *)0x20074a34U)  /* firmware OS tick (SysTick chain): 1.024 per
                                                          * wall-clock ms, measured (Damage CLAIMS.md) */

static customCfwContext *peekCustomCfwContext(void);
static customCfwContext *getCustomCfwContext(void);
int cfw_fb_lease_active(void);
void damage_clear_flags(customCfwContext *ctx);          /* damage_ext.c */
void damage_lease_ended(customCfwContext *ctx);          /* damage_ext.c: a lapse noticed, or FB_RELEASE */
void damage_lease_fresh_acquire(customCfwContext *ctx);  /* damage_ext.c: FB_ACQUIRE with no live lease */
void damage_session_cleanup(customCfwContext *ctx);      /* damage_ext.c: mode 11 */
int  damage_self_test(const uint8_t *src, uint32_t srclen);   /* damage_ext.c: image mode 16 */
/* damage_draw.c: the drawing contract v2 (Damage FIRMWARE.md §4) */
void damage_refuse(const uint8_t *src, unsigned reason);      /* record an image-lane refusal (fields 23-25) */
void damage_clear_refusal(customCfwContext *ctx);             /* mode 7 sub 0 */
uint32_t damage_cache_size(customCfwContext *ctx);            /* the texture cache's size for this session */
int  damage_draw2_armed(customCfwContext *ctx);               /* flag bit 2 */
int  damage_dispatch_v2(uint8_t *state, const uint8_t *src, uint32_t srclen, int present, void *rl);
void damage_slots_free(damage_slot *slots, uint32_t *bytes);  /* free every slot of a set */
/* damage_motion.c: the engine's busy word and its release points (Damage FIRMWARE.md §5.11 row 3) */
static int  damage_engine_claim(customCfwContext *ctx);      /* compare-exchange IDLE -> ACTIVE: 1 won */
static void damage_engine_letdown(customCfwContext *ctx);    /* ACTIVE -> IDLE, or settle a PENDING */
static void damage_engine_release_point(customCfwContext *ctx, int cache_goes);
static void damage_motion_close_meeting_range(customCfwContext *ctx, uint32_t lo, uint32_t hi);
static int  damage_op_motion(uint8_t *state, const uint8_t *src, uint32_t srclen, int present, void *rl);
static int  damage_motion_keyframe(const uint8_t *src);      /* a live mode 6 closes every instance (A.8) */
static void damage_motion_refused(customCfwContext *ctx, const uint8_t *src, uint32_t srclen);   /* outcome 2 */
static void damage_motion_send_ui(customCfwContext *ctx);    /* the ui_task's notifies, after its let-down (A.2) */
/* damage_motion.c, F2b: the engine's draw in the copy hook (zlib_glue.c display_copy_hook) and the owed
 * notifies the refresh hook sends (damage_ext.c damage_refresh_hook), Damage FIRMWARE.md §5.2, §5.3, §5.8 */
#define DMG_PATH_DIRECT   0u     /* a phone frame was just copied into the framebuffer */
#define DMG_PATH_PRESERVE 1u     /* the framebuffer still holds the last Damage frame (an engine refresh, a stock repaint) */
#define DMG_PATH_STOCK    2u     /* stock content goes to the panel: no step can be drawn */
#define DMG_PRESENT_DREW  1u     /* the present drew a step (or, on the direct path, lost the word with one due, or
                                  * turned the drawing instances done on a lapsed lease): its refresh goes whole
                                  * (a mode-24 hint is ignored) */
#define DMG_PRESENT_LAST  2u     /* it drew an instance's last step: the next present goes whole (C1-decisions A.12) */
static uint32_t damage_engine_present(customCfwContext *ctx, uint32_t path, const uint8_t *shadow);
/* C3 (Damage FIRMWARE.md §7.3): the held present — present_shadow records the job's owned rects (damage_motion.c) */
static void damage_present_owners(customCfwContext *ctx);
static void damage_engine_send_owed(customCfwContext *ctx, uint32_t owed);
/* damage_input.c, C2 (Damage FIRMWARE.md §6): image mode 27, routed from image_dispatch; telemetry field 39 */
static int  damage_op_bind(uint8_t *state, const uint8_t *src, uint32_t srclen, int present, void *rl);
static uint32_t damage_bind_ids(const customCfwContext *ctx);
