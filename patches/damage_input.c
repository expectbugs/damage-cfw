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
